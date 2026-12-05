# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Tests for the app shell (main.py): icon loading, launch-argument routing,
tray text fitting and the self-restart environment. Pure logic only; nothing
here needs Windows, a display, Discord or Spotify."""

import ast
import logging
import os
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402


def test_tray_icon_falls_back_when_missing(tmp_path):
    pytest.importorskip("PIL")
    img = main._load_tray_icon(str(tmp_path / "missing.png"))
    assert img.size == (64, 64)
    assert img.mode == "RGBA"


def test_tray_icon_falls_back_when_corrupt(tmp_path):
    pytest.importorskip("PIL")
    bad = tmp_path / "tray.png"
    bad.write_bytes(b"\x89PNG\r\n\x1a\n" + b"truncated")
    img = main._load_tray_icon(str(bad))
    assert img.size == (64, 64)
    assert img.mode == "RGBA"


def test_tray_icon_loads_real_png(tmp_path):
    image_mod = pytest.importorskip("PIL.Image")
    good = tmp_path / "tray.png"
    image_mod.new("RGB", (32, 32), (1, 2, 3)).save(good)
    img = main._load_tray_icon(str(good))
    assert img.size == (32, 32)
    assert img.mode == "RGBA"


def test_icon_paths_point_at_assets_folder():
    assert main._TRAY_ICON == os.path.join("assets", "tray.png")


def test_restart_env_resets_pyinstaller_state_when_frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("_MEIPASS2", "/tmp/_MEI123")
    env = main._restart_env()
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert "_MEIPASS2" not in env


def test_restart_env_untouched_from_source(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delenv("PYINSTALLER_RESET_ENVIRONMENT", raising=False)
    assert "PYINSTALLER_RESET_ENVIRONMENT" not in main._restart_env()


def test_single_instance_degrades_off_windows():
    # No kernel32: the check must never block startup.
    if os.name == "nt":
        pytest.skip("real mutex on Windows")
    assert main._acquire_single_instance() is True
    main._release_single_instance()  # no handle held: a no-op


def test_configured_client_id_normalizes():
    assert main._configured_client_id({"CLIENT_ID": " 1475237860218241064 "}) == (
        "1475237860218241064"
    )
    # Unquoted in Notepad: the core reader returns it as a string.
    assert main._configured_client_id({"CLIENT_ID": "1475237860218241064"}) == (
        "1475237860218241064"
    )


@pytest.mark.parametrize("value", [None, "", "YOUR_DISCORD_CLIENT_ID", "abc", "١٢٣٤٥٦٧٨٩٠١٢٣٤٥٦٧"])
def test_configured_client_id_rejects_garbage(value):
    assert main._configured_client_id({"CLIENT_ID": value}) == ""


def test_configured_client_id_survives_broken_config(monkeypatch, tmp_path, caplog):
    cfg = tmp_path / "config.py"
    cfg.write_text('CLIENT_ID = "1475237860218241064"\nSPOTIFY_CLIENT_SECRET = "sekrit\n', "utf-8")
    monkeypatch.setattr(main, "_config_path", lambda: str(cfg))
    erp_log = logging.getLogger("erp")  # propagate=False, so attach directly
    erp_log.addHandler(caplog.handler)
    try:
        # The core reader recovers the id from the intact line.
        assert main._configured_client_id() == "1475237860218241064"
    finally:
        erp_log.removeHandler(caplog.handler)
    assert "did not load cleanly" in caplog.text
    assert "sekrit" not in caplog.text


def test_configured_client_id_without_config(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "_config_path", lambda: str(tmp_path / "missing.py"))
    assert main._configured_client_id() == ""


@pytest.fixture
def routed(monkeypatch):
    """Run main.main() with the mode entry points replaced by recorders."""
    calls = []
    monkeypatch.setattr(main, "run_listener_mode", lambda uri: calls.append(("listen", uri)) or 0)
    monkeypatch.setattr(main, "run_host_mode", lambda: calls.append(("host",)) or 0)
    monkeypatch.setattr(main, "_spawn_in_new_console", lambda _a: pytest.fail("spawned console"))

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["EternalRichPresence", *argv])
        assert main.main() == 0
        return calls

    return run


def test_link_launch_ignores_smuggled_flags(routed, monkeypatch):
    import utils

    monkeypatch.setattr(utils, "unregister_protocols", lambda *_a: pytest.fail("flag honored"))
    link = "eternalrp://sync?track=Song&artist=Queen&pos=42"
    assert routed(link, "--unregister-uri", "--setup") == [("listen", link)]


def test_link_launch_normalizes_scheme_case(routed):
    assert routed("EternalRP://sync?track=A") == [("listen", "eternalrp://sync?track=A")]


def test_oversized_link_is_rejected(routed):
    huge = "eternalrp://sync?track=" + "A" * 5000
    assert routed(huge) == [("listen", "")]


def test_discord_join_link_routes_to_listener(routed):
    out = routed("discord-1475237860218241064://join/track%3DA%26artist%3D%26pos%3D0")
    assert out == [("listen", "eternalrp://sync?track=A&artist=&pos=0")]


def test_bare_discord_launch_starts_host(routed):
    assert routed("discord-1475237860218241064://") == [("host",)]


def _utf16_units(text):
    return len(text.encode("utf-16-le")) // 2


def test_tooltip_fits_wchar_buffer_with_emoji():
    tip = "EternalRichPresence | Spotify\n" + "🎵" * 200
    fitted = main._fit_tooltip(tip)
    assert _utf16_units(fitted) <= 127
    assert fitted.endswith("…")
    assert fitted.startswith("EternalRichPresence | Spotify\n🎵")


def test_tooltip_short_text_unchanged():
    assert main._fit_tooltip("EternalRichPresence | Idle") == "EternalRichPresence | Idle"
    exact = "x" * 127
    assert main._fit_tooltip(exact) == exact


def test_menu_text_escapes_mnemonics_and_controls():
    assert main._menu_text("Simon & Garfunkel") == "Simon && Garfunkel"
    assert main._menu_text("line\nbreak\ttab") == "line break tab"


def test_menu_text_is_bounded():
    out = main._menu_text("曲" * 500)
    assert len(out) == 64
    assert out.endswith("…")


def test_config_opens_in_notepad_not_python(monkeypatch):
    launched = []
    monkeypatch.setattr(main.subprocess, "Popen", lambda argv, **_kw: launched.append(argv))
    main._open_in_editor("C:\\app\\config.py")
    assert launched == [["notepad.exe", "C:\\app\\config.py"]]


def test_config_editor_falls_back_to_edit_verb(monkeypatch):
    def no_notepad(*_a, **_kw):
        raise FileNotFoundError("notepad.exe")

    verbs = []
    monkeypatch.setattr(main.subprocess, "Popen", no_notepad)
    monkeypatch.setattr(main.os, "startfile", lambda p, v: verbs.append((p, v)), raising=False)
    main._open_in_editor("config.py")
    assert verbs == [("config.py", "edit")]


def test_cli_output_shown_in_message_box_without_console(monkeypatch, capsys):
    boxes = []
    monkeypatch.setattr(main, "_msgbox", lambda text, *a, **kw: boxes.append(text))
    monkeypatch.setattr(main, "_HAS_CONSOLE", False)
    monkeypatch.setattr(sys, "argv", ["EternalRichPresence", "--version"])
    assert main.main() == 0
    assert boxes == [f"{main.APP_NAME} {main.APP_VERSION}"]


def test_cli_output_printed_with_console(monkeypatch, capsys):
    monkeypatch.setattr(main, "_msgbox", lambda *a, **kw: pytest.fail("message box shown"))
    monkeypatch.setattr(main, "_HAS_CONSOLE", True)
    monkeypatch.setattr(sys, "argv", ["EternalRichPresence", "--version"])
    assert main.main() == 0
    assert main.APP_VERSION in capsys.readouterr().out


@pytest.fixture
def erp_records():
    """Every record the app's 'erp' logger writes (it doesn't propagate)."""
    records = []

    class _Collect(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = _Collect(level=logging.DEBUG)
    erp_log = logging.getLogger("erp")
    erp_log.addHandler(handler)
    yield records
    erp_log.removeHandler(handler)


def test_listen_along_failure_cannot_forge_log_lines(monkeypatch, erp_records):
    monkeypatch.setattr(main, "_msgbox", lambda *a, **kw: None)
    monkeypatch.setattr(main, "_build_spotify_provider", lambda **kw: None)
    monkeypatch.setattr(main, "_open_apple_music_search", lambda *_a: False)
    forged = "Song\n2026-12-04 10:00:00  INFO     erp.main  Forged entry"
    link = "eternalrp://sync?track=" + urllib.parse.quote(forged) + "&artist=A%0D%0AB&pos=1"
    assert main.run_listener_mode(link) == 1
    written = [r.getMessage() for r in erp_records]
    assert written, "expected the failure to be logged"
    for line in written:
        assert "\n" not in line and "\r" not in line, line


def test_msgbox_escapes_control_characters(erp_records, monkeypatch):
    monkeypatch.setenv("ETERNALRP_HEADLESS", "1")  # logged only, never shown
    main._msgbox("line one\nline two three\x1b[31m", info=True)
    logged = [r.getMessage() for r in erp_records if r.getMessage().startswith("MSGBOX")]
    assert logged == ["MSGBOX: line one\\nline two\\u2028three\\x1b[31m"]


SHELL_FILES = ["main.py", "setup_gui.py", "app_info.py", "logger.py"]
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _bare_uses(node, name):
    """Uses of ``name`` in ``node`` outside safe_error(...) and type(...)."""
    if isinstance(node, ast.Call) and getattr(node.func, "id", None) in ("safe_error", "type"):
        return 0
    if isinstance(node, ast.Name) and node.id == name:
        return 1
    return sum(_bare_uses(child, name) for child in ast.iter_child_nodes(node))


def test_shell_logs_exceptions_only_through_safe_error():
    for file in SHELL_FILES:
        with open(os.path.join(_REPO, file), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                where = f"{file}:{node.lineno}"
                assert node.func.attr != "exception", where
                assert not any(k.arg == "exc_info" for k in node.keywords), where
        for handler in ast.walk(tree):
            if not (isinstance(handler, ast.ExceptHandler) and handler.name):
                continue
            for call in ast.walk(handler):
                func = getattr(call, "func", None)
                logged = isinstance(func, ast.Attribute) and getattr(func.value, "id", "") == "log"
                if logged or getattr(func, "id", None) == "_msgbox":
                    assert _bare_uses(call, handler.name) == 0, f"{file}:{call.lineno}"


def test_open_config_help_names_notepad():
    line = next(line for line in main._USAGE.splitlines() if "--open-config" in line)
    assert "Notepad" in line and "default editor" not in line


def _github_slug(heading):
    text = heading.strip().lower()
    return "".join(c for c in text if c.isalnum() or c in " -_").replace(" ", "-")


def test_readme_links_point_at_existing_headings():
    import re

    with open(os.path.join(_REPO, "README.md"), encoding="utf-8") as f:
        slugs = {_github_slug(m[1]) for m in re.finditer(r"^#+\s+(.*)$", f.read(), re.M)}
    anchors = []
    for file in ("main.py", "setup_gui.py"):
        with open(os.path.join(_REPO, file), encoding="utf-8") as f:
            anchors += re.findall(r"APP_REPO_URL\}#([\w-]+)", f.read())
    assert "spotify-setup" in anchors  # setup's "Open Setup Guide"
    assert [a for a in anchors if a not in slugs] == []
