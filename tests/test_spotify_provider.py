# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.


"""Tests for SpotifyProvider: mapping the GET /me/player response (which
must survive missing or mistyped fields), 429 back-off, and recovery from
an expired sign-in. A stand-in spotipy is used; no network."""

import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import providers.spotify as spotify_mod  # noqa: E402
from providers.spotify import SpotifyProvider  # noqa: E402

parse = SpotifyProvider._track_from_playback


def playback(**item_overrides):
    item = {
        "name": "Song",
        "duration_ms": 200_500,
        "external_urls": {"spotify": "https://open.spotify.com/track/t1"},
        "artists": [
            {"name": "Band", "external_urls": {"spotify": "https://open.spotify.com/artist/a1"}},
            {"name": "Guest"},
        ],
        "album": {
            "name": "LP",
            "images": [
                {"url": "https://i.scdn.co/image/640", "width": 640},
                {"url": "https://i.scdn.co/image/300", "width": 300},
                {"url": "https://i.scdn.co/image/64", "width": 64},
            ],
        },
    }
    item.update(item_overrides)
    return {"is_playing": True, "progress_ms": 61_900, "item": item}


def test_maps_track_and_public_urls():
    t = parse(playback())
    assert (t.title, t.artist, t.album) == ("Song", "Band", "LP")
    assert (t.position_sec, t.duration_sec, t.is_playing) == (61, 200, True)
    assert t.cover_url == "https://i.scdn.co/image/300"
    assert t.track_url == "https://open.spotify.com/track/t1"
    assert t.artist_url == "https://open.spotify.com/artist/a1"
    assert t.cover_art is None  # nothing downloaded


def test_nothing_playing_or_not_a_track():
    assert parse(None) is None
    assert parse({}) is None
    assert parse({"item": None}) is None
    assert parse({"item": "episode"}) is None
    assert parse([]) is None


def test_garbage_fields_degrade_to_defaults():
    t = parse(
        {
            "progress_ms": "soon",
            "item": {
                "name": None,
                "artists": [None, "x"],
                "album": [],
                "duration_ms": -5,
                "external_urls": {"spotify": "javascript:alert(1)"},
            },
        }
    )
    assert (t.title, t.artist, t.album) == ("Unknown", "Unknown Artist", "")
    assert (t.position_sec, t.duration_sec) == (0, None)
    assert t.cover_url is None and t.track_url is None and t.artist_url is None
    assert t.is_playing is False


def test_local_file_without_images_has_no_cover_url():
    t = parse(playback(album={"name": "Local", "images": []}, is_local=True))
    assert t.cover_url is None


# --- error handling: rate limits and expired sign-ins ------------------------


class ApiError(Exception):
    """Shaped like spotipy's SpotifyException / SpotifyOauthError."""

    def __init__(self, http_status=None, headers=None, error=None):
        super().__init__(f"{http_status} {error}")
        self.http_status = http_status
        self.headers = headers
        self.error = error


class FakeCache:
    def __init__(self, cache_path):
        self.cache_path = cache_path

    def get_cached_token(self):
        return {"access_token": "t"} if os.path.exists(self.cache_path) else None


@pytest.fixture
def fake_spotipy(monkeypatch, tmp_path):
    """Install a stand-in spotipy whose token validation is scripted."""
    state = {"validate": lambda tok: tok, "clients": [], "auth_runs": []}

    class FakeOAuth:
        def __init__(self, **kw):
            self.cache_handler = kw["cache_handler"]
            state["oauth_kw"] = kw

        def validate_token(self, tok):
            return state["validate"](tok)

    mod = types.ModuleType("spotipy")
    mod.Spotify = lambda auth_manager, **kw: state["clients"].append(kw) or object()
    oauth2 = types.ModuleType("spotipy.oauth2")
    oauth2.SpotifyOAuth = FakeOAuth
    cache_handler = types.ModuleType("spotipy.cache_handler")
    cache_handler.CacheFileHandler = FakeCache
    monkeypatch.setitem(sys.modules, "spotipy", mod)
    monkeypatch.setitem(sys.modules, "spotipy.oauth2", oauth2)
    monkeypatch.setitem(sys.modules, "spotipy.cache_handler", cache_handler)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(spotify_mod, "_api_session", lambda: "no-sleep-session")
    monkeypatch.setattr(
        SpotifyProvider, "_interactive_auth", lambda self, auth: state["auth_runs"].append(auth)
    )
    state["token_file"] = tmp_path / spotify_mod.APP_NAME / ".spotify_token_cache"
    return state


