# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.


"""Tests for the ACTIVITY_JOIN listener's frame parsing and event dispatch,
with the Win32 pipe calls replaced by an in-memory fake (runs anywhere)."""

import json
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord_events as de  # noqa: E402


class FakePipe:
    """Stands in for the kernel32 calls, reading from a byte queue."""

    def __init__(self, frames=b""):
        self.inbox = bytearray(frames)
        self.sent = []

    def peek(self, handle, buf, size, read, avail, left):
        avail._obj.value = len(self.inbox)
        return 1

    def read(self, handle, buf, n, read_n, overlapped):
        chunk = bytes(self.inbox[:n])
        del self.inbox[:n]
        de.ctypes.memmove(buf, chunk, len(chunk))
        read_n._obj.value = len(chunk)
        return 1

    def write(self, handle, buf, n, written, overlapped):
        op, length = struct.unpack("<II", bytes(buf[:8]))
        self.sent.append((op, json.loads(bytes(buf[8 : 8 + length]))))
        written._obj.value = n
        return 1


def frame(op, payload):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return struct.pack("<II", op, len(body)) + body


@pytest.fixture
def pipe(monkeypatch):
    fake = FakePipe()
    monkeypatch.setattr(de, "_PeekNamedPipe", fake.peek)
    monkeypatch.setattr(de, "_ReadFile", fake.read)
    monkeypatch.setattr(de, "_WriteFile", fake.write)
    return fake


def test_read_answers_ping_and_returns_next_frame(pipe):
    pipe.inbox += frame(de._OP_PING, {"n": 1}) + frame(1, {"evt": "READY"})
    assert de._read(1, timeout_ms=200) == {"evt": "READY"}
    assert pipe.sent == [(de._OP_PONG, {"n": 1})]


def test_read_rejects_garbage_frames(pipe):
    pipe.inbox += frame(1, b"\xff\xfenot json")
    with pytest.raises(de._PipeBroken):
        de._read(1, timeout_ms=200)
    pipe.inbox += frame(1, [1, 2, 3])  # valid JSON, not an object
    with pytest.raises(de._PipeBroken):
        de._read(1, timeout_ms=200)
    pipe.inbox += struct.pack("<II", 1, 50 * 1024 * 1024)
    with pytest.raises(de._PipeBroken):
        de._read(1, timeout_ms=200)


def test_close_frame_surfaces_as_broken_pipe(pipe):
    pipe.inbox += frame(de._OP_CLOSE, {"code": 4000, "message": "Invalid Client ID"})
    with pytest.raises(de._PipeBroken, match="4000"):
        de._read(1, timeout_ms=200)


def test_read_times_out_quietly(pipe):
    assert de._read(1, timeout_ms=10) is None


def make_listener(auto_accept=True):
    joins = []
    lst = de.DiscordEventListener("123", joins.append, auto_accept=auto_accept)
    lst._handle = 1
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
        {"evt": None},
    ],
)
def test_malformed_events_are_ignored(event, pipe):
    lst, joins = make_listener()
    lst._handle_event(event)  # must not raise into the listener loop
    assert joins == []
    assert pipe.sent == []


def test_join_request_auto_accept_toggle(pipe):
    request = {"evt": "ACTIVITY_JOIN_REQUEST", "data": {"user": {"id": 77, "username": "f"}}}
    lst, _ = make_listener(auto_accept=False)
    lst._handle_event(request)
    assert pipe.sent == []
    lst.set_auto_accept(True)
    lst._handle_event(request)
    ((op, payload),) = pipe.sent
    assert payload["cmd"] == "SEND_ACTIVITY_JOIN_INVITE"
    assert payload["args"] == {"user_id": "77"}


def test_stop_without_start_is_safe(monkeypatch):
    closed = []
    monkeypatch.setattr(de, "_CloseHandle", closed.append)
    lst, _ = make_listener()
    lst.stop()
    assert closed == [1]
    assert lst._handle is None


# --- shutdown with a frame cut off mid-body (review finding 2) ----------------


class BlockingPipe(FakePipe):
    """Like a real pipe: ReadFile with nothing buffered blocks until data
    arrives or the handle is closed under it."""

    def __init__(self, frames=b""):
        super().__init__(frames)
        self.reading = False
        self.closed = []
        self.unblock = de.threading.Event()

    def read(self, handle, buf, n, read_n, overlapped):
        if not self.inbox:
            self.reading = True
            self.unblock.wait(5)
            self.reading = False
            return 0
        return super().read(handle, buf, n, read_n, overlapped)

    def close(self, handle):
        self.closed.append((de.threading.current_thread().name, self.reading))
        self.unblock.set()
        return 1


def test_stop_with_partial_frame_is_prompt_and_worker_owned(monkeypatch):
    pipe = BlockingPipe(struct.pack("<II", 1, 100) + b"0123456789")  # 90 bytes missing
    monkeypatch.setattr(de, "_PeekNamedPipe", pipe.peek)
    monkeypatch.setattr(de, "_ReadFile", pipe.read)
    monkeypatch.setattr(de, "_WriteFile", pipe.write)
    monkeypatch.setattr(de, "_CloseHandle", pipe.close)
    opened = []
    monkeypatch.setattr(
        de, "_open_pipe", lambda: opened.append(1) or (7 if len(opened) == 1 else None)
    )
    lst = de.DiscordEventListener("123", lambda s: None)
    monkeypatch.setattr(lst, "_handshake", lambda: None)
    monkeypatch.setattr(lst, "_subscribe", lambda: None)

    lst.start()
    de.time.sleep(0.5)  # header consumed, body incomplete
    started = de.time.monotonic()
    lst.stop()
    assert de.time.monotonic() - started < 1.5
    assert not lst._thread.is_alive()
    # Closed exactly once, by the worker, with no read in progress on it.
    assert pipe.closed == [("discord-events", False)]


def test_truncated_frame_times_out_instead_of_blocking(pipe, monkeypatch):
    monkeypatch.setattr(de, "_FRAME_BODY_TIMEOUT", 0.3)
    pipe.inbox += struct.pack("<II", 1, 100) + b"partial"
    started = de.time.monotonic()
    with pytest.raises(de._PipeBroken, match="ncomplete"):
        de._read(1, timeout_ms=200)
    assert de.time.monotonic() - started < 1.5


def test_join_secret_never_reaches_the_log(caplog):
    import logging

    secret = "eternalrp://sync?track=Private%20Song&artist=Someone&pos=5"
    caplog.set_level(logging.DEBUG)
    lst, joins = make_listener()
    lst._handle_event({"evt": "ACTIVITY_JOIN", "data": {"secret": secret}})
    assert joins == [secret]  # the URI still reaches the callback

    def failing_handler(uri):
        raise ValueError(f"cannot open {uri}")

    lst._on_join = failing_handler
    lst._handle_event({"evt": "ACTIVITY_JOIN", "data": {"secret": secret}})
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "ACTIVITY_JOIN" in logged
    assert "Private" not in logged and "eternalrp://" not in logged
