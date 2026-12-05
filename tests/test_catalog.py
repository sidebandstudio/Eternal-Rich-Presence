# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.


"""Tests for the keyless iTunes Search lookup that supplies public artwork
and catalog links: exact-song matching, URL hygiene, and fail-soft parsing
of whatever the network hands back. No real network calls."""

import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import utils  # noqa: E402
from utils import (  # noqa: E402
    _catalog_links,
    _pick_itunes_result,
    lookup_itunes_catalog,
    public_url_ok,
)


def song(name, artist, album="", **extra):
    return {"trackName": name, "artistName": artist, "collectionName": album, **extra}


def test_pick_requires_exact_title_and_overlapping_artist():
    results = [song("Hello Again", "Adele"), song("Hello", "Lionel Richie"), song("Hello", "Adele")]
    assert _pick_itunes_result(results, "Hello", "Adele") is results[2]
    assert _pick_itunes_result(results, "hello ", "ADELE") is results[2]
    assert _pick_itunes_result(results, "Goodbye", "Adele") is None


def test_pick_prefers_same_album():
    single = song("Song", "Band", "Song - Single")
    lp = song("Song", "Band", "The Album")
    assert _pick_itunes_result([single, lp], "Song", "Band", "The Album") is lp
    # Album unknown or not in the results: the same song elsewhere still wins.
    assert _pick_itunes_result([single, lp], "Song", "Band", "Other") is single


def test_pick_survives_garbage():
    assert _pick_itunes_result(None, "Song", "Band") is None
    assert _pick_itunes_result("nope", "Song", "Band") is None
    assert _pick_itunes_result([None, 3, {"trackName": None}], "Song", "Band") is None
    assert _pick_itunes_result([song("Song", "")], "Song", "Band") is None
    assert _pick_itunes_result([song("", "Band")], "", "Band") is None


def test_catalog_links_upscale_art_and_drop_bad_urls():
    links = _catalog_links(
        {
            "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/x/source/100x100bb.jpg",
            "trackViewUrl": "https://music.apple.com/us/album/a?i=1",
            "artistViewUrl": "http://insecure.example/artist",
        }
    )
    assert links["cover_url"] == "https://is1-ssl.mzstatic.com/image/thumb/x/source/512x512bb.jpg"
    assert links["track_url"] == "https://music.apple.com/us/album/a?i=1"
    assert links["artist_url"] is None
    assert _catalog_links({"artworkUrl100": 42}) == {
        "cover_url": None,
        "track_url": None,
        "artist_url": None,
    }


def test_public_url_ok():
    assert public_url_ok("https://i.scdn.co/image/abc")
    assert not public_url_ok("http://i.scdn.co/image/abc")
    assert not public_url_ok("https://" + "a" * 260)
    assert not public_url_ok(None)
    assert not public_url_ok(b"https://bytes")


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_urlopen(body, sent):
    def _open(req, timeout=None):
        sent.append(req.full_url)
        if isinstance(body, Exception):
            raise body
        return FakeResponse(body)

    return _open


def test_lookup_returns_links_on_match(monkeypatch):
    sent = []
    payload = {
        "results": [
            song(
                "Song",
                "Band",
                "LP",
                artworkUrl100="https://is1-ssl.mzstatic.com/a/100x100bb.jpg",
                trackViewUrl="https://music.apple.com/us/album/lp?i=9",
            )
        ]
    }
    monkeypatch.setattr(
        utils.urllib.request, "urlopen", fake_urlopen(json.dumps(payload).encode(), sent)
    )
    links = lookup_itunes_catalog("Song", "Band", "LP")
    assert links["cover_url"] == "https://is1-ssl.mzstatic.com/a/512x512bb.jpg"
    assert links["track_url"] == "https://music.apple.com/us/album/lp?i=9"
    # Only the title and artist leave the machine, to Apple.
    assert sent[0].startswith("https://itunes.apple.com/search?term=Song+Band&")
    assert "LP" not in sent[0]


def test_lookup_distinguishes_miss_from_failure(monkeypatch):
    sent = []
    monkeypatch.setattr(utils.urllib.request, "urlopen", fake_urlopen(b'{"results": []}', sent))
    assert lookup_itunes_catalog("Song", "Band") == {}
    monkeypatch.setattr(utils.urllib.request, "urlopen", fake_urlopen(b"<html>", sent))
    assert lookup_itunes_catalog("Song", "Band") is None  # garbage body
    monkeypatch.setattr(utils.urllib.request, "urlopen", fake_urlopen(b"[1, 2]", sent))
    assert lookup_itunes_catalog("Song", "Band") == {}
    monkeypatch.setattr(utils.urllib.request, "urlopen", fake_urlopen(OSError("offline"), sent))
    assert lookup_itunes_catalog("Song", "Band") is None
    assert lookup_itunes_catalog("  ", "Band") == {}  # nothing to search for
