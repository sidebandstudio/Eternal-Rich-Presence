# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Native Windows tests: the listener's overlapped pipe I/O against a real
named-pipe server (pywin32, a private pipe name, never Discord's).

Covers normal frames, a header whose body never comes, a server that stops
reading so writes fill the pipe, and stop() during each, checking the
deadlines and that the worker closes the pipe exactly once.
"""

import json
import os
import struct
import sys
import threading
import time
import uuid

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows named pipes")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord_events as de  # noqa: E402

if sys.platform == "win32":
    pywintypes = pytest.importorskip("pywintypes")
    win32file = pytest.importorskip("win32file")
    win32pipe = pytest.importorskip("win32pipe")


def frame(op, payload):
    body = json.dumps(payload).encode()
    return struct.pack("<II", op, len(body)) + body


class PipeServer:
    """One-connection named-pipe server playing Discord.

    mode: "discord" answers the handshake and subscriptions, then sends
    ``after_subscribe``; "silent" accepts and never reads or writes.
    """

    def __init__(self, mode="discord", after_subscribe=b"", buffer_size=4096):
        self.prefix = f"\\\\.\\pipe\\erp-test-{uuid.uuid4().hex}-"
        self.mode = mode
        self.after_subscribe = after_subscribe
        self.received = []
        self.connected = threading.Event()
        self.handle = win32pipe.CreateNamedPipe(
            self.prefix + "0",
            win32pipe.PIPE_ACCESS_DUPLEX,
            win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | win32pipe.PIPE_WAIT,
            1,
            buffer_size,
            buffer_size,
            0,
            None,
        )
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    @property
    def path_template(self):
        return self.prefix + "{}"

    def _recv_frame(self):
        def exact(n):
            out = b""
            while len(out) < n:
                _, chunk = win32file.ReadFile(self.handle, n - len(out))
                out += chunk
            return out

        op, length = struct.unpack("<II", exact(8))
        return op, json.loads(exact(length)) if length else {}

    def _serve(self):
        try:
            win32pipe.ConnectNamedPipe(self.handle, None)
        except pywintypes.error:
            return
        self.connected.set()
        if self.mode == "silent":
            return
        try:
            subscribed = 0
            while True:
                op, payload = self._recv_frame()
                self.received.append((op, payload))
                if op == 0:
                    win32file.WriteFile(self.handle, frame(1, {"cmd": "DISPATCH", "evt": "READY"}))
                elif payload.get("cmd") == "SUBSCRIBE":
                    ack = {"cmd": "SUBSCRIBE", "nonce": payload["nonce"]}
                    win32file.WriteFile(self.handle, frame(1, ack))
                    subscribed += 1
                    if subscribed == 2 and self.after_subscribe:
                        win32file.WriteFile(self.handle, self.after_subscribe)
        except pywintypes.error:
            return  # client went away

    def close(self):
        try:
            win32pipe.DisconnectNamedPipe(self.handle)
        except pywintypes.error:
            pass
        win32file.CloseHandle(self.handle)
        self.thread.join(5)


@pytest.fixture
def server_factory(monkeypatch):
    servers = []

    def make(**kw):
        server = PipeServer(**kw)
        servers.append(server)
        monkeypatch.setattr(de, "_PIPE_PATH", server.path_template)
        monkeypatch.setattr(de, "_PIPE_SLOTS", 1)
        return server

    yield make
    for server in servers:
        server.close()


class CloseLog(list):
    """Which thread closed each pipe (one entry per pipe), and every handle
    the listener creates and closes, so a second close of any of them (or a
    close of a handle it never made) shows up as a stray close."""

    def __init__(self):
        super().__init__()
        self.live = set()
        self.open_pipes = set()
        self.pipes_opened = 0
        self.pipe_closers = []
        self.stray = []

    def closed_once_by_worker(self):
        return (
            not self.stray
            and not self.open_pipes
            and len(self.pipe_closers) == self.pipes_opened
            and all(name == "discord-events" for name in self.pipe_closers)
        )


@pytest.fixture
def close_log(monkeypatch):
    log = CloseLog()
    real_close = de._Pipe.close
    real_create_file = de._CreateFileW
    real_create_event = de._CreateEventW
    real_close_handle = de._CloseHandle

    def close(self):
        if not self._closed:
            log.append(threading.current_thread().name)
        real_close(self)

    def create_file(*args):
        handle = real_create_file(*args)
        if de._is_valid_handle(handle):
            log.live.add(handle)
            log.open_pipes.add(handle)
            log.pipes_opened += 1
        return handle

    def create_event(*args):
        handle = real_create_event(*args)
        if de._is_valid_handle(handle):
            log.live.add(handle)
        return handle

    def close_handle(handle):
        if handle in log.live:
            log.live.discard(handle)
            if handle in log.open_pipes:
                log.open_pipes.discard(handle)
                log.pipe_closers.append(threading.current_thread().name)
        else:
            log.stray.append(handle)
        return real_close_handle(handle)

    monkeypatch.setattr(de._Pipe, "close", close)
    monkeypatch.setattr(de, "_CreateFileW", create_file)
    monkeypatch.setattr(de, "_CreateEventW", create_event)
    monkeypatch.setattr(de, "_CloseHandle", close_handle)
    return log


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def timed_stop(listener):
    started = time.monotonic()
    listener.stop()
    return time.monotonic() - started


def test_normal_frames_dispatch_a_join_and_stop_promptly(server_factory, close_log):
    join = frame(1, {"cmd": "DISPATCH", "evt": "ACTIVITY_JOIN", "data": {"secret": "s1"}})
    server = server_factory(after_subscribe=join)
    joins = []
    listener = de.DiscordEventListener("123", joins.append)
    listener.start()
    assert wait_until(lambda: joins == ["s1"])
    assert server.received[0] == (0, {"v": 1, "client_id": "123"})
    assert timed_stop(listener) < 1.0
    assert not listener._thread.is_alive()
    assert close_log == ["discord-events"]
    assert close_log.closed_once_by_worker()


def test_header_without_body_drops_the_connection(server_factory, close_log, monkeypatch):
    monkeypatch.setattr(de, "_FRAME_TIMEOUT", 1.0)
    server = server_factory(after_subscribe=struct.pack("<II", 1, 100) + b"0123456789")
    listener = de.DiscordEventListener("123", lambda s: None)
    listener.start()
    assert wait_until(lambda: len(server.received) >= 3)
    started = time.monotonic()
    assert wait_until(lambda: close_log == ["discord-events"], timeout=4.0)
    assert close_log.closed_once_by_worker()
    assert time.monotonic() - started < 2.5  # the 1 s frame deadline, not forever
    assert timed_stop(listener) < 1.0


def test_stop_while_a_frame_is_incomplete(server_factory, close_log):
    server = server_factory(after_subscribe=struct.pack("<II", 1, 100) + b"0123456789")
    listener = de.DiscordEventListener("123", lambda s: None)
    listener.start()
    assert wait_until(lambda: len(server.received) >= 3)
    time.sleep(0.3)  # the worker is waiting for the rest of the body
    assert timed_stop(listener) < 1.0
    assert close_log == ["discord-events"]
    assert close_log.closed_once_by_worker()


def test_write_into_a_full_pipe_times_out(server_factory, close_log, monkeypatch):
    monkeypatch.setattr(de, "_WRITE_TIMEOUT", 1.0)
    server = server_factory(mode="silent", buffer_size=1024)
    # The handshake carries the client id; 4 MB cannot fit in the pipe.
    listener = de.DiscordEventListener("1" * (4 * 1024 * 1024), lambda s: None)
    listener.start()
    assert server.connected.wait(5)
    started = time.monotonic()
    assert wait_until(lambda: close_log == ["discord-events"], timeout=4.0)
    assert close_log.closed_once_by_worker()
    assert time.monotonic() - started < 2.5
    assert timed_stop(listener) < 1.0


def test_stop_while_a_write_is_blocked(server_factory, close_log):
    server = server_factory(mode="silent", buffer_size=1024)
    listener = de.DiscordEventListener("1" * (4 * 1024 * 1024), lambda s: None)
    listener.start()
    assert server.connected.wait(5)
    time.sleep(0.5)  # the handshake write is stuck behind the full pipe
    assert timed_stop(listener) < 1.0
    assert not listener._thread.is_alive()
    assert close_log == ["discord-events"]
    assert close_log.closed_once_by_worker()


def test_stop_while_idle_between_events(server_factory, close_log):
    server = server_factory()
    listener = de.DiscordEventListener("123", lambda s: None)
    listener.start()
    assert wait_until(lambda: len(server.received) >= 3)
    time.sleep(0.3)  # idle read pending (60 s timeout)
    assert timed_stop(listener) < 1.0
    assert close_log == ["discord-events"]
    assert close_log.closed_once_by_worker()


def test_stop_while_no_discord_pipe_exists(monkeypatch):
    monkeypatch.setattr(de, "_PIPE_PATH", f"\\\\.\\pipe\\erp-test-{uuid.uuid4().hex}-" + "{}")
    listener = de.DiscordEventListener("123", lambda s: None)
    listener.start()
    time.sleep(0.3)  # waiting out the 10 s retry
    assert timed_stop(listener) < 1.0


def test_pipe_read_deadline_and_cancellation(server_factory):
    """_Pipe directly: an idle read times out on schedule, and a stop event
    set mid-read cancels it at once."""
    server = server_factory(mode="silent")
    stop = threading.Event()
    stop_event = de._CreateEventW(None, True, False, None)
    try:
        pipe = de._open_pipe(stop_event, stop)
        assert pipe is not None
        started = time.monotonic()
        assert pipe.read_some(8, 0.5) == b""
        assert 0.4 < time.monotonic() - started < 1.5
        threading.Timer(0.3, de._SetEvent, args=(stop_event,)).start()
        started = time.monotonic()
        with pytest.raises(de._Stopped):
            pipe.read_some(8, 30)
        assert time.monotonic() - started < 1.0
        pipe.close()
        pipe.close()  # idempotent
    finally:
        de._CloseHandle(stop_event)
    assert server.connected.is_set()


def test_restart_after_a_stop_that_outlived_its_wait(server_factory, close_log, monkeypatch):
    """stop() gave up waiting (the worker was still finishing), so it kept
    its stop event set; a later start() must clear it, not stop at once."""
    first = server_factory()
    listener = de.DiscordEventListener("123", lambda s: None)
    listener.start()
    assert wait_until(lambda: len(first.received) >= 3)
    monkeypatch.setattr(de, "_STOP_TIMEOUT", 0)
    listener.stop()  # returns before the worker has exited
    assert listener._stop_event is not None
    listener._thread.join(5)
    assert not listener._thread.is_alive()

    join = frame(1, {"cmd": "DISPATCH", "evt": "ACTIVITY_JOIN", "data": {"secret": "s2"}})
    server_factory(after_subscribe=join)
    joins = []
    listener._on_join = joins.append
    monkeypatch.setattr(de, "_STOP_TIMEOUT", 5.0)
    listener.start()
    assert wait_until(lambda: joins == ["s2"])
    assert timed_stop(listener) < 1.0
    assert close_log.closed_once_by_worker()
