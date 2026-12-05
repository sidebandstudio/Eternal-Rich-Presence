# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Native Windows tests: DiscordPresence with the real pypresence against a
named-pipe server (pywin32, a private pipe name, never Discord's).

Covers a normal connect and update, a READY that arrives after
disconnect(), and pipe discovery slower than the handshake deadline.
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

if sys.platform == "win32":
    pywintypes = pytest.importorskip("pywintypes")
    win32file = pytest.importorskip("win32file")
    win32pipe = pytest.importorskip("win32pipe")
    baseclient = pytest.importorskip("pypresence.baseclient")

import presence as presence_mod  # noqa: E402
from presence import DiscordConnectionError, DiscordPresence  # noqa: E402
from providers.base import TrackInfo  # noqa: E402


def frame(op, payload):
    body = json.dumps(payload).encode()
    return struct.pack("<II", op, len(body)) + body


class FakeDiscordPipe:
    """One-connection named-pipe server answering like Discord: READY after
    ``ready_delay`` seconds, then an ack for every command. ``events``
    records each frame's op (and command) and "eof" when the client
    closes."""

    def __init__(self, ready_delay=0.0):
        self.path = f"\\\\.\\pipe\\erp-test-{uuid.uuid4().hex}"
        self.ready_delay = ready_delay
        self.reply_delay = 0.0
        self.events = []
        self.activities = []
        self.handle = win32pipe.CreateNamedPipe(
            self.path,
            win32pipe.PIPE_ACCESS_DUPLEX,
            win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | win32pipe.PIPE_WAIT,
            1,
            65536,
            65536,
            0,
            None,
        )
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _exact(self, n):
        out = b""
        while len(out) < n:
            _, chunk = win32file.ReadFile(self.handle, n - len(out))
            out += chunk
        return out

    def _serve(self):
        try:
            win32pipe.ConnectNamedPipe(self.handle, None)
        except pywintypes.error:
            return
        try:
            while True:
                op, length = struct.unpack("<II", self._exact(8))
                payload = json.loads(self._exact(length)) if length else {}
                self.events.append((op, payload.get("cmd")))
                if op == 0:
                    time.sleep(self.ready_delay)
                    win32file.WriteFile(
                        self.handle, frame(1, {"cmd": "DISPATCH", "evt": "READY", "data": {}})
                    )
                elif op == 1:
                    self.activities.append((payload.get("args") or {}).get("activity"))
                    time.sleep(self.reply_delay)
                    ack = {"cmd": payload.get("cmd"), "evt": None, "data": {}}
                    win32file.WriteFile(self.handle, frame(1, ack))
        except pywintypes.error:
            self.events.append(("eof", None))

    def close(self):
        try:
            win32pipe.DisconnectNamedPipe(self.handle)
        except pywintypes.error:
            pass
        win32file.CloseHandle(self.handle)
        self.thread.join(5)


@pytest.fixture
def discord_pipe(monkeypatch):
    servers = []

    def make(ready_delay=0.0, discovery_delay=0.0):
        server = FakeDiscordPipe(ready_delay)
        servers.append(server)

        def get_ipc_path(pipe=None):
            time.sleep(discovery_delay)  # pypresence lists \\?\pipe\ synchronously
            return server.path

        monkeypatch.setattr(baseclient, "get_ipc_path", get_ipc_path)
        return server

    yield make
    for server in servers:
        server.close()


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def track():
    return TrackInfo(title="Song", artist="Band", album="LP", position_sec=5, duration_sec=200)


def test_connect_update_and_disconnect_over_a_real_pipe(discord_pipe):
    server = discord_pipe()
    dp = DiscordPresence("123", cover_upload=False)
    dp.connect()
    assert dp.is_connected
    dp.update(track(), "Spotify")
    assert (1, "SET_ACTIVITY") in server.events
    dp.disconnect()
    assert not dp.is_connected
    assert wait_until(lambda: server.events[-1:] in ([(2, None)], [("eof", None)]))


def test_ready_after_disconnect_is_closed_not_published(discord_pipe):
    server = discord_pipe(ready_delay=0.8)
    dp = DiscordPresence("123", cover_upload=False)
    outcome = []

    def connect():
        try:
            dp.connect()
            outcome.append("connected")
        except Exception as e:
            outcome.append(type(e).__name__)

    t = threading.Thread(target=connect, daemon=True)
    t.start()
    assert wait_until(lambda: server.events[:1] == [(0, None)])
    dp.disconnect()  # while READY is still on its way
    t.join(5)
    assert outcome == ["DiscordConnectionError"]
    assert not dp.is_connected
    # The late connection was closed and never carried an activity.
    assert wait_until(lambda: ("eof", None) in server.events)
    assert all(op != 1 for op, _ in server.events)


def test_slow_pipe_discovery_is_inside_the_deadline(discord_pipe, monkeypatch):
    monkeypatch.setattr(DiscordPresence, "_HANDSHAKE_TIMEOUT", 0.5)
    server = discord_pipe(discovery_delay=1.5)
    dp = DiscordPresence("123", cover_upload=False)
    started = time.monotonic()
    with pytest.raises((TimeoutError, DiscordConnectionError)):
        dp.connect()
    assert time.monotonic() - started < 1.0
    attempt = dp._connecting
    attempt.join(5)
    assert not attempt.is_alive()
    assert not dp.is_connected  # the late attempt published nothing
    if server.events:  # it connected after giving up: closed, never used
        assert wait_until(lambda: ("eof", None) in server.events)
        assert all(op != 1 for op, _ in server.events)


ART = "https://is1-ssl.mzstatic.com/image/thumb/a/512x512bb.jpg"


def _artwork_presence(monkeypatch):
    found = {"cover_url": ART, "track_url": None, "artist_url": None}
    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", lambda *a, **k: found)
    return DiscordPresence("123", cover_upload=True, media_runner=lambda job: job())


def test_opt_out_before_the_write_withdraws_the_artwork_payload(discord_pipe, monkeypatch):
    server = discord_pipe()
    dp = _artwork_presence(monkeypatch)
    dp.connect()
    real_build = presence_mod.build_join_secret

    def build_then_user_opts_out(*args):
        toggle = threading.Thread(target=dp.set_cover_upload, args=(False,), daemon=True)
        toggle.start()
        toggle.join(2)
        return real_build(*args)

    monkeypatch.setattr(presence_mod, "build_join_secret", build_then_user_opts_out)
    dp.update(track(), "Apple Music")
    assert [a["assets"]["large_image"] for a in server.activities] == ["apple_music"]
    dp.disconnect()


def test_opt_out_does_not_wait_for_a_slow_discord_reply(discord_pipe, monkeypatch):
    server = discord_pipe()
    dp = _artwork_presence(monkeypatch)
    dp.connect()
    dp.update(track(), "Apple Music")
    assert server.activities[-1]["assets"]["large_image"] == ART
    server.reply_delay = 2.0
    dp._last_update_time = 0
    sender = threading.Thread(target=dp.update, args=(track(), "Apple Music"), daemon=True)
    sender.start()
    assert wait_until(lambda: len(server.activities) == 2)
    started = time.monotonic()
    dp.set_cover_upload(False)
    assert time.monotonic() - started < 0.2
    sender.join(5)
    server.reply_delay = 0.0
    dp.update(track(), "Apple Music")
    assert server.activities[-1]["assets"]["large_image"] == "apple_music"
    dp.disconnect()
