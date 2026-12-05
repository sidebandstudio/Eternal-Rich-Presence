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

import pytest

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
    # Absent from a damaged file: off as well, not the permissive default.
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is False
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


# --- review finding G ---------------------------------------------------------


def test_assignment_inside_an_unterminated_string_is_not_recovered(tmp_path):
    path = write(
        tmp_path,
        'CLIENT_ID = "1"\n'
        "COVER_ART_UPLOAD = False\n"
        'NOTES = """started a note and never closed it\n'
        "COVER_ART_UPLOAD = True\n"
        'SPOTIFY_CLIENT_ID = "inside-the-string"\n',
    )
    vals = read_config_values(path)
    assert vals["COVER_ART_UPLOAD"] is False
    assert vals["SPOTIFY_CLIENT_ID"] == ""  # never taken from inside the string
    assert vals["CLIENT_ID"] == "1"
    assert vals.recovered is True
    assert set(vals.unreadable) == {"COVER_ART_UPLOAD", "SPOTIFY_CLIENT_ID"}


def test_assignment_inside_an_unclosed_bracket_is_in_doubt(tmp_path):
    path = write(
        tmp_path,
        "AUTO_ACCEPT_JOIN_REQUESTS = True\n"
        "COVER_ART_UPLOAD = True\n"
        "EXTRA = dict(\n"
        "AUTO_ACCEPT_JOIN_REQUESTS = True,\n"
        'CLIENT_ID = "9",\n',
    )
    vals = read_config_values(path)
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is False  # in doubt: off
    assert vals["COVER_ART_UPLOAD"] is True  # read cleanly before the damage
    assert vals["CLIENT_ID"] == ""
    assert set(vals.unreadable) == {"AUTO_ACCEPT_JOIN_REQUESTS", "CLIENT_ID"}


def test_lines_after_a_broken_line_are_still_recovered(tmp_path):
    path = write(
        tmp_path,
        "AUTO_ACCEPT_JOIN_REQUESTS = (\n"
        "    True\n"
        ")\n"
        'ASSET_KEY = "broken\n'
        "SPOTIFY_CLIENT_SECRET = 'has \"\"\" inside'  # a comment with ' and (\n"
        "COVER_ART_UPLOAD = True\n",
    )
    vals = read_config_values(path)
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is True  # multi-line, complete
    assert vals["SPOTIFY_CLIENT_SECRET"] == 'has """ inside'
    assert vals["COVER_ART_UPLOAD"] is True
    assert vals.unreadable == ("ASSET_KEY",)


def test_damaged_file_without_the_toggles_turns_them_off(tmp_path):
    path = write(tmp_path, 'CLIENT_ID = "1"\nSPOTIFY_CLIENT_ID = (\n')
    vals = read_config_values(path)
    assert vals.recovered is True
    assert vals["CLIENT_ID"] == "1"
    assert vals["COVER_ART_UPLOAD"] is False
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is False


def test_privacy_toggles_must_be_real_bools(tmp_path):
    text = render_config(client_id="1")
    text = text.replace("AUTO_ACCEPT_JOIN_REQUESTS = True", "AUTO_ACCEPT_JOIN_REQUESTS = None")
    text = text.replace("COVER_ART_UPLOAD = True", 'COVER_ART_UPLOAD = "False"')
    vals = read_config_values(write(tmp_path, text))
    assert vals["COVER_ART_UPLOAD"] is False
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is False
    assert vals.recovered is True
    assert vals.unreadable == ("AUTO_ACCEPT_JOIN_REQUESTS", "COVER_ART_UPLOAD")
    assert vals.error == "invalid value"
    assert vals["CLIENT_ID"] == "1"


def test_rendered_config_reads_back_identically(tmp_path):
    settings = {
        "CLIENT_ID": "1475237860218241064",
        "ASSET_KEY": "ic\"on'\\",
        "SPOTIFY_CLIENT_ID": '"""id',
        "SPOTIFY_CLIENT_SECRET": "sec\nret'''\\",
        "SPOTIFY_REDIRECT_URI": "http://127.0.0.1:8888/callback?a=(b",
        "AUTO_ACCEPT_JOIN_REQUESTS": False,
        "COVER_ART_UPLOAD": True,
    }
    path = write(tmp_path, render_config(*settings.values()))
    vals = read_config_values(path)
    assert vals.recovered is False and vals.unreadable == ()
    assert dict(vals) == settings


