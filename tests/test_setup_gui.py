# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Tests for the setup window's field validation: garbage, very long,
Unicode and quote-laden input in every field. No display or Tk needed."""

import os
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from setup_gui import _validate_fields, _write_config  # noqa: E402
from utils import read_config_values  # noqa: E402

GOOD = {
    "CLIENT_ID": "1475237860218241064",
    "ASSET_KEY": "apple_music",
    "SPOTIFY_CLIENT_ID": "0123456789abcdef0123456789abcdef",
    "SPOTIFY_CLIENT_SECRET": "fedcba9876543210fedcba9876543210",
    "SPOTIFY_REDIRECT_URI": "http://127.0.0.1:8888/callback",
}
TEXT_FIELDS = ["ASSET_KEY", "SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REDIRECT_URI"]


def _with(**changes):
    return {**GOOD, **changes}


def test_good_values_pass():
    assert _validate_fields(GOOD) is None


def test_spotify_may_be_left_blank():
    blank = _with(SPOTIFY_CLIENT_ID="", SPOTIFY_CLIENT_SECRET="", SPOTIFY_REDIRECT_URI="")
    assert _validate_fields(blank) is None


@pytest.mark.parametrize(
    "cid",
    ["", "YOUR_DISCORD_CLIENT_ID", "abc", "1234", "١٤٧٥٢٣٧٨٦٠٢١٨٢٤١٠٦٤", "1475237860218241064x"],
)
def test_bad_client_ids(cid):
    assert "Client ID" in _validate_fields(_with(CLIENT_ID=cid))


def test_asset_key_required():
    assert "required" in _validate_fields(_with(ASSET_KEY=""))


@pytest.mark.parametrize("field", TEXT_FIELDS)
@pytest.mark.parametrize(
    "garbage",
    ["曲🎵ünï", "has space", "line\nbreak", "tab\there", "nul\x00byte", "“smart”", "x" * 257],
)
def test_garbage_in_every_field_is_rejected(field, garbage):
    if field == "SPOTIFY_REDIRECT_URI":
        garbage = "http://127.0.0.1/" + garbage
    assert _validate_fields(_with(**{field: garbage})) is not None


def test_half_spotify_credentials_rejected():
    assert "both" in _validate_fields(_with(SPOTIFY_CLIENT_SECRET=""))
    assert "both" in _validate_fields(_with(SPOTIFY_CLIENT_ID=""))


@pytest.mark.parametrize(
    "uri,needle",
    [
        ("ftp://127.0.0.1/cb", "http"),
        ("127.0.0.1:8888/callback", "http"),
        ("http://", "http"),
        ("http://127.0.0.1:abc/callback", "port"),
        ("http://127.0.0.1:99999/callback", "port"),
        ("http://[::1/callback", "http"),  # unmatched bracket: urlsplit raises
    ],
)
def test_bad_redirect_uris(uri, needle):
    assert needle in _validate_fields(_with(SPOTIFY_REDIRECT_URI=uri))


def test_quote_laden_values_validate_and_round_trip(tmp_path):
    # ASCII punctuation is allowed; repr() in the writer keeps config.py valid.
    nasty = "a'b\"c\\d#e"
    values = _with(ASSET_KEY=nasty, SPOTIFY_CLIENT_SECRET=nasty)
    assert _validate_fields(values) is None
    path = str(tmp_path / "config.py")
    _write_config(
        values["CLIENT_ID"],
        values["ASSET_KEY"],
        values["SPOTIFY_CLIENT_ID"],
        values["SPOTIFY_CLIENT_SECRET"],
        values["SPOTIFY_REDIRECT_URI"],
        cfg_path=path,
    )
    back = read_config_values(path)
    assert back["ASSET_KEY"] == nasty
    assert back["SPOTIFY_CLIENT_SECRET"] == nasty


@pytest.mark.allow_side_effects("subprocess")
def test_module_imports_without_tkinter():
    code = "import sys; sys.modules['tkinter'] = None; import setup_gui"
    result = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr.decode()
