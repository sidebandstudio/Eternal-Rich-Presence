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
    """{"": top-level labels, <submenu label>: its labels, ...}, read from
    the pystray.Menu(...) calls in main.py: a submenu is named by the label
    of the MenuItem that opens it."""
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
    assert "" in tree and len(tree) == len(menus), tree.keys()  # one root, named submenus
    return tree


def _is_button(func) -> bool:
    """A call of the Button constructor: Button(...), tk.Button(...) or
    ttk.Button(...), and nothing else whose name merely ends in Button."""
    if isinstance(func, ast.Name):
        return func.id == "Button"
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "Button"
        and isinstance(func.value, ast.Name)
        and func.value.id in ("tk", "ttk")
    )


def _ui_buttons():
    """The text of every button in the setup window: text= of a Button
    constructor call, not of labels or other widgets."""
    texts = set()
    for node in ast.walk(ast.parse(_read("setup_gui.py"))):
        if not (isinstance(node, ast.Call) and _is_button(node.func)):
            continue
        for kw in node.keywords:
            if kw.arg == "text" and isinstance(kw.value, ast.Constant):
                texts.add(kw.value.value)
    return texts


def _check_path(path, tree, where):
    """Both labels of "X > Y" exactly as main.py has them (case included)."""
    parent, _, child = (part.strip() for part in path.partition(" > "))
    assert parent in tree and parent, f"{where}: no tray submenu {parent!r} ({path})"
    assert child in tree[parent], f"{where}: {parent} has no item {child!r}"


# Paths in other programs' settings the README points to (Discord's).
_OTHER_PROGRAM_PATHS = {"User Settings > Activity Privacy"}


def test_menu_paths_name_real_items_under_their_parent():
    """Every "X > Y" menu path: bold in the README, "tray > X > Y" in the
    changelog, whatever X is. X must be one of the tray's submenus and Y
    an item in it, both as main.py builds them; no particular path has to
    be mentioned."""
    tree = _tray_menu()
    for path in re.findall(r"\*\*([^*>]+ > [^*]+)\*\*", _read("README.md")):
        if path not in _OTHER_PROGRAM_PATHS:
            _check_path(path, tree, "README")
    # Any "tray > X > Y", whatever the case of its words; Y runs to the
    # closing bracket or punctuation, and line wraps are joined first.
    changelog = " ".join(_read("CHANGELOG.md").split())
    for path in re.findall(r"(?i:\btray) > ([^>()]+? > [^)>.,;:]+)", changelog):
        _check_path(path, tree, "CHANGELOG")


_BOLD = r"\*\*([^*]+)\*\*"


def _menu_item_references(readme):
    """Bold labels the text calls a tray menu item: "the **X** menu item",
    or "**X** in the tray menu" (also "**X** or **Y** in the tray menu")."""
    runs = re.findall(rf"((?:{_BOLD}(?:, | or | and ))*{_BOLD}) in the tray menu", readme)
    labels = [label for run in runs for label in re.findall(_BOLD, run[0])]
    return labels + re.findall(rf"the {_BOLD} menu item", readme)


# Buttons of other programs the README tells you to click: Spotify's
# developer dashboard and Windows SmartScreen.
_OTHER_PROGRAMS = {"Create app", "More info", "Run anyway"}


def _button_references(readme):
    """Bold labels the text calls a button of this app: "the **X** button",
    or "click **X**" unless X is another program's button."""
    clicked = re.findall(rf"(?i)\bclick (?:the )?{_BOLD}", readme)
    named = re.findall(rf"the {_BOLD} button", readme)
    return named + [label for label in clicked if label not in _OTHER_PROGRAMS]


def test_ui_references_name_controls_that_exist():
    tree, buttons = _tray_menu(), _ui_buttons()
    readme = _read("README.md")
    for label in _menu_item_references(readme):
        if " > " in label:
            _check_path(label, tree, "README")
        else:
            assert label in tree[""], f"README: no top-level tray item {label!r}"
    for label in _button_references(readme):
        assert label in buttons, f"README: the setup window has no button {label!r}"


def test_the_tray_table_names_real_items():
    """Each row of the tray table names a top-level item (or two, "A / B");
    a submenu's row lists items under it. Read-only status rows aside."""
    tree = _tray_menu()
    rows = re.findall(r"^\| ([^|]+?) \| ([^|]+?) \|$", _read("README.md"), re.M)
    for item, what in rows:
        if item in ("Item", "---") or what.startswith("Read-only"):
            continue
        for label in item.split(" / "):
            assert label in tree[""], f"tray table: no top-level item {label!r}"
        if item in tree:  # a submenu: its row lists items under it
            listed = re.sub(r" and other [\w ]+$", "", what).split(", ")
            for label in listed:
                assert label in tree[item], f"tray table: no {item} > {label}"