def _loopback_server(handler):
    """A threading HTTP server on 127.0.0.1 that, unlike http.server's,
    doesn't look its own name up (getfqdn) in the machine's resolver."""
    import http.server
    import socketserver

    class Server(http.server.ThreadingHTTPServer):
        def server_bind(self):
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    return Server(("127.0.0.1", 0), handler)


def _loopback_session():
    """The provider's API session, ignoring the machine's proxy settings:
    the fake server is on 127.0.0.1."""
    session = spotify_mod._api_session()
    session.trust_env = False
    return session


def make_provider(fake_spotipy, token=True, **kw):
    if token:
        fake_spotipy["token_file"].parent.mkdir(parents=True, exist_ok=True)
        fake_spotipy["token_file"].write_text("{}")
    p = SpotifyProvider("id", "secret", **kw)
    if p._auth_thread is not None:
        p._auth_thread.join(2)
    return p


def test_valid_cached_token_comes_online_without_sign_in(fake_spotipy):
    p = make_provider(fake_spotipy)
    assert p._sp is not None and p.last_error is None
    assert fake_spotipy["auth_runs"] == []
    client_kw = fake_spotipy["clients"][0]
    assert client_kw["requests_session"] == "no-sleep-session"
    assert client_kw["requests_timeout"] == spotify_mod._REQUEST_TIMEOUT
    # Token refreshes are bounded too (spotipy's default is no timeout).
    assert fake_spotipy["oauth_kw"]["requests_timeout"] == spotify_mod._REQUEST_TIMEOUT


def test_offline_at_boot_keeps_the_token_and_opens_no_browser(fake_spotipy):
    def offline(tok):
        raise ConnectionError("no network")

    fake_spotipy["validate"] = offline
    p = make_provider(fake_spotipy)
    assert p._sp is not None
    assert fake_spotipy["auth_runs"] == []
    assert fake_spotipy["token_file"].exists()


def test_expired_refresh_token_at_boot_signs_in_again(fake_spotipy):
    def expired(tok):
        raise ApiError(error="invalid_grant")

    fake_spotipy["validate"] = expired
    p = make_provider(fake_spotipy)
    assert p._sp is None
    assert p.last_error == "auth_pending"
    assert len(fake_spotipy["auth_runs"]) == 1
    assert not fake_spotipy["token_file"].exists()  # never retried


def test_no_token_starts_one_sign_in(fake_spotipy):
    p = make_provider(fake_spotipy, token=False)
    assert p.last_error == "auth_pending"
    assert len(fake_spotipy["auth_runs"]) == 1


class FakeSp:
    def __init__(self, exc):
        self.exc = exc
        self.calls = 0

    def current_playback(self):
        self.calls += 1
        raise self.exc


def test_rate_limit_pauses_polling_for_retry_after(fake_spotipy, monkeypatch):
    p = make_provider(fake_spotipy)
    p._sp = FakeSp(ApiError(http_status=429, headers={"Retry-After": "120"}))
    clock = [1000.0]
    monkeypatch.setattr(spotify_mod.time, "monotonic", lambda: clock[0])
    assert p.get_now_playing() is None
    assert p.get_now_playing() is None
    assert p._sp.calls == 1  # second poll skipped, no request sent
    clock[0] += 121
    p.get_now_playing()
    assert p._sp.calls == 2


def test_retry_after_parsing_is_bounded():
    assert spotify_mod._retry_after_seconds({"Retry-After": "7"}) == 7
    assert spotify_mod._retry_after_seconds({"Retry-After": "999999"}) == 3600
    assert spotify_mod._retry_after_seconds({"Retry-After": "-3"}) == 30  # rejected
    assert spotify_mod._retry_after_seconds({"Retry-After": "Wed, 21 Oct"}) == 30
    assert spotify_mod._retry_after_seconds(None) == 30


