# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Tests for the ACTIVITY_JOIN listener's framing, dispatch, shutdown and log
hygiene, with the overlapped pipe replaced by an in-memory fake that behaves
like it (deadlines, stop wakes it). Runs anywhere; the real Win32 pipe is
covered by tests/test_discord_events_windows.py."""

import json
import logging
import os
import struct
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord_events as de  # noqa: E402


class FakePipe:
    """In-memory stand-in for discord_events._Pipe."""

    def __init__(self, data=b"", stop=None):
        self.inbox = bytearray(data)
        self.sent = []
        self.closed = []
        self.stop = stop or threading.Event()
        self.cond = threading.Condition()

    def feed(self, data):
        with self.cond:
            self.inbox += data
            self.cond.notify_all()

    def read_some(self, n, timeout):
        deadline = time.monotonic() + max(0.0, timeout)
        with self.cond:
            while not self.inbox:
                if self.stop.is_set():
                    raise de._Stopped("Listener stopping")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return b""
                self.cond.wait(min(remaining, 0.02))
            chunk = bytes(self.inbox[:n])
            del self.inbox[:n]
            return chunk

    def write_all(self, data, timeout):
        if self.stop.is_set():
            raise de._Stopped("Listener stopping")
        op, length = struct.unpack("<II", data[:8])
        self.sent.append((op, json.loads(data[8 : 8 + length])))

    def close(self):
        self.closed.append(threading.current_thread().name)


def frame(op, payload):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return struct.pack("<II", op, len(body)) + body


@pytest.fixture
def pipe():
    return FakePipe()


def test_read_answers_ping_and_returns_next_frame(pipe):
    pipe.feed(frame(de._OP_PING, {"n": 1}) + frame(1, {"evt": "READY"}))
    assert de._read(pipe, timeout_ms=200) == {"evt": "READY"}
    assert pipe.sent == [(de._OP_PONG, {"n": 1})]


def test_read_rejects_garbage_frames(pipe):
    pipe.feed(frame(1, b"\xff\xfenot json"))
    with pytest.raises(de._PipeBroken):
        de._read(pipe, timeout_ms=200)
    pipe.feed(frame(1, [1, 2, 3]))  # valid JSON, not an object
    with pytest.raises(de._PipeBroken):
        de._read(pipe, timeout_ms=200)
    pipe.feed(struct.pack("<II", 1, 50 * 1024 * 1024))
    with pytest.raises(de._PipeBroken):
        de._read(pipe, timeout_ms=200)


def test_close_frame_surfaces_as_broken_pipe(pipe):
    pipe.feed(frame(de._OP_CLOSE, {"code": 4000, "message": "Invalid Client ID"}))
    with pytest.raises(de._PipeBroken, match="4000"):
        de._read(pipe, timeout_ms=200)


def test_read_times_out_quietly(pipe):
    assert de._read(pipe, timeout_ms=10) is None


def test_frame_arriving_in_pieces_is_reassembled(pipe):
    data = frame(1, {"evt": "READY"})

    def drip():
        for i in range(len(data)):
            pipe.feed(data[i : i + 1])
            time.sleep(0.002)

    threading.Thread(target=drip, daemon=True).start()
    assert de._read(pipe, timeout_ms=1000) == {"evt": "READY"}


def test_partial_header_drops_the_connection_after_the_frame_deadline(pipe, monkeypatch):
    # Before: four header bytes stayed buffered while each read timed out
    # and was reissued, forever.
    monkeypatch.setattr(de, "_FRAME_TIMEOUT", 0.3)
    pipe.feed(b"\x01\x00\x00\x00")
    started = time.monotonic()
    with pytest.raises(de._PipeBroken, match="Incomplete frame"):
        de._read(pipe, timeout_ms=5000)
    assert time.monotonic() - started < 1.0


def test_header_without_body_drops_the_connection(pipe, monkeypatch):
    monkeypatch.setattr(de, "_FRAME_TIMEOUT", 0.3)
    pipe.feed(struct.pack("<II", 1, 100) + b"partial")
    with pytest.raises(de._PipeBroken, match="Incomplete frame"):
        de._read(pipe, timeout_ms=200)


def make_listener(auto_accept=True):
    joins = []
    lst = de.DiscordEventListener("123", joins.append, auto_accept=auto_accept)
    lst._pipe = FakePipe()
    return lst, joins


def test_join_event_dispatches_secret():
    lst, joins = make_listener()
    lst._handle_event({"evt": "ACTIVITY_JOIN", "data": {"secret": "eternalrp://sync?track=x"}})
    assert joins == ["eternalrp://sync?track=x"]


@pytest.mark.parametrize(
    "event",
    [
        {"evt": "ACTIVITY_JOIN"},
        {"evt": "ACTIVITY_JOIN", "data": None},
        {"evt": "ACTIVITY_JOIN", "data": "x"},
        {"evt": "ACTIVITY_JOIN", "data": {"secret": 42}},
        {"evt": "ACTIVITY_JOIN_REQUEST", "data": {"user": None}},
        {"evt": "ACTIVITY_JOIN_REQUEST", "data": []},
        {"evt": "ACTIVITY_JOIN_REQUEST", "data": {"user": {"id": "1; DROP"}}},
        {"evt": None},
    ],
)
def test_malformed_events_are_ignored(event):
    lst, joins = make_listener()
    lst._handle_event(event)  # must not raise into the listener loop
    assert joins == []
    assert lst._pipe.sent == []


def test_join_request_auto_accept_toggle():
    request = {"evt": "ACTIVITY_JOIN_REQUEST", "data": {"user": {"id": 77, "username": "f"}}}
    lst, _ = make_listener(auto_accept=False)
    lst._handle_event(request)
    assert lst._pipe.sent == []
    lst.set_auto_accept(True)
    lst._handle_event(request)
    ((op, payload),) = lst._pipe.sent
    assert payload["cmd"] == "SEND_ACTIVITY_JOIN_INVITE"
    assert payload["args"] == {"user_id": "77"}


def test_stop_without_start_is_safe():
    lst, _ = make_listener()
    lst.stop()  # nothing to join, nothing to close


# --- the worker against a scripted fake Discord -------------------------------


class FakeDiscord:
    """Answers the handshake and subscriptions like Discord, then follows a
    script. Installed as discord_events._open_pipe."""

    def __init__(self, after_subscribe=b"", handshake_reply=None):
        self.pipes = []
        self.after_subscribe = after_subscribe
        self.handshake_reply = handshake_reply or {"cmd": "DISPATCH", "evt": "READY"}

    def open(self, stop_event, stop):
        if self.pipes:  # one connection per test; later attempts find nothing
            return None
        pipe = AnsweringPipe(self, stop)
        self.pipes.append(pipe)
        return pipe


class AnsweringPipe(FakePipe):
    def __init__(self, discord, stop):
        super().__init__(stop=stop)
        self.discord = discord
        self.subscribed = 0

    def write_all(self, data, timeout):
        super().write_all(data, timeout)
        op, payload = self.sent[-1]
        if op == de._OP_HANDSHAKE:
            self.feed(frame(1, self.discord.handshake_reply))
        elif payload.get("cmd") == "SUBSCRIBE":
            self.feed(frame(1, {"cmd": "SUBSCRIBE", "nonce": payload["nonce"]}))
            self.subscribed += 1
            if self.subscribed == 2:
                self.feed(self.discord.after_subscribe)


def run_listener(monkeypatch, discord, on_join=None):
    monkeypatch.setattr(de, "_open_pipe", discord.open)
    lst = de.DiscordEventListener("123", on_join or (lambda s: None))
    lst.start()
    return lst


def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_worker_dispatches_joins_and_closes_its_pipe_once_on_stop(monkeypatch):
    joins = []
    join = frame(1, {"cmd": "DISPATCH", "evt": "ACTIVITY_JOIN", "data": {"secret": "s1"}})
    discord = FakeDiscord(after_subscribe=join)
    lst = run_listener(monkeypatch, discord, joins.append)
    assert wait_until(lambda: joins == ["s1"])
    started = time.monotonic()
    lst.stop()
    assert time.monotonic() - started < 0.5
    assert not lst._thread.is_alive()
    assert discord.pipes[0].closed == ["discord-events"]


def test_stop_during_an_incomplete_frame_is_prompt(monkeypatch):
    discord = FakeDiscord(after_subscribe=struct.pack("<II", 1, 100) + b"0123456789")
    lst = run_listener(monkeypatch, discord)
    assert wait_until(lambda: discord.pipes and discord.pipes[0].subscribed == 2)
    time.sleep(0.1)  # header consumed, body incomplete
    started = time.monotonic()
    lst.stop()
    assert time.monotonic() - started < 0.5
    assert discord.pipes[0].closed == ["discord-events"]


def test_no_write_after_stop_returns(monkeypatch):
    discord = FakeDiscord()
    lst = run_listener(monkeypatch, discord)
    assert wait_until(lambda: discord.pipes and discord.pipes[0].subscribed == 2)
    lst.stop()
    pipe = discord.pipes[0]
    sent_before = len(pipe.sent)
    request = {"cmd": "DISPATCH", "evt": "ACTIVITY_JOIN_REQUEST", "data": {"user": {"id": "1"}}}
    pipe.feed(frame(1, request))
    time.sleep(0.1)
    assert len(pipe.sent) == sent_before


# --- nothing a peer sends reaches the log (review finding F) -----------------

CANARY = "eternalrp://sync?track=Private%20Song&artist=Someone"


def logged(caplog):
    return " ".join(r.getMessage() for r in caplog.records)


def test_join_secret_never_reaches_the_log(caplog):
    caplog.set_level(logging.DEBUG)
    lst, joins = make_listener()
    lst._handle_event({"evt": "ACTIVITY_JOIN", "data": {"secret": CANARY}})
    assert joins == [CANARY]  # the URI still reaches the callback

    def failing_handler(uri):
        raise ValueError(f"cannot open {uri}")

    lst._on_join = failing_handler
    lst._handle_event({"evt": "ACTIVITY_JOIN", "data": {"secret": CANARY}})
    text = logged(caplog)
    assert "ACTIVITY_JOIN" in text
    assert "Private" not in text and "eternalrp://" not in text


@pytest.mark.parametrize(
    "script",
    [
        # Unexpected handshake event carrying peer text.
        {"handshake_reply": {"cmd": "DISPATCH", "evt": CANARY}},
        # Subscription error whose message and code carry peer text.
        {
            "handshake_reply": {"cmd": "DISPATCH", "evt": "READY"},
            "after_subscribe_error": {"code": CANARY, "message": CANARY},
        },
        # Close frame with a peer message.
        {"close": {"code": 4000, "message": CANARY}},
        # A join request from a user whose name is the canary.
        {"request": {"user": {"id": "42", "username": CANARY}}},
    ],
)
def test_peer_text_never_reaches_the_log(monkeypatch, caplog, script):
    caplog.set_level(logging.DEBUG)
    discord = FakeDiscord(handshake_reply=script.get("handshake_reply"))
    if "close" in script:
        discord.after_subscribe = frame(de._OP_CLOSE, script["close"])
    if "request" in script:
        discord.after_subscribe = frame(
            1, {"cmd": "DISPATCH", "evt": "ACTIVITY_JOIN_REQUEST", "data": script["request"]}
        )
    if "after_subscribe_error" in script:

        class ErrorPipe(AnsweringPipe):
            def write_all(self, data, timeout):
                FakePipe.write_all(self, data, timeout)
                op, payload = self.sent[-1]
                if op == de._OP_HANDSHAKE:
                    self.feed(frame(1, {"cmd": "DISPATCH", "evt": "READY"}))
                elif payload.get("cmd") == "SUBSCRIBE":
                    err = script["after_subscribe_error"]
                    self.feed(frame(1, {"cmd": "SUBSCRIBE", "evt": "ERROR", "data": err}))
                    self.subscribed = 2

        def open_error_pipe(stop_event, stop):
            if discord.pipes:
                return None
            pipe = ErrorPipe(discord, stop)
            discord.pipes.append(pipe)
            return pipe

        discord.open = open_error_pipe
    lst = run_listener(monkeypatch, discord)
    assert wait_until(lambda: discord.pipes and discord.pipes[0].closed or bool(caplog.records))
    time.sleep(0.2)
    lst.stop()
    assert CANARY not in logged(caplog)
    assert "Private" not in logged(caplog)
