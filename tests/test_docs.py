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

import ast
import os
import re

from utils import _CONFIG_DEFAULTS

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(name):
    with open(os.path.join(_REPO, name), encoding="utf-8") as f:
        return f.read()


def _label_texts(node):
    """The text(s) a MenuItem's first argument can show: a string, an
    f"About {APP_NAME}", or each string a lambda can return."""
    from app_info import APP_NAME

    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(value.value)
            elif getattr(value.value, "id", None) == "APP_NAME":
                parts.append(APP_NAME)
            else:
                return []
        return ["".join(parts)]
    if isinstance(node, ast.Lambda):
        return [
            n.value
            for n in ast.walk(node.body)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        ]
    return []  # a status line computed at run time


def _tray_menu():
    """{"": top-level labels, "Settings": its labels, "Dev": its labels},
    read from the pystray.Menu(...) calls in main.py."""
    menus, submenu_of = {}, {}
    for node in ast.walk(ast.parse(_read("main.py"))):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
            continue
        if getattr(node.value.func, "attr", None) != "Menu":
            continue
        labels = []
        for item in node.value.args:
            if isinstance(item, ast.Call) and getattr(item.func, "attr", None) == "MenuItem":
                texts = _label_texts(item.args[0])
                labels += texts
                if len(item.args) > 1 and isinstance(item.args[1], ast.Name) and texts:
                    submenu_of[item.args[1].id] = texts[0]
        menus[node.targets[0].id] = labels
    tree = {submenu_of.get(var, ""): labels for var, labels in menus.items()}
    assert set(tree) == {"", "Settings", "Dev"}, tree.keys()
    return tree


def _ui_texts():
    """Every text= string in the setup window (its buttons and labels)."""
    texts = set()
    for node in ast.walk(ast.parse(_read("setup_gui.py"))):
        for kw in getattr(node, "keywords", []):
            if kw.arg == "text" and isinstance(kw.value, ast.Constant):
                texts.add(kw.value.value)
    return texts


# Bold text in the README that names something outside this app: Spotify's
# dashboard, Windows' SmartScreen and Discord's own settings.
_OTHER_APPS = {
    "Client ID",
    "Client Secret",
    "Create app",
    "Redirect URIs",
    "Web API",
    "More info",
    "Run anyway",
    "User Settings > Activity Privacy",
}


def _check_label(text, tree, ui, where):
    if " > " in text:
        parent, _, child = text.partition(" > ")
        assert parent in tree and child in tree[parent], f"{where}: no {parent} > {child}"
    else:
        assert text in tree[""] or text in ui, f"{where}: no item or button {text!r}"


def test_every_ui_label_in_the_readme_is_exact():
    tree, ui = _tray_menu(), _ui_texts()
    readme = _read("README.md")
    for text in re.findall(r"\*\*([^*]+)\*\*", readme):
        if text in _OTHER_APPS or text.endswith((".", "?", ".)")) or '"' in text:
            continue  # a paragraph heading, or another program's label
        _check_label(text, tree, ui, "README")
    changelog = _read("CHANGELOG.md")
    for path in re.findall(r"tray > ((?:Settings|Dev) > [A-Z][\w-]*(?: [A-Z][\w-]*)*)", changelog):
        _check_label(path, tree, ui, "CHANGELOG")


def test_the_tray_table_matches_the_menu():
    tree = _tray_menu()
    rows = re.findall(r"^\| ([^|]+?) \| ([^|]+?) \|$", _read("README.md"), re.M)
    rows = {item: what for item, what in rows if item not in ("Item", "---")}
    for item in rows:
        if item == "Status, now playing, source":
            continue  # computed status lines
        for label in item.split(" / "):
            assert label in tree[""], f"tray table: no top-level item {label!r}"
    for submenu in ("Settings", "Dev"):
        listed = rows[submenu].removesuffix(" and other support tools").split(", ")
        for label in listed:
            assert label in tree[submenu], f"tray table: no {submenu} > {label}"
    assert set(rows["Settings"].split(", ")) == set(tree["Settings"])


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
    assert "Save & Launch" in _ui_texts()


def test_the_log_claims_match_the_code():
    readme = _read("README.md")
    assert "usernames" not in readme and "names of people" not in _read("CHANGELOG.md")
    assert "never leaves your PC" not in readme


def test_help_says_what_headless_does_not_cover():
    import main

    usage = " ".join(main._USAGE.split())
    assert "ETERNALRP_HEADLESS=1" in usage and "Listen Along browser fallback" in usage
    assert "Spotify sign-in and the tray's Help item can still open a browser" in usage


def test_readme_log_retention_matches_the_logger():
    import logger

    size = re.search(r"^- Size: (.*)$", _read("README.md"), re.M)[1]
    mb = re.search(r"rotates at (\d+) MB", size)[1]
    assert int(mb) * 1024 * 1024 == logger._LOG_MAX_BYTES
    kept = re.findall(r"keeps (\d+) old cop", size) + re.findall(r"it keeps (\d+)\.$", size)
    assert [int(n) for n in kept] == [logger._LOG_BACKUPS, logger._FALLBACK_LOG_BACKUPS]
    # ...and those constants are what the handlers are built with.
    calls = [
        n
        for n in ast.walk(ast.parse(_read("logger.py")))
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "RotatingFileHandler"
    ]
    used = sorted(
        (kw.arg, kw.value.id)
        for call in calls
        for kw in call.keywords
        if kw.arg in ("maxBytes", "backupCount")
    )
    assert used == [
        ("backupCount", "_FALLBACK_LOG_BACKUPS"),
        ("backupCount", "_LOG_BACKUPS"),
        ("maxBytes", "_LOG_MAX_BYTES"),
        ("maxBytes", "_LOG_MAX_BYTES"),
    ]
