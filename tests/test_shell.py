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

import os
import sys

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
