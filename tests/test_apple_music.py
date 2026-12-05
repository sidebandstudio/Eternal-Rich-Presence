# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Tests for the pure Apple Music helpers: AUMID source matching and the SMTC
position compensation under both pywinrt projections of last_updated_time."""

import os
import sys
import time
from datetime import UTC, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from providers.apple_music import (  # noqa: E402
    _WIN_EPOCH_OFFSET,
    _buffer_bytes,
    _looks_like_apple_source,
    _smtc_elapsed_since_update,
    _split_artist_album,
)


class Timeline:
    def __init__(self, lut):
        self.last_updated_time = lut


def test_looks_like_apple_source():
    assert _looks_like_apple_source("AppleInc.AppleMusicWin_nzyj5cx40ttqa!App")
    assert _looks_like_apple_source("iTunes.exe")
    assert _looks_like_apple_source("Apple Music")
    assert not _looks_like_apple_source("Spotify.exe")
    assert not _looks_like_apple_source("Chrome_1234")
    assert not _looks_like_apple_source("")
    assert not _looks_like_apple_source(None)


def test_elapsed_with_datetime_projection():
    # Current pywinrt projects DateTime as a timezone-aware datetime — the
    # old universal_time-only code silently returned 0.0 here.
    tl = Timeline(datetime.now(UTC) - timedelta(seconds=10))
    assert 9.0 <= _smtc_elapsed_since_update(tl) <= 13.0


def test_elapsed_with_filetime_projection():
    class FileTime:
        universal_time = int((time.time() - 10) * 10_000_000) + _WIN_EPOCH_OFFSET

    assert 9.0 <= _smtc_elapsed_since_update(Timeline(FileTime())) <= 13.0


def test_elapsed_never_negative():
    tl = Timeline(datetime.now(UTC) + timedelta(seconds=60))  # clock skew
    assert _smtc_elapsed_since_update(tl) == 0.0


def test_elapsed_degrades_to_zero():
    assert _smtc_elapsed_since_update(Timeline(None)) == 0.0
    assert _smtc_elapsed_since_update(object()) == 0.0

    class WeirdFileTime:
        universal_time = 0

    assert _smtc_elapsed_since_update(Timeline(WeirdFileTime())) == 0.0


def test_elapsed_ignores_default_or_ancient_timestamps():
    # An app that never stamps the timeline reports 1601-01-01 (or similar);
    # "elapsed since then" must not be added to the position.
    tl = Timeline(datetime(1601, 1, 1, tzinfo=UTC))
    assert _smtc_elapsed_since_update(tl) == 0.0
    tl = Timeline(datetime.now(UTC) - timedelta(days=3))
    assert _smtc_elapsed_since_update(tl) == 0.0


def test_split_apple_music_packed_artist():
    # Apple Music for Windows: album empty, "Artist — Album" in the artist.
    assert _split_artist_album("Sik-K & Lil Moshpit \u2014 K-FLIP+", "") == (
        "Sik-K & Lil Moshpit",
        "K-FLIP+",
    )
    # Classical: composer and performer stay together as the artist.
    assert _split_artist_album("Bach \u2014 Glenn Gould \u2014 Goldberg Variations", "") == (
        "Bach \u2014 Glenn Gould",
        "Goldberg Variations",
    )


def test_split_leaves_proper_metadata_alone():
    assert _split_artist_album("Artist \u2014 Thing", "Real Album") == (
        "Artist \u2014 Thing",
        "Real Album",
    )
    assert _split_artist_album("Artist - Single", "") == ("Artist - Single", "")
    assert _split_artist_album("AC\u2014DC", "") == ("AC\u2014DC", "")  # unspaced dash
    assert _split_artist_album(" \u2014 Album", "") == (" \u2014 Album", "")
    assert _split_artist_album("Artist \u2014 ", "") == ("Artist \u2014 ", "")


class FakeBuffer(bytearray):
    def __init__(self, data, length):
        super().__init__(data)
        self.length = length


def test_buffer_bytes_uses_filled_length():
    assert _buffer_bytes(FakeBuffer(b"abcdef", 3)) == b"abc"
    assert _buffer_bytes(FakeBuffer(b"\0" * 8, 0)) is None  # nothing was read
    assert _buffer_bytes(object()) is None
