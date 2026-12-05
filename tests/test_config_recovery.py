# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Tests for reading a hand-damaged config.py: secrets stay out of the log,
every well-formed setting is recovered without executing the file, and a
rewrite keeps a backup and the recovered values instead of defaults."""

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import (  # noqa: E402
    _CONFIG_DEFAULTS,
    read_config_values,
    render_config,
    update_config_values,
    write_config_file,
)

SECRET = "abc123TopSecretValue"

# The user removed the quotes around the Spotify secret: importing this
# raises NameError naming the secret.
DAMAGED = (
    'CLIENT_ID = "1475237860218241064"\n'
    'ASSET_KEY = "my_icon"\n'
    'SPOTIFY_CLIENT_ID = "spotify-id"\n'
    f"SPOTIFY_CLIENT_SECRET = {SECRET}\n"
    'SPOTIFY_REDIRECT_URI = "http://127.0.0.1:9999/callback"\n'
    "AUTO_ACCEPT_JOIN_REQUESTS = False\n"
    "COVER_ART_UPLOAD = False\n"
)


def write(tmp_path, text):
    path = str(tmp_path / "config.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def logged(caplog):
    return " ".join(r.getMessage() for r in caplog.records)


def test_unquoted_secret_is_not_logged_and_other_settings_survive(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    path = write(tmp_path, DAMAGED)
    vals = read_config_values(path)
    assert SECRET not in logged(caplog)
    assert vals["CLIENT_ID"] == "1475237860218241064"
    assert vals["ASSET_KEY"] == "my_icon"
    assert vals["SPOTIFY_CLIENT_ID"] == "spotify-id"
    assert vals["SPOTIFY_REDIRECT_URI"] == "http://127.0.0.1:9999/callback"
    # The privacy choices are kept, not reset to the permissive defaults.
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is False
    assert vals["COVER_ART_UPLOAD"] is False
    assert vals.recovered is True
    assert vals.unreadable == ("SPOTIFY_CLIENT_SECRET",)


def test_tray_toggle_on_damaged_config_backs_up_and_keeps_settings(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    path = write(tmp_path, DAMAGED)
    update_config_values(path, AUTO_ACCEPT_JOIN_REQUESTS=True)
    backup = path + ".bak"
    with open(backup, encoding="utf-8") as f:
        assert f.read() == DAMAGED  # original kept verbatim
    vals = read_config_values(path)
    assert vals.recovered is False
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is True  # the change
    assert vals["SPOTIFY_CLIENT_ID"] == "spotify-id"  # carried across
    assert vals["COVER_ART_UPLOAD"] is False  # carried across
    assert vals["CLIENT_ID"] == "1475237860218241064"
    assert SECRET not in logged(caplog)


def test_gui_style_rewrite_of_damaged_config_also_backs_up(tmp_path):
    path = write(tmp_path, DAMAGED)
    write_config_file(render_config(client_id="1"), path)
    assert os.path.isfile(path + ".bak")


def test_existing_backups_are_not_overwritten(tmp_path):
    path = write(tmp_path, DAMAGED)
    with open(path + ".bak", "w", encoding="utf-8") as f:
        f.write("an earlier backup")
    update_config_values(path, COVER_ART_UPLOAD=False)
    with open(path + ".bak", encoding="utf-8") as f:
        assert f.read() == "an earlier backup"
    with open(str(tmp_path / "config.py.1.bak"), encoding="utf-8") as f:
        assert f.read() == DAMAGED


def test_clean_config_rewrite_makes_no_backup(tmp_path):
    path = write(tmp_path, render_config(client_id="1", cover_art_upload=False))
    update_config_values(path, AUTO_ACCEPT_JOIN_REQUESTS=False)
    assert sorted(os.listdir(str(tmp_path))) == ["config.py"]
    vals = read_config_values(path)
    assert vals.recovered is False and vals.unreadable == ()


def test_syntax_error_recovers_the_parsable_lines(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    path = write(
        tmp_path,
        'CLIENT_ID = "42"\n'
        f'SPOTIFY_CLIENT_SECRET = "{SECRET}\n'  # unterminated
        "COVER_ART_UPLOAD = False\n",
    )
    vals = read_config_values(path)
    assert vals["CLIENT_ID"] == "42"
    assert vals["COVER_ART_UPLOAD"] is False
    assert vals.unreadable == ("SPOTIFY_CLIENT_SECRET",)
    assert SECRET not in logged(caplog)


def test_unreadable_privacy_toggle_falls_back_to_off(tmp_path):
    path = write(tmp_path, 'CLIENT_ID = "1"\nCOVER_ART_UPLOAD = Flase\n')
    vals = read_config_values(path)
    assert vals["COVER_ART_UPLOAD"] is False
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is True  # absent, not damaged
    assert vals.unreadable == ("COVER_ART_UPLOAD",)


def test_config_is_never_executed(tmp_path):
    marker = tmp_path / "ran"
    path = write(tmp_path, f'open({str(marker)!r}, "w").close()\nCLIENT_ID = "7"\n')
    vals = read_config_values(path)
    assert not marker.exists()
    assert vals["CLIENT_ID"] == "7"


def test_undecodable_file_counts_as_unreadable(tmp_path):
    path = str(tmp_path / "config.py")
    with open(path, "wb") as f:
        f.write(b"\xff\xfe\x00garbage")
    vals = read_config_values(path)
    assert vals.recovered is True
    assert set(vals.unreadable) == set(_CONFIG_DEFAULTS)
    assert vals["COVER_ART_UPLOAD"] is False and vals["AUTO_ACCEPT_JOIN_REQUESTS"] is False
