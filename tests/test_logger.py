# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Tests for where logger.py puts the log file."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logger  # noqa: E402
from app_info import APP_NAME  # noqa: E402


def test_log_dir_prefers_localappdata(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert logger._log_dir() == os.path.join(str(tmp_path), APP_NAME)
    assert os.path.isdir(tmp_path / APP_NAME)


def test_log_dir_without_localappdata_is_never_relative(monkeypatch, tmp_path):
    app_dir = str(tmp_path / "app")  # stands in for the checkout
    monkeypatch.setattr(logger, "app_root", lambda: app_dir)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.chdir(tmp_path)
    out = logger._log_dir()
    assert os.path.isabs(out)
    assert out == app_dir
    assert not (tmp_path / APP_NAME).exists()


def test_log_dir_skips_unwritable_localappdata(monkeypatch, tmp_path):
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x")
    monkeypatch.setenv("LOCALAPPDATA", str(blocker))
    app_dir = str(tmp_path / "app")
    monkeypatch.setattr(logger, "app_root", lambda: app_dir)
    assert logger._log_dir() == app_dir
