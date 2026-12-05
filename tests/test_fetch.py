# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Tests for the artwork requests' total deadline and send gate, against a
local HTTP server (no internet)."""

import os
import socket
import sys
import threading
import time
import urllib.request

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import utils  # noqa: E402


class Server:
    """Local TCP server; ``respond(conn, request_bytes)`` answers each
    connection. Records what each connection sent."""

    def __init__(self, respond):
        self.respond = respond
        self.requests = []
        self.connections = 0
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        with conn:
            conn.settimeout(3)
            data = b""
            try:
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    data += chunk
            except OSError:
                return
            self.requests.append(data)
            try:
                self.respond(conn, data)
            except OSError:
                pass

    def url(self, path="/x"):
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self):
        self.sock.close()


@pytest.fixture
def server():
    servers = []

    def make(respond):
        s = Server(respond)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.close()


def ok(body):
    def respond(conn, _req):
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body
        )

    return respond


def slow_drip(conn, _req):
    """Headers at once, then one body byte every 0.2 s for a minute."""
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
    for _ in range(300):
        conn.sendall(b"x")
        time.sleep(0.2)


def slow_headers(conn, _req):
    """The status line itself, one byte every 0.2 s."""
    for ch in b"HTTP/1.1 200 OK\r\nX-Pad: " + b"a" * 300:
        conn.sendall(bytes([ch]))
        time.sleep(0.2)


def test_fetch_returns_the_body(server):
    s = server(ok(b"hello"))
    assert utils._fetch(urllib.request.Request(s.url()), 5.0, 1024) == b"hello"


@pytest.mark.parametrize("respond", [slow_drip, slow_headers])
def test_slow_drip_response_cannot_outlive_the_deadline(server, respond):
    s = server(respond)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        utils._fetch(urllib.request.Request(s.url()), 1.0, 1024)
    # Each byte arrives well inside the socket timeout; only the total
    # deadline ends this.
    assert time.monotonic() - started < 2.0


def test_gate_sends_the_request_only_when_it_says_so(server):
    s = server(ok(b"fine"))
    calls = []

    def refuse(send):
        calls.append("asked")
        return False

    with pytest.raises(utils._NotAdmitted):
        utils._fetch(urllib.request.Request(s.url("/secret-title")), 5.0, 1024, gate=refuse)
    time.sleep(0.2)
    assert calls == ["asked"]
    assert s.connections == 1  # connected, but...
    assert s.requests == []  # ...the request never left

    def admit(send):
        send()
        return True

    body = utils._fetch(urllib.request.Request(s.url("/t")), 5.0, 1024, gate=admit)
    assert body == b"fine"
    assert s.requests[0].startswith(b"GET /t ")


def test_lookup_gives_up_at_its_deadline(server, monkeypatch):
    s = server(slow_drip)
    monkeypatch.setattr(utils, "_ITUNES_SEARCH_URL", s.url("/search"))
    monkeypatch.setattr(utils, "_LOOKUP_DEADLINE", 1.0)
    started = time.monotonic()
    assert utils.lookup_itunes_catalog("Song", "Band") is None
    assert time.monotonic() - started < 2.0


def test_upload_gives_up_at_its_deadline_and_honours_the_gate(server, monkeypatch):
    s = server(slow_drip)
    host = dict(utils._UPLOAD_HOSTS[0], url=s.url("/api.php"))
    monkeypatch.setattr(utils, "_UPLOAD_HOSTS", (host,))
    real_post = utils._multipart_post
    monkeypatch.setattr(
        utils, "_multipart_post", lambda *a, **k: real_post(*a, **dict(k, deadline=1.0))
    )
    started = time.monotonic()
    assert utils.upload_cover_art(b"\x89PNG\r\n\x1a\nart") is None
    assert time.monotonic() - started < 2.0
    before = len(s.requests)
    assert utils.upload_cover_art(b"\x89PNG\r\n\x1a\nart", gate=lambda send: False) is None
    time.sleep(0.2)
    assert len(s.requests) == before  # vetoed: nothing sent
