# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""The README and changelog name only menu items, buttons, settings and
options that exist: the privacy instructions once pointed at an "Upload
Album Art" item the tray menu doesn't have."""

import os
import re

from utils import _CONFIG_DEFAULTS

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(name):
    with open(os.path.join(_REPO, name), encoding="utf-8") as f:
        return f.read()


def _menu_labels():
    return set(re.findall(r'MenuItem\(\s*"([^"]+)"', _read("main.py")))


def test_every_tray_menu_path_in_the_docs_exists():
    labels = _menu_labels() | {"Settings", "Dev"}
    for doc in ("README.md", "CHANGELOG.md"):
        text = _read(doc)
        paths = re.findall(r"\*\*((?:Settings|Dev) > [^*]+)\*\*", text)
        paths += re.findall(r"tray > ((?:Settings|Dev) > [A-Z][\w-]*(?: [A-Z][\w-]*)*)", text)
        for path in paths:
            for part in path.split(" > "):
                assert part in labels, f"{doc}: {path!r} ({part!r} is not a menu item)"


def test_the_tray_table_lists_real_items():
    row = re.search(r"^\| Settings \| (.*) \|$", _read("README.md"), re.M)[1]
    for item in row.split(", "):
        assert item in _menu_labels(), item
    for label in ("Show Album Art", "Auto-Accept Join Requests", "Start with Windows"):
        assert label in row


def test_no_stale_album_art_label():
    for doc in ("README.md", "CHANGELOG.md"):
        assert "Upload Album Art" not in _read(doc), doc


def test_documented_options_and_settings_exist():
    import main

    readme = _read("README.md")
    block = re.search(r"```text\n(.*?)```", readme, re.S)[1]
    flags = set(re.findall(r"^(--[a-z-]+)", block, re.M))
    assert flags and flags <= main._KNOWN_FLAGS
    names = re.findall(r"`([A-Z][A-Z_]{3,})`", readme + _read("CHANGELOG.md"))
    settings = [n for n in names if not n.startswith("HKEY_")]  # registry hives
    assert "COVER_ART_UPLOAD" in settings
    for key in settings:
        assert key in _CONFIG_DEFAULTS, key
    assert "Save & Launch" in _read("setup_gui.py")


def test_the_log_claims_match_the_code():
    readme = _read("README.md")
    assert "usernames" not in readme and "names of people" not in _read("CHANGELOG.md")
    assert "never leaves your PC" not in readme


def test_help_says_what_headless_does_not_cover():
    import main

    usage = " ".join(main._USAGE.split())
    assert "ETERNALRP_HEADLESS=1" in usage and "Listen Along browser fallback" in usage
    assert "Spotify sign-in and the tray's Help item can still open a browser" in usage