def test_documented_options_and_settings_exist():
    import main

    readme = _read("README.md")
    block = re.search(r"```text\n(.*?)```", readme, re.S)[1]
    flags = set(re.findall(r"^(--[a-z-]+)", block, re.M))
    assert flags and flags <= main._KNOWN_FLAGS
    names = re.findall(r"`([A-Z][A-Z_]{3,})`", readme + _read("CHANGELOG.md"))
    settings = [n for n in names if not n.startswith("HKEY_")]  # registry hives
    for key in settings:
        assert key in _CONFIG_DEFAULTS, key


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


_EXE = "<exe folder>"


def _documented_places():
    r"""[(complete path, old copies kept)] in the order the README's Where
    line gives them, paths spelled as documented (``%LOCALAPPDATA%\...``,
    ``%TEMP%\...``; "next to the exe" becomes ``<exe folder>\<file>``,
    the file named as in the first documented path)."""
    readme = _read("README.md")
    where = re.search(r"^- Where: (.*)$", readme, re.M)[1]
    size = re.search(r"^- Size: (.*)$", readme, re.M)[1]
    places = re.findall(r"`([^`]+)`|(next to the exe)", where)
    paths = [path for path, _ in places if path] or [""]
    log_file = paths[0].rsplit("\\", 1)[-1]
    documented = [path or f"{_EXE}\\{log_file}" for path, _ in places]
    kept = {}
    for n, place in re.findall(r"(\w+) (?:in|as|next to) (`[^`]+`|the exe)", size):
        place = _EXE if place == "the exe" else place.strip("`")
        kept[place] = _count(n)
    result = []
    for path in documented:
        # The Size line names a folder, or for the last resort the file.
        folder = path.rsplit("\\", 1)[0]
        assert (path in kept) != (folder in kept), f"Size line: no count for {path}"
        result.append((path, kept.get(path, kept.get(folder))))
    mb = re.search(r"rotates at (\w+) MB", size)[1]
    return result, _count(mb) * 1024 * 1024


def _fresh_logger():
    """A new copy of logger.py, executed now: its own LOG_DIR / LOG_PATH
    are computed from the environment at this moment."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "logger_under_test", os.path.join(_REPO, "logger.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _logger_places(tmp_path, monkeypatch):
    """Run logger.py's own initialisation for each way the log can be
    placed, with %LOCALAPPDATA%, the exe folder and %TEMP% pointed at
    temporary folders, and return [(path spelled as documented,
    backupCount)] in preference order, plus the rotation sizes seen."""
    import logging
    import tempfile

    import app_info

    temp = tmp_path / "temp"
    temp.mkdir()  # the last-resort case writes straight into it
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")  # a folder can't be made under a file
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp))
    scenarios = [
        # (LOCALAPPDATA, exe folder, make the log file unopenable there)
        (tmp_path / "local1", tmp_path / "exe1", False),
        (None, tmp_path / "exe2", False),
        (None, blocker / "exe3", False),
        (tmp_path / "local4", tmp_path / "exe4", True),
    ]
    places, sizes = [], set()
    for local, exe, unopenable in scenarios:
        if local is None:
            monkeypatch.delenv("LOCALAPPDATA", raising=False)
        else:
            monkeypatch.setenv("LOCALAPPDATA", str(local))
            if unopenable:  # the chosen file is a folder: opening it fails
                os.makedirs(os.path.join(local, app_info.APP_NAME, "eternalrp.log"))
        monkeypatch.setattr(app_info, "app_root", lambda e=exe: str(e))
        module = _fresh_logger()
        loggers = {}
        monkeypatch.setattr(
            logging,
            "getLogger",
            lambda name=None, made=loggers: made.setdefault(name, logging.Logger(name or "root")),
        )
        files = [
            h
            for h in module._configure_base_logger().handlers
            if isinstance(h, logging.FileHandler)
        ]
        assert len(files) == 1, files
        handler = files[0]
        path = handler.baseFilename
        for real, spelled in ((local, "%LOCALAPPDATA%"), (exe, _EXE), (temp, "%TEMP%")):
            if real is not None and path.startswith(str(real) + os.sep):
                path = spelled + path[len(str(real)) :]
                break
        places.append((path.replace(os.sep, "\\"), handler.backupCount))
        sizes.add(handler.maxBytes)
        handler.close()
    return places, sizes


def test_readme_log_retention_matches_the_logger(tmp_path, monkeypatch):
    documented, size = _documented_places()
    actual, sizes = _logger_places(tmp_path, monkeypatch)
    assert documented == actual
    assert sizes == {size}