def test_backups_have_no_slot_limit_and_are_never_overwritten(tmp_path):
    path = write(tmp_path, DAMAGED)
    names = ["config.py.bak"] + [f"config.py.{n}.bak" for n in range(1, 100)]
    for name in names:
        (tmp_path / name).write_text(f"older backup {name}", encoding="utf-8")
    update_config_values(path, COVER_ART_UPLOAD=False)
    for name in names:
        assert (tmp_path / name).read_text(encoding="utf-8") == f"older backup {name}"
    assert (tmp_path / "config.py.100.bak").read_text(encoding="utf-8") == DAMAGED


# --- final review, item 1: valid opt-outs in other assignment forms ------------


def test_annotated_and_chained_opt_outs_are_honoured(tmp_path):
    path = write(
        tmp_path,
        'CLIENT_ID: str = "1"\n'
        "COVER_ART_UPLOAD: bool = False\n"
        "AUTO_ACCEPT_JOIN_REQUESTS = True\n"
        "AUTO_ACCEPT_JOIN_REQUESTS = SOMETHING_ELSE = False\n",
    )
    vals = read_config_values(path)
    assert vals["COVER_ART_UPLOAD"] is False
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is False
    assert vals["CLIENT_ID"] == "1"
    assert vals.recovered is False and vals.unreadable == ()


def test_chained_assignment_sets_every_named_setting(tmp_path):
    path = write(tmp_path, "COVER_ART_UPLOAD = AUTO_ACCEPT_JOIN_REQUESTS = False\n")
    vals = read_config_values(path)
    assert vals["COVER_ART_UPLOAD"] is False
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is False
    assert vals.recovered is False


@pytest.mark.parametrize(
    "statement",
    [
        "COVER_ART_UPLOAD += 1",
        "COVER_ART_UPLOAD, X = True, 1",
        "[COVER_ART_UPLOAD] = [True]",
        "COVER_ART_UPLOAD = bool(1)",
        "if True:\n    COVER_ART_UPLOAD = True",
        "for COVER_ART_UPLOAD in (True,):\n    pass",
        "with open(__file__) as COVER_ART_UPLOAD:\n    pass",
        "import COVER_ART_UPLOAD",
        "X = (COVER_ART_UPLOAD := True)",
        "del COVER_ART_UPLOAD",
        "COVER_ART_UPLOAD = X.y = True",
    ],
)
def test_assignments_the_reader_does_not_understand_turn_privacy_off(tmp_path, statement):
    path = write(
        tmp_path, f"COVER_ART_UPLOAD = True\n{statement}\nAUTO_ACCEPT_JOIN_REQUESTS = True\n"
    )
    vals = read_config_values(path)
    assert vals["COVER_ART_UPLOAD"] is False
    assert vals.recovered is True
    assert vals.unreadable == ("COVER_ART_UPLOAD",)
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is True  # read cleanly, file parsed


def test_unsupported_assignment_to_a_string_setting_is_reported(tmp_path):
    path = write(tmp_path, 'CLIENT_ID = "1"\nCLIENT_ID += "2"\n')
    vals = read_config_values(path)
    assert vals.recovered is True and vals.unreadable == ("CLIENT_ID",)
    assert vals.error == "unsupported assignment"


def test_semicolon_line_in_damaged_text_is_not_missed(tmp_path):
    path = write(
        tmp_path,
        "COVER_ART_UPLOAD = True\n"
        "X = 1 +; COVER_ART_UPLOAD = False\n"
        "AUTO_ACCEPT_JOIN_REQUESTS = True\n",
    )
    vals = read_config_values(path)
    assert vals["COVER_ART_UPLOAD"] is False
    assert vals.unreadable == ("COVER_ART_UPLOAD",)
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is True


def test_last_understood_assignment_on_a_semicolon_line_wins(tmp_path):
    path = write(
        tmp_path,
        'CLIENT_ID = "1\nCOVER_ART_UPLOAD = True; COVER_ART_UPLOAD = False\n'
        "AUTO_ACCEPT_JOIN_REQUESTS = False; AUTO_ACCEPT_JOIN_REQUESTS = True\n",
    )
    vals = read_config_values(path)
    assert vals.recovered is True  # damaged (unterminated string)
    assert vals["COVER_ART_UPLOAD"] is False
    assert vals["AUTO_ACCEPT_JOIN_REQUESTS"] is True
