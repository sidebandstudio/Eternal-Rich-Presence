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

# Bounds on elapsed time compare a request's deadline with the unbounded
# case each test sets up (a 60 s drip, a 10 s resolver stall). The slack is
# wide so a loaded machine, or two test runs at once, can't fail them.
SLACK = 4.0


class Server:
    """Local TCP server; ``respond(conn, request_bytes)`` answers each
    connection. Records what each connection sent."""

    def __init__(self, respond):
        self.respond = respond
        self.requests = []
        self.connections = 0
        self.finished = 0  # connections the server is done with
        self._done = threading.Condition()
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
        try:
            self._handle(conn)
        finally:
            with self._done:
                self.finished += 1
                self._done.notify_all()

    def wait_finished(self, count, timeout=10.0):
        """Wait until ``count`` connections have ended (the client closed
        or reset them, or the response is done)."""
        with self._done:
            return self._done.wait_for(lambda: self.finished >= count, timeout)

    def _handle(self, conn):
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
    # deadline ends this (the drip would last 60 s).
    assert time.monotonic() - started < 1.0 + SLACK


def test_gate_sends_the_request_only_when_it_says_so(server):
    s = server(ok(b"fine"))
    calls = []

    def refuse(cancel):
        calls.append("asked")
        return False

    with pytest.raises(utils._NotAdmitted):
        utils._fetch(urllib.request.Request(s.url("/secret-title")), 5.0, 1024, gate=refuse)
    assert s.wait_finished(1)  # the client hung up
    assert calls == ["asked"]
    assert s.connections == 1  # connected, but...
    assert s.requests == []  # ...the request never left

    def admit(cancel):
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
    assert time.monotonic() - started < 1.0 + SLACK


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
    assert time.monotonic() - started < 1.0 + SLACK
    assert s.wait_finished(1)  # the timed-out upload's connection is over
    before = len(s.requests)
    assert utils.upload_cover_art(b"\x89PNG\r\n\x1a\nart", gate=lambda send: False) is None
    assert s.wait_finished(2)  # the vetoed one connected and hung up...
    assert len(s.requests) == before  # ...without sending anything


# --- final review, item 4: name resolution and connecting are inside the
# --- deadline -------------------------------------------------------------------


def test_stalled_name_resolution_cannot_outlive_the_deadline(monkeypatch, server):
    """Never reaches the machine's resolver: the stalled lookups end with a
    synthetic failure, and the last request gets a synthetic address."""
    release, both_stalled = threading.Event(), threading.Event()
    calls = []

    def stalled(host, *args, **kwargs):
        calls.append(host)
        if len(calls) == 2:
            both_stalled.set()
        release.wait(10)
        raise socket.gaierror(socket.EAI_NONAME, "synthetic: no such name")

    monkeypatch.setattr(utils.socket, "getaddrinfo", stalled)
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            utils._fetch(urllib.request.Request("http://artwork.invalid/x"), 1.0, 1024)
        # Before the fix this waited for the resolver (10 s here).
        assert time.monotonic() - started < 1.0 + SLACK
        # Stuck resolutions hold their slots; later requests fail at once
        # instead of starting more threads.
        with pytest.raises(TimeoutError):
            utils._fetch(urllib.request.Request("http://artwork.invalid/y"), 1.0, 1024)
        # Both helpers are inside the stalled lookup (they start on their
        # own threads, which a loaded machine may schedule late).
        assert both_stalled.wait(SLACK)
        resolvers = [t for t in threading.enumerate() if t.name == "erp-resolve"]
        with pytest.raises(TimeoutError, match="stalled"):
            utils._fetch(urllib.request.Request("http://artwork.invalid/z"), 5.0, 1024)
        # Refused without a lookup: no third call, no new helper thread.
        assert len(calls) == 2
        assert [t for t in threading.enumerate() if t.name == "erp-resolve"] == resolvers
        assert len(resolvers) <= 2
    finally:
        release.set()
    for t in [t for t in threading.enumerate() if t.name == "erp-resolve"]:
        t.join(5)
    assert calls == ["artwork.invalid", "artwork.invalid"]

    # Both slots are free again once the stalled calls have returned.
    assert utils._RESOLVER_SLOTS.acquire(blocking=False)
    assert utils._RESOLVER_SLOTS.acquire(blocking=False)
    utils._RESOLVER_SLOTS.release()
    utils._RESOLVER_SLOTS.release()
    s = server(ok(b"resolved"))
    synthetic = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", s.port))]
    monkeypatch.setattr(utils.socket, "getaddrinfo", lambda *a, **k: synthetic)
    for name in ("a", "b", "c"):  # more requests than slots, one after another
        url = f"http://artwork-{name}.invalid:{s.port}/x"
        assert utils._fetch(urllib.request.Request(url), 5.0, 1024) == b"resolved"