def test_token_expiring_mid_session_signs_in_once(fake_spotipy):
    p = make_provider(fake_spotipy)
    p._sp = FakeSp(ApiError(error="invalid_grant"))
    assert p.get_now_playing() is None
    assert p._sp is None and p.last_error == "auth_pending"
    assert not fake_spotipy["token_file"].exists()
    assert len(fake_spotipy["auth_runs"]) == 1
    assert p.get_now_playing() is None  # offline until sign-in completes


def test_listen_along_on_expired_sign_in_reports_setup_needed(fake_spotipy):
    p = make_provider(fake_spotipy)

    class ExpiredSearch:
        def search(self, **kw):
            raise ApiError(error="invalid_grant")

    p._sp = ExpiredSearch()
    assert p.search_and_play("Song", "Band") is False
    assert p.last_error == "init_failed"


def test_api_calls_never_start_an_interactive_sign_in(fake_spotipy):
    p = make_provider(fake_spotipy)
    token_auth = spotify_mod._CachedTokenAuth(p._auth)
    assert token_auth.get_access_token(as_dict=True) == {"access_token": "t"}
    fake_spotipy["token_file"].unlink()  # cache lost after startup
    with pytest.raises(spotify_mod._SignInRequired):
        token_auth.get_access_token(as_dict=False)


def test_cache_loss_mid_session_routes_sign_in_to_the_worker(fake_spotipy):
    p = make_provider(fake_spotipy)
    p._sp = FakeSp(spotify_mod._SignInRequired("no token"))
    assert p.get_now_playing() is None
    assert p._sp is None and p.last_error == "auth_pending"
    assert len(fake_spotipy["auth_runs"]) == 1


# --- non-interactive mode (a short-lived Listen Along process) ---------------


def test_non_interactive_without_token_never_signs_in(fake_spotipy):
    p = make_provider(fake_spotipy, token=False, interactive=False)
    assert p._sp is None and p.last_error == "init_failed"
    assert p._auth_thread is None and fake_spotipy["auth_runs"] == []
    assert p.search_and_play("Song", "Band") is False
    assert p.last_error == "init_failed"


def test_non_interactive_expired_token_reports_not_signed_in(fake_spotipy):
    p = make_provider(fake_spotipy, interactive=False)

    class ExpiredSearch:
        def search(self, **kw):
            raise ApiError(error="invalid_grant")

    p._sp = ExpiredSearch()
    assert p.search_and_play("Song", "Band") is False
    assert p.last_error == "init_failed"
    assert fake_spotipy["auth_runs"] == []


# --- real transport / OAuth (skipped unless spotipy is installed) ------------


def _serve(status, hits):
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(1)
            self.send_response(status)
            self.send_header("Retry-After", "600")
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error": {"status": %d, "message": "slow down"}}' % status)

        def log_message(self, *a):
            pass

    server = _loopback_server(Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.parametrize("status", [429, 503])
def test_retry_after_is_not_slept_in_the_transport(status):
    import threading

    spotipy = pytest.importorskip("spotipy")
    hits = []
    server = _serve(status, hits)
    try:
        sp = spotipy.Spotify(auth="token", requests_session=_loopback_session(), requests_timeout=5)
        sp.prefix = f"http://127.0.0.1:{server.server_address[1]}/v1/"
        errors = []

        def call():
            try:
                sp.current_playback()
            except Exception as e:
                errors.append(e)

        t = threading.Thread(target=call, daemon=True)
        t.start()
        t.join(5)
        # Before the fix urllib3 slept the full 600 s here and retried.
        assert not t.is_alive()
        assert len(hits) == 1
        assert getattr(errors[0], "http_status", None) == status
        assert spotify_mod._retry_after_seconds(errors[0].headers) == 600
    finally:
        server.shutdown()


def test_real_spotipy_cache_loss_does_not_block_the_poll(tmp_path, monkeypatch):
    import json
    import threading
    import time as _time

    pytest.importorskip("spotipy")
    import webbrowser

    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: True)  # never a real tab
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runs = []
    monkeypatch.setattr(SpotifyProvider, "_interactive_auth", lambda self, a: runs.append(a))
    cache = tmp_path / spotify_mod.APP_NAME / ".spotify_token_cache"
    cache.parent.mkdir(parents=True)
    cache.write_text(
        json.dumps(
            {
                "access_token": "a",
                "refresh_token": "r",
                "token_type": "Bearer",
                "expires_at": int(_time.time()) + 3600,
                "scope": SpotifyProvider.SCOPES,
            }
        )
    )
    p = SpotifyProvider("id", "secret")
    assert p._sp is not None and runs == []
    cache.unlink()  # token cache lost after startup

    result = []
    t = threading.Thread(target=lambda: result.append(p.get_now_playing()), daemon=True)
    t.start()
    t.join(5)
    # Before the fix spotipy ran its browser flow and waited for the
    # callback on this (poll) thread.
    assert not t.is_alive()
    assert result == [None]
    if p._auth_thread is not None:
        p._auth_thread.join(2)
    assert len(runs) == 1 and p.last_error == "auth_pending"


