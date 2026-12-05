# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Tests for the protocol-handler command builder: source-mode runs must
include the entry script (bare python.exe swallowed the URI and broke every
Listen Along link registered from a dev checkout)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import (  # noqa: E402
    _UPLOAD_HOSTS,
    _detect_image_format,
    _encode_within,
    _protocol_command,
    is_autostart_enabled,
    set_autostart,
    unregister_protocols,
)


def test_source_mode_includes_entry_script():
    cmd = _protocol_command()
    assert cmd.endswith(' "%1"')
    assert "main.py" in cmd
    assert sys.executable in cmd


def test_frozen_mode_uses_bare_executable(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    cmd = _protocol_command()
    assert "main.py" not in cmd
    assert cmd == f'"{os.path.abspath(sys.executable)}" "%1"'


def test_explicit_exe_path_wins():
    exe = os.path.abspath("/opt/EternalRichPresence.exe")
    assert _protocol_command(exe) == f'"{exe}" "%1"'


def test_detect_image_format_magic_bytes():
    assert _detect_image_format(b"\xff\xd8\xff\xe0rest") == ("image/jpeg", "jpg")
    assert _detect_image_format(b"\x89PNG\r\n\x1a\n" + b"0" * 8) == ("image/png", "png")
    assert _detect_image_format(b"GIF89a" + b"0" * 8) == ("image/gif", "gif")
    assert _detect_image_format(b"RIFF1234WEBP") == ("image/webp", "webp")
    # Short/empty buffers fall back instead of crashing.
    assert _detect_image_format(b"") == ("image/jpeg", "jpg")
    assert _detect_image_format(b"ab") == ("image/jpeg", "jpg")


def test_upload_only_to_expiring_host():
    # No permanent host: "now playing" art must never be published for good.
    assert [h["name"] for h in _UPLOAD_HOSTS] == ["litterbox.catbox.moe"]
    assert _UPLOAD_HOSTS[0]["fields"]["time"] == "24h"


def test_upload_response_must_be_a_litterbox_url():
    validate = _UPLOAD_HOSTS[0]["validate"]
    assert validate("https://litter.catbox.moe/abc123.jpg")
    assert not validate("http://litter.catbox.moe/abc123.jpg")
    assert not validate("https://evil.example/?https://litter.catbox.moe/")
    assert not validate("https://litter.catbox.moe/" + "a" * 300)
    assert not validate("Error: file too large")


def test_registry_helpers_degrade_gracefully_off_windows():
    if sys.platform == "win32":
        return  # exercised for real on the Windows CI job
    assert set_autostart(True) is False
    assert is_autostart_enabled() is False
    assert unregister_protocols("123") is False


def test_encode_within_budget_boundaries():
    assert _encode_within("ab", 10) == "ab"
    assert _encode_within("", 10) == ""
    assert _encode_within("ab", 0) == ""
    # é encodes to %C3%A9 (6 chars): a multibyte char that would straddle the
    # budget is dropped whole, never emitted as a mangled half-escape.
    assert _encode_within("é", 2) == ""
    assert _encode_within("aé", 7) == "a%C3%A9"
    assert _encode_within("aé", 6) == "a"


def test_discord_client_id_validation():
    from utils import _valid_client_id

    assert _valid_client_id("1475237860218241064")
    assert _valid_client_id(" 1475237860218241064 ")
    assert _valid_client_id(1475237860218241064)
    assert not _valid_client_id("YOUR_DISCORD_CLIENT_ID")
    assert not _valid_client_id("")
    assert not _valid_client_id(None)
    assert not _valid_client_id("123")
    assert not _valid_client_id("1475237860218241064\\shell\\open")
    assert not _valid_client_id("١٤٧٥٢٣٧٨٦٠٢١٨٢٤١٠٦٤")  # non-ASCII digits


def test_garbage_client_id_never_reaches_the_registry(monkeypatch):
    import utils

    calls = []
    monkeypatch.setattr(utils, "_register_protocol", lambda *a: calls.append(a) or True)
    assert utils.register_discord_launch("..\\..\\Run", silent=True) is False
    assert calls == []
    assert utils.register_discord_launch("1475237860218241064", silent=True) is True
    assert calls[0][0] == "discord-1475237860218241064"
