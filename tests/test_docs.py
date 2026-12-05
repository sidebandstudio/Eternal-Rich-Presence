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


def _check_path(path, tree, where):
    parent, _, child = path.partition(" > ")
    assert child in tree[parent], f"{where}: {parent} has no item {child!r}"


def test_menu_paths_name_real_items_under_their_parent():
    """Explicit menu paths: **Settings > X** or **Dev > X** in the README,
    "tray > Dev > X" in the changelog."""
    tree = _tray_menu()
    paths = re.findall(r"\*\*((?:Settings|Dev) > [^*]+)\*\*", _read("README.md"))
    assert len(paths) >= 5
    for path in paths:
        _check_path(path, tree, "README")
    item = r"[A-Z][\w-]*(?: [A-Z][\w-]*)*"
    for path in re.findall(rf"tray > ((?:Settings|Dev) > {item})", _read("CHANGELOG.md")):
        _check_path(path, tree, "CHANGELOG")


def _marked(readme, marker):
    """Bold labels the text explicitly calls a menu item or a button: "the
    **X** menu item", "**X** in the tray menu" (also "**X** or **Y** in the
    tray menu"), "the **X** button"."""
    bold = r"\*\*([^*]+)\*\*"
    if marker == "in the tray menu":
        runs = re.findall(rf"((?:{bold}(?:, | or | and ))*{bold}) in the tray menu", readme)
        return [label for run in runs for label in re.findall(bold, run[0])]
    return re.findall(rf"the {bold} {marker}", readme)


def test_labels_marked_as_menu_items_or_buttons_are_exact():
    tree, ui = _tray_menu(), _ui_texts()
    readme = _read("README.md")
    items = _marked(readme, "menu item") + _marked(readme, "in the tray menu")
    buttons = _marked(readme, "button")
    assert {"Pause", "Exit", "Reconnect to Discord", "Repair Listen Along"} <= set(items)
    assert "Save & Launch" in buttons
    for label in items:
        if " > " in label:
            _check_path(label, tree, "README")
        else:
            assert label in tree[""], f"README: no top-level tray item {label!r}"
    for label in buttons:
        assert label in ui, f"README: the setup window has no button {label!r}"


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


_COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


def _count(word):
    return int(word) if word.isdigit() else _COUNTS[word.lower()]


def _documented_retention():
    """{documented place: old copies kept} from the README's Size line, a
    place being a folder or file such as `%TEMP%\\eternalrp.log`, or "the
    exe" for the folder of the exe."""
    readme = _read("README.md")
    size = re.search(r"^- Size: (.*)$", readme, re.M)[1]
    kept = re.findall(r"(\w+) (?:in|as|next to) (`[^`]+`|the exe)", size)
    where = re.search(r"^- Where: (.*)$", readme, re.M)[1]
    for _, place in kept:  # every place it names is a documented destination
        assert place.strip("`") in where or place == "the exe", place
    return {place.strip("`"): _count(n) for n, place in kept}, size


def _logger_destinations(tmp_path, monkeypatch):
    """Run logger.py's real set-up for each way the log can be placed and
    return {(where the log file is): backupCount}, plus maxBytes."""
    import logging

    import logger

    local, exe, temp = tmp_path / "local", tmp_path / "exe", tmp_path / "temp"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(logger, "app_root", lambda: str(exe))
    monkeypatch.setattr(logger.tempfile, "gettempdir", lambda: str(temp))
    real_writable, real_handler = logger._is_writable_dir, logger.RotatingFileHandler
    results, sizes = {}, set()

    for writable, primary_fails in (
        ({local}, False),  # %LOCALAPPDATA% usable
        ({exe}, False),  # only the exe folder
        ({temp}, False),  # only the temp folder
        ({local}, True),  # chosen folder, but the log file can't be opened there
    ):
        monkeypatch.setattr(
            logger,
            "_is_writable_dir",
            lambda p, w=writable: any(p.startswith(str(d)) for d in w) and real_writable(p),
        )
        monkeypatch.setattr(logger, "LOG_PATH", os.path.join(logger._log_dir(), "eternalrp.log"))

        def handler(path, *args, _fail=primary_fails, _primary=logger.LOG_PATH, **kwargs):
            if _fail and path == _primary:
                raise OSError("can't open the log there")
            return real_handler(path, *args, **kwargs)

        monkeypatch.setattr(logger, "RotatingFileHandler", handler)
        loggers = {}
        monkeypatch.setattr(
            logger.logging,
            "getLogger",
            lambda name=None, made=loggers: made.setdefault(name, logging.Logger(name or "root")),
        )
        base = logger._configure_base_logger()
        for h in base.handlers:
            if isinstance(h, real_handler):
                results[h.baseFilename] = h.backupCount
                sizes.add(h.maxBytes)
                h.close()
    substitutions = {"%LOCALAPPDATA%": str(local), "%TEMP%": str(temp)}
    return results, sizes, substitutions, str(exe)


def test_readme_log_retention_matches_the_logger(tmp_path, monkeypatch):
    documented, size = _documented_retention()
    actual, sizes, subs, exe = _logger_destinations(tmp_path, monkeypatch)
    assert len(actual) == 4, actual  # four places, as documented
    resolved = {}
    for place, count in documented.items():
        if place == "the exe":
            path = exe
        else:
            path = place
            for var, value in subs.items():
                path = path.replace(var, value)
            path = path.replace("\\", os.sep)
        if not path.endswith(".log"):
            path = os.path.join(path, "eternalrp.log")
        resolved[os.path.normpath(path)] = count
    assert resolved == {os.path.normpath(p): n for p, n in actual.items()}
    mb = re.search(r"rotates at (\w+) MB", size)[1]
    assert sizes == {_count(mb) * 1024 * 1024}
