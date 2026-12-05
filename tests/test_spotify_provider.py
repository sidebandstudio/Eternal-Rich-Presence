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
    monkeypatch.setattr(
        SpotifyProvider, "_interactive_auth", lambda self, auth: state["auth_runs"].append(auth)
    )
    state["token_file"] = tmp_path / spotify_mod.APP_NAME / ".spotify_token_cache"
    return state


def make_provider(fake_spotipy, token=True):
    if token:
        fake_spotipy["token_file"].parent.mkdir(parents=True, exist_ok=True)
        fake_spotipy["token_file"].write_text("{}")
    p = SpotifyProvider("id", "secret")
    if p._auth_thread is not None:
        p._auth_thread.join(2)
    return p


def test_valid_cached_token_comes_online_without_sign_in(fake_spotipy):
    p = make_provider(fake_spotipy)
    assert p._sp is not None and p.last_error is None
    assert fake_spotipy["auth_runs"] == []
    # 429 is not retried inside the call: urllib3 would sleep Retry-After.
    assert 429 not in fake_spotipy["clients"][0]["status_forcelist"]
    assert 503 not in fake_spotipy["clients"][0]["status_forcelist"]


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
    assert spotify_mod._retry_after_seconds({"Retry-After": "-3"}) == 1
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