def test_stalled_connect_cannot_outlive_the_deadline(monkeypatch):
    seen = []

    class StallingSocket(socket.socket):
        def connect(self, address):
            seen.append(self.gettimeout())
            time.sleep(self.gettimeout() or 0)  # a SYN nobody answers
            raise TimeoutError("timed out")

    monkeypatch.setattr(utils.socket, "socket", StallingSocket)
    started = time.monotonic()
    with pytest.raises((TimeoutError, OSError)):
        utils._fetch(urllib.request.Request("http://127.0.0.1:9/x"), 0.3, 1024)
    # What bounds it: each connect attempt waits at most the time left.
    assert seen and all(t <= 0.3 for t in seen)
    assert time.monotonic() - started < 0.3 + SLACK


def test_cancel_aborts_a_request_waiting_for_its_response(server):
    received, hold = threading.Event(), threading.Event()

    def never_answer(conn, _req):
        received.set()
        hold.wait(30)

    s = server(never_answer)
    cancels, outcome = [], []

    def admit(cancel):
        cancels.append(cancel)
        return True

    def fetch():
        try:
            utils._fetch(urllib.request.Request(s.url()), 30.0, 1024, gate=admit)
            outcome.append("answered")
        except Exception as e:
            outcome.append(type(e))

    worker = threading.Thread(target=fetch, daemon=True)
    worker.start()
    try:
        assert received.wait(10)  # the request is out, waiting for an answer
        cancels[0]()
        worker.join(10)  # far less than the 30 s the host would hold it
        assert not worker.is_alive()
        assert outcome == [utils._NotAdmitted]
    finally:
        hold.set()


def test_loopback_requests_bypass_a_system_proxy(server, monkeypatch):
    """urllib reads the system's proxy settings when no proxy variable is
    set; the suite's NO_PROXY=* keeps loopback tests off any proxy."""
    proxies = {"http": "http://localhost:9", "https": "http://localhost:9"}
    monkeypatch.setattr(urllib.request, "getproxies", lambda: proxies)
    # The system's own bypass list (macOS, Windows) exempts nothing here, so
    # a machine that already exempts loopback can't mask a missing NO_PROXY.
    for name in ("proxy_bypass_macosx_sysconf", "proxy_bypass_registry"):
        monkeypatch.setattr(urllib.request, name, lambda host: False, raising=False)
    s = server(ok(b"direct"))
    assert utils._fetch(urllib.request.Request(s.url()), 5.0, 1024) == b"direct"
    assert s.requests  # reached the server itself, not the proxy


# --- the watchdog itself, with a controlled timer and clock ---------------------


class FakeTimer:
    """Stands in for threading.Timer: records its interval and fires only
    when the test says so."""

    made: list = []

    def __init__(self, interval, function, args=None, kwargs=None):
        self.interval, self.function = interval, function
        self.args, self.kwargs = args or (), kwargs or {}
        self.started = self.cancelled = False
        self.daemon = False
        FakeTimer.made.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        self.function(*self.args, **self.kwargs)


@pytest.fixture
def fake_timer(monkeypatch):
    FakeTimer.made = []
    monkeypatch.setattr(utils.threading, "Timer", FakeTimer)
    return FakeTimer.made


def test_watchdog_fires_at_the_deadline_and_not_before(fake_timer, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(utils.time, "monotonic", lambda: now[0])
    a, b = socket.socketpair()
    try:
        with utils._Guard(1.0, None) as guard:
            (timer,) = fake_timer
            assert timer.started and timer.interval == 1.0  # armed for the deadline
            guard.watch(a)
            now[0] = 1000.999
            assert guard.remaining() > 0 and not guard.expired
            a.sendall(b"still usable")  # nothing aborted before the deadline
            assert b.recv(64) == b"still usable"
            now[0] = 1001.0
            assert guard.remaining() == 0  # due exactly at the deadline
            # The probe's one-second bound starts before the timer fires, so
            # a slow callback and a deferred abort both use it up.
            started = time.perf_counter()
            timer.fire()
            assert guard.expired
            left = 1.0 - (time.perf_counter() - started)
            assert left > 0, "the watchdog's callback took over a second"
            b.settimeout(left)
            # The peer sees the connection end at once: EOF from the
            # shutdown, or a reset where the abort also closes (Windows).
            try:
                assert b.recv(64) == b""
            except ConnectionResetError:
                pass
            except TimeoutError:
                pytest.fail("the socket was not shut down when the watchdog fired")
        assert timer.cancelled
    finally:
        a.close()
        b.close()


def test_only_the_watchdog_ends_a_dripping_request(server, fake_timer):
    """Through _fetch: the watchdog is armed with the request's deadline,
    nothing else ends a dripping response, and firing it ends the request
    at once."""
    s = server(slow_drip)
    outcome = []

    def fetch():
        try:
            utils._fetch(urllib.request.Request(s.url()), 1.0, 1024)
            outcome.append("finished")
        except Exception as e:
            outcome.append(type(e))

    worker = threading.Thread(target=fetch, daemon=True)
    worker.start()
    deadline = time.monotonic() + 10
    while not (fake_timer and s.requests) and time.monotonic() < deadline:
        time.sleep(0.01)
    (timer,) = fake_timer
    assert timer.started and timer.interval == 1.0
    worker.join(1.5)  # past the deadline, but the watchdog hasn't fired
    assert worker.is_alive() and outcome == []
    timer.fire()
    worker.join(SLACK)
    assert outcome == [TimeoutError]
