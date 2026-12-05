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

import pytest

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


INVITE = "eternalrp://sync?track=Song&artist=Queen&pos=42&token=ZQXJ9931"


def _error(message):
    try:
        raise RuntimeError(message)
    except RuntimeError as e:
        return e


def test_safe_error_is_one_line_with_type_and_no_link_or_secret():
    text = logger.safe_error(
        _error(f"upstream said:\n  bad gateway\r\n{INVITE}\nBearer abcdef0123456789abcdef01")
    )
    assert text == "RuntimeError: upstream said: bad gateway <redacted> Bearer <redacted>"


def test_safe_error_removes_urls_queries_and_long_tokens():
    text = logger.safe_error(
        _error(
            "url: /v1/search?q=track%3ASong at https://api.spotify.com/v1/me "
            "client_secret fedcba9876543210fedcba9876543210 secret: hunter2"
        )
    )
    assert "spotify.com" not in text and "q=track" not in text
    assert "fedcba98" not in text and "hunter2" not in text


def test_safe_error_keeps_ids_paths_and_plain_words():
    text = logger.safe_error(OSError(2, "No such file", r"C:\Users\me\AppData\config.py"))
    assert "AppData" in text and "config.py" in text
    assert "1475237860218241064" in logger.safe_error(_error("unknown 1475237860218241064"))


def test_safe_error_caps_length_and_escapes_control_characters():
    text = logger.safe_error(_error("x\x1b[31m" + "word " * 200))
    assert len(text) <= len("RuntimeError: ") + 200
    assert "\x1b" not in text and "\\x1b" in text
    assert logger.safe_error(ValueError()) == "ValueError"


def test_safe_error_trace_has_frames_but_not_the_message():
    text = logger.safe_error(_error(f"boom {INVITE}"), trace=True)
    first, *rest = text.splitlines()
    assert first == "RuntimeError: boom <redacted>"
    assert rest[0] == "Traceback (most recent call last):"
    assert "_error" in text and "ZQXJ9931" not in text


@pytest.mark.parametrize(
    "message",
    [
        "{'client_secret': 'abc def SECRETVALUE', 'x': 1}",
        '{"access_token": "SECRETVALUE", "token_type": "Bearer"}',
        '{"refresh_token":"SECRETVALUE"}',
        "SpotifyOAuth(client_secret='SECRET VALUE')",
        "{'code': 'SECRETVALUE'}",
        "{'password': 'it\\'s SECRETVALUE'}",
        '{"Authorization": "Bearer SECRETVALUE"}',
        "Authorization: Bearer SECRETVALUE",
        "refresh_token=SECRETVALUE&x=1",
        "cookie: SECRETVALUE",
    ],
)
def test_safe_error_redacts_credential_key_value_pairs(message):
    text = logger.safe_error(_error(f"request failed: {message} (more)"))
    assert "SECRET" not in text and "VALUE" not in text
    assert text.startswith("RuntimeError: request failed:")


def test_safe_error_keeps_status_codes_and_error_names():
    text = logger.safe_error(_error("{'status_code': 503, 'error': 'invalid_grant'}"))
    assert "503" in text and "invalid_grant" in text