def test_503_with_retry_after_also_defers_the_next_poll(fake_spotipy, monkeypatch):
    p = make_provider(fake_spotipy)
    p._sp = FakeSp(ApiError(http_status=503, headers={"Retry-After": "120"}))
    clock = [1000.0]
    monkeypatch.setattr(spotify_mod.time, "monotonic", lambda: clock[0])
    assert p.get_now_playing() is None
    assert p.get_now_playing() is None
    assert p._sp.calls == 1  # held off, as Spotify asked
    clock[0] += 121
    p.get_now_playing()
    assert p._sp.calls == 2


def test_503_without_retry_after_is_retried_next_poll(fake_spotipy):
    p = make_provider(fake_spotipy)
    p._sp = FakeSp(ApiError(http_status=503, headers={}))
    p.get_now_playing()
    p.get_now_playing()
    assert p._sp.calls == 2


def test_real_spotipy_server_error_reaches_the_log_as_status_and_type_only():
    """Final review, item 2: a loopback 503 through real spotipy put the
    search URL (the host's track), the server's text and the exception
    chain in the app log."""
    import http.server
    import logging
    import threading

    pytest.importorskip("spotipy")
    import spotipy

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"error": {"status": 503, "message": "diagnostic MARKER-DIAG"}}'
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = _loopback_server(Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    records = []

    class Collect(logging.Handler):
        def emit(self, record):
            records.append(self.format(record))

    collector = Collect()
    collector.setFormatter(logging.Formatter("%(name)s %(message)s"))
    watched = [logging.getLogger("erp"), logging.getLogger()]
    for target in watched:
        target.addHandler(collector)
    try:
        p = SpotifyProvider("", "")  # not configured: no sign-in
        p._sp = spotipy.Spotify(
            auth="token", requests_session=_loopback_session(), requests_timeout=5
        )
        p._sp.prefix = f"http://127.0.0.1:{server.server_address[1]}/v1/"
        assert p.search_and_play("MARKER-TITLE", "MARKER-ARTIST") is False
    finally:
        for target in watched:
            target.removeHandler(collector)
        server.shutdown()
        server.server_close()
    text = "\n".join(records)
    assert "search_and_play failed: SpotifyException (HTTP 503)" in text
    for leak in ("MARKER-DIAG", "127.0.0.1", "/v1/search", "Traceback", "MARKER-TITLE?"):
        assert leak not in text
    assert all(not r.startswith(("spotipy", "urllib3", "requests")) for r in records)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("120", 120.0),
        ("0", 1.0),
        ("-5", 30.0),  # negative: rejected, default
        ("nan", 30.0),
        ("inf", 30.0),
        ("1e400", 30.0),
        ("soon", 30.0),
        (None, 30.0),
        ("Wed, 21 Oct 2015 07:28:00 GMT", 1.0),  # a date already past
        ("Fri, 31 Dec 9999 23:59:59 GMT", 3600.0),  # capped
    ],
)
def test_retry_after_parsing(value, expected):
    headers = {} if value is None else {"Retry-After": value}
    assert spotify_mod._retry_after_seconds(headers) == expected


def test_retry_after_http_date_in_the_future():
    import email.utils
    import time as _time

    when = email.utils.formatdate(_time.time() + 90, usegmt=True)
    assert 85 <= spotify_mod._retry_after_seconds({"Retry-After": when}) <= 91
