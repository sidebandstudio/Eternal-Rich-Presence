# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.


"""Tests for SpotifyProvider's mapping of the GET /me/player response, which
must survive missing or mistyped fields from the network."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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
