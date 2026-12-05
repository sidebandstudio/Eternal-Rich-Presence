# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""The shell reads config.py only through the core reader (utils, which
parses and never executes it) and writes it only through the core writer
(which keeps one *.bak copy of a damaged file). Setup shows what the reader
recovered, names what it couldn't read, and refuses to save over a file that
changed while it was open. Pure logic, no Tk; config files live in tmp dirs."""

import fnmatch
import logging
import os
import re
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import main  # noqa: E402
import setup_gui  # noqa: E402
import utils  # noqa: E402
from app_info import DEFAULT_ASSET_KEY, EMBEDDED_CLIENT_ID  # noqa: E402

SECRET = "sk_live_4f9a8b7c6d5e"
SPOTIFY_ID = "0123456789abcdef0123456789abcdef"
# The quotes were removed from the secret by hand: a syntax error on that line
# only. The core reader recovers the other lines.
DAMAGED = (
    'CLIENT_ID = "1475237860218241064"\n'
    f'SPOTIFY_CLIENT_ID = "{SPOTIFY_ID}"\n'
    f"SPOTIFY_CLIENT_SECRET = {SECRET} oops\n"
    "AUTO_ACCEPT_JOIN_REQUESTS = maybe()\n"
    "COVER_ART_UPLOAD = False\n"
)
SHELL_FILES = ["main.py", "setup_gui.py", "app_info.py", "logger.py"]


@pytest.fixture
def log_text():
    lines = []

    class _Collect(logging.Handler):
        def emit(self, record):
            lines.append(self.format(record))

    handler = _Collect(level=logging.DEBUG)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logging.getLogger("erp").addHandler(handler)
    yield lambda: "\n".join(lines)
    logging.getLogger("erp").removeHandler(handler)


@pytest.fixture
def damaged(tmp_path, monkeypatch):
    cfg = tmp_path / "config.py"
    cfg.write_text(DAMAGED, encoding="utf-8")
    monkeypatch.setattr(main, "_config_path", lambda: str(cfg))
    return cfg


def _form(fields):
    return {k: fields[k] for k in setup_gui._FORM_KEYS}


def test_shell_files_never_import_or_execute_config():
    for name in SHELL_FILES:
        with open(os.path.join(REPO, name), encoding="utf-8") as f:
            source = f.read()
        assert not re.search(r"^\s*(import config|from config import)", source, re.M), name
        assert "importlib" not in source, name
        assert not re.search(r"\bexec\(", source), name


def test_client_id_comes_from_the_core_reader(damaged, log_text):
    assert main._configured_client_id() == "1475237860218241064"
    snapshot = utils.read_config_values(str(damaged))
    assert main._configured_client_id(snapshot) == "1475237860218241064"
    assert SECRET not in log_text()


def test_listener_provider_built_from_recovered_values(damaged, monkeypatch):
    built = []

    class FakeSpotify:
        def __init__(self, client_id, secret, redirect, interactive=True):
            built.append((client_id, secret, interactive))

    import providers.spotify

    monkeypatch.setattr(providers.spotify, "SpotifyProvider", FakeSpotify)
    # The secret is unreadable (reads as ""), so Spotify stays off.
    assert main._build_spotify_provider() is None
    damaged.write_text(
        utils.render_config(client_id="1", spotify_client_id="a", spotify_client_secret="b"),
        encoding="utf-8",
    )
    assert main._build_spotify_provider() is not None
    assert built == [("a", "b", True)]


def test_setup_shows_recovered_values_and_names_unreadable(damaged, log_text):
    fields, auto_accept, cover_upload, notice, identity = setup_gui._initial_state(str(damaged))
    assert fields["SPOTIFY_CLIENT_ID"] == SPOTIFY_ID  # recovered, so never blanked
    assert fields["CLIENT_ID"] == "1475237860218241064"
    assert fields["SPOTIFY_CLIENT_SECRET"] == ""  # unreadable
    assert auto_accept is False  # unreadable privacy setting reads as off
    assert cover_upload is False  # recovered as a real False
    assert "SPOTIFY_CLIENT_SECRET" in notice and "AUTO_ACCEPT_JOIN_REQUESTS" in notice
    assert SECRET not in notice and SECRET not in log_text()
    assert identity is not None


def test_setup_state_for_clean_and_missing_config(tmp_path):
    cfg = tmp_path / "config.py"
    fields, auto_accept, cover_upload, notice, identity = setup_gui._initial_state(str(cfg))
    assert notice is None and identity is None
    assert fields["CLIENT_ID"] == EMBEDDED_CLIENT_ID and fields["ASSET_KEY"] == DEFAULT_ASSET_KEY
    cfg.write_text(utils.render_config(client_id="1", cover_art_upload=False), encoding="utf-8")
    fields, auto_accept, cover_upload, notice, identity = setup_gui._initial_state(str(cfg))
    assert notice is None and cover_upload is False and auto_accept is True


def test_setup_save_over_damaged_file_makes_exactly_one_core_backup(damaged, log_text):
    fields, auto_accept, cover_upload, _notice, identity = setup_gui._initial_state(str(damaged))
    setup_gui._save_config(_form(fields), auto_accept, cover_upload, str(damaged), identity)
    backups = sorted(p for p in os.listdir(damaged.parent) if p != "config.py")
    assert backups == ["config.py.bak"]
    assert all(fnmatch.fnmatch(b, "*.bak") for b in backups)  # gitignored
    assert (damaged.parent / "config.py.bak").read_text(encoding="utf-8") == DAMAGED
    saved = utils.read_config_values(str(damaged))
    assert not saved.recovered
    assert saved["SPOTIFY_CLIENT_ID"] == SPOTIFY_ID
    assert saved["AUTO_ACCEPT_JOIN_REQUESTS"] is False
    assert SECRET not in log_text()


def test_setup_refuses_to_save_over_an_external_repair(damaged):
    fields, auto_accept, cover_upload, _notice, identity = setup_gui._initial_state(str(damaged))
    repaired = DAMAGED.replace(f"{SECRET} oops", f'"{SECRET}"').replace("maybe()", "True")
    damaged.write_text(repaired, encoding="utf-8")  # fixed in Notepad meanwhile
    with pytest.raises(setup_gui.ConfigChangedError):
        setup_gui._save_config(_form(fields), auto_accept, cover_upload, str(damaged), identity)
    assert damaged.read_text(encoding="utf-8") == repaired
    assert sorted(os.listdir(damaged.parent)) == ["config.py"]


def test_setup_refuses_when_config_appeared_or_vanished(tmp_path):
    cfg = tmp_path / "config.py"
    fields, auto_accept, cover_upload, _notice, identity = setup_gui._initial_state(str(cfg))
    cfg.write_text(utils.render_config(client_id="1"), encoding="utf-8")
    with pytest.raises(setup_gui.ConfigChangedError):
        setup_gui._save_config(_form(fields), auto_accept, cover_upload, str(cfg), identity)


def test_same_size_same_mtime_edit_is_still_detected(damaged):
    _f, _a, _c, _n, identity = setup_gui._initial_state(str(damaged))
    stat = os.stat(damaged)
    damaged.write_text(DAMAGED.replace("False", "Fals_"), encoding="utf-8")
    os.utime(damaged, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # same size and mtime
    assert setup_gui._file_identity(str(damaged)) != identity


def test_setup_writer_reads_only_through_the_core_reader(damaged, log_text):
    setup_gui._write_config("1", "k", "", "", "", cfg_path=str(damaged))
    vals = utils.read_config_values(str(damaged))
    assert vals["COVER_ART_UPLOAD"] is False and vals["AUTO_ACCEPT_JOIN_REQUESTS"] is False
    assert sorted(os.listdir(damaged.parent)) == ["config.py", "config.py.bak"]
    assert SECRET not in log_text()


def test_link_launch_builds_spotify_without_a_browser_sign_in(tmp_path, monkeypatch):
    cfg = tmp_path / "config.py"
    cfg.write_text(
        utils.render_config(client_id="1", spotify_client_id="a", spotify_client_secret="b"),
        encoding="utf-8",
    )
    monkeypatch.setattr(main, "_config_path", lambda: str(cfg))
    built = []

    class FakeSpotify:
        last_error = None

        def __init__(self, client_id, secret, redirect, interactive=True):
            built.append(interactive)

        def search_and_play(self, track, artist, position_ms=0):
            return True

    import providers.spotify

    monkeypatch.setattr(providers.spotify, "SpotifyProvider", FakeSpotify)
    assert main.run_listener_mode("eternalrp://sync?track=Song&artist=A&pos=1") == 0
    assert built == [False]


_WRITE_CALLS = {"write_text", "write_bytes"}  # shutil's copies: shutil is banned outright
_TEMP_CALLS = {"mkstemp", "mkdtemp", "NamedTemporaryFile", "TemporaryFile", "SpooledTemporaryFile"}
# The only files the shell itself opens for writing: os.devnull for a
# windowed exe's missing stdout/stderr, and the logger's probe of its folder.
_ALLOWED_OPEN_FOR_WRITE = {
    ("main.py", "<module>"),
    ("logger.py", "_configure_base_logger"),
    ("logger.py", "_is_writable_dir"),
}


def test_shell_writes_no_config_backup_or_temp_file():
    import ast

    for name in SHELL_FILES:
        with open(os.path.join(REPO, name), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        scopes = {}
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef):
                for node in ast.walk(fn):
                    scopes.setdefault(id(node), fn.name)
        for node in ast.walk(tree):
            where = f"{name}:{getattr(node, 'lineno', '?')}"
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                modules = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                assert "shutil" not in modules, where
                if name != "logger.py":  # logger uses it only to find a log folder
                    assert "tempfile" not in modules, where
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            attr = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            assert attr not in _WRITE_CALLS | _TEMP_CALLS, where
            if attr in ("replace", "rename") and getattr(func.value, "id", "") == "os":
                pytest.fail(f"{where}: os.{attr}")
            if attr == "open" and isinstance(func, ast.Name):
                mode = node.args[1] if len(node.args) > 1 else None
                mode = next((k.value for k in node.keywords if k.arg == "mode"), mode)
                text = mode.value if isinstance(mode, ast.Constant) else "r"
                if any(c in text for c in "wax+"):
                    assert (name, scopes.get(id(node), "<module>")) in _ALLOWED_OPEN_FOR_WRITE, (
                        where
                    )


def _non_boolean_snapshot(path=None):
    """What a reader handing back raw values would return: privacy settings
    that are truthy but not booleans, from a damaged file."""
    values = utils.ConfigValues(utils._CONFIG_DEFAULTS)
    values.update(CLIENT_ID=EMBEDDED_CLIENT_ID, COVER_ART_UPLOAD="yes", AUTO_ACCEPT_JOIN_REQUESTS=1)
    values.recovered, values.unreadable, values.error = True, ("ASSET_KEY",), "SyntaxError"
    return values


def test_privacy_settings_are_off_unless_read_as_real_booleans(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_gui, "read_config_values", _non_boolean_snapshot)
    _fields, auto_accept, cover_upload, notice, _identity = setup_gui._initial_state(
        str(tmp_path / "config.py")
    )
    assert auto_accept is False and cover_upload is False
    assert "(SyntaxError)" in notice and "ASSET_KEY" in notice


def test_damaged_config_warning_names_the_reader_error():
    text = main._damaged_config_message(_non_boolean_snapshot())
    assert "(SyntaxError)" in text and "ASSET_KEY" in text
