# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""An unreadable config.py (here: quotes removed from a Spotify secret, so
Python's NameError quotes the bare value) must never put the secret in the
log, must not show defaults as the user's settings, and must not be
overwritten without a backup. Covers the setup window's state and save, the
tray quick-toggles, --clear and config reloads. Pure logic, no Tk needed."""

import logging
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402
import setup_gui  # noqa: E402
import utils  # noqa: E402
from app_info import DEFAULT_ASSET_KEY, EMBEDDED_CLIENT_ID, config_load_error  # noqa: E402

SECRET = "sk_live_4f9a8b7c6d5e"
BROKEN = (
    'CLIENT_ID = "1475237860218241064"\n'
    'SPOTIFY_CLIENT_ID = "0123456789abcdef0123456789abcdef"\n'
    f"SPOTIFY_CLIENT_SECRET = {SECRET}\n"  # the quotes were removed by hand
    "AUTO_ACCEPT_JOIN_REQUESTS = False\n"
    "COVER_ART_UPLOAD = False\n"
)


@pytest.fixture
def log_text():
    """Everything the app's 'erp' logger writes, as text (it doesn't propagate)."""
    lines = []

    class _Collect(logging.Handler):
        def emit(self, record):
            lines.append(self.format(record))

    handler = _Collect(level=logging.DEBUG)
    handler.setFormatter(logging.Formatter("%(message)s"))
    erp_log = logging.getLogger("erp")
    erp_log.addHandler(handler)
    yield lambda: "\n".join(lines)
    erp_log.removeHandler(handler)


@pytest.fixture
def broken_cfg(tmp_path, monkeypatch):
    cfg = tmp_path / "config.py"
    cfg.write_text(BROKEN, encoding="utf-8")
    monkeypatch.setattr(main, "_config_path", lambda: str(cfg))
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "config", raising=False)
    yield cfg
    sys.modules.pop("config", None)


def test_load_error_reports_only_the_type(broken_cfg, tmp_path):
    assert config_load_error(str(broken_cfg)) == "NameError"
    assert config_load_error(str(tmp_path / "missing.py")) is None
    good = tmp_path / "good.py"
    good.write_text(utils.render_config(client_id="1"), encoding="utf-8")
    assert config_load_error(str(good)) is None


def test_setup_state_for_unreadable_config(broken_cfg, log_text):
    fields, auto_accept, cover_upload, problem = setup_gui._initial_state(str(broken_cfg))
    assert problem == "NameError"
    # Unknown settings start off, not at the defaults' "on".
    assert auto_accept is False and cover_upload is False
    assert fields["SPOTIFY_CLIENT_ID"] == "" and fields["SPOTIFY_CLIENT_SECRET"] == ""
    assert fields["CLIENT_ID"] == EMBEDDED_CLIENT_ID
    assert fields["ASSET_KEY"] == DEFAULT_ASSET_KEY
    assert SECRET not in log_text()


def test_setup_state_for_readable_config(tmp_path):
    cfg = tmp_path / "config.py"
    cfg.write_text(
        utils.render_config(
            client_id="1475237860218241064",
            spotify_client_id="abc",
            spotify_client_secret="def",
            auto_accept_join_requests=False,
            cover_art_upload=True,
        ),
        encoding="utf-8",
    )
    fields, auto_accept, cover_upload, problem = setup_gui._initial_state(str(cfg))
    assert problem is None
    assert fields["SPOTIFY_CLIENT_SECRET"] == "def"
    assert auto_accept is False and cover_upload is True


def test_save_over_unreadable_config_keeps_a_backup(broken_cfg, log_text):
    values = {
        "CLIENT_ID": EMBEDDED_CLIENT_ID,
        "ASSET_KEY": DEFAULT_ASSET_KEY,
        "SPOTIFY_CLIENT_ID": "",
        "SPOTIFY_CLIENT_SECRET": "",
        "SPOTIFY_REDIRECT_URI": "",
    }
    setup_gui._save_config(values, False, False, str(broken_cfg))
    backup = broken_cfg.with_name("config.py.bak")
    assert backup.read_text(encoding="utf-8") == BROKEN  # byte-for-byte
    new = utils.read_config_values(str(broken_cfg))
    assert new["COVER_ART_UPLOAD"] is False and new["AUTO_ACCEPT_JOIN_REQUESTS"] is False
    assert SECRET not in log_text()

    # A second unreadable save never overwrites the first backup.
    broken_cfg.write_text(BROKEN.replace(SECRET, "other_bare_value"), encoding="utf-8")
    setup_gui._save_config(values, False, False, str(broken_cfg))
    assert backup.read_text(encoding="utf-8") == BROKEN
    assert "other_bare_value" in broken_cfg.with_name("config.py.bak2").read_text("utf-8")


def test_save_over_readable_config_makes_no_backup(tmp_path):
    cfg = tmp_path / "config.py"
    cfg.write_text(utils.render_config(client_id="1"), encoding="utf-8")
    values = {
        "CLIENT_ID": EMBEDDED_CLIENT_ID,
        "ASSET_KEY": "k",
        "SPOTIFY_CLIENT_ID": "",
        "SPOTIFY_CLIENT_SECRET": "",
        "SPOTIFY_REDIRECT_URI": "",
    }
    setup_gui._save_config(values, True, False, str(cfg))
    assert sorted(os.listdir(tmp_path)) == ["config.py"]


def test_gui_writer_never_reads_an_unreadable_file(broken_cfg, log_text):
    setup_gui._write_config("1", "k", "", "", "", cfg_path=str(broken_cfg))
    vals = utils.read_config_values(str(broken_cfg))
    # Toggles it couldn't read are written off, not reset to on.
    assert vals["COVER_ART_UPLOAD"] is False
    assert SECRET not in log_text()


def test_tray_toggle_refuses_to_rewrite_unreadable_config(broken_cfg, log_text):
    assert main._set_config_values(COVER_ART_UPLOAD=True) is False
    assert broken_cfg.read_text(encoding="utf-8") == BROKEN
    assert SECRET not in log_text()


def test_tray_toggle_updates_readable_config(tmp_path, monkeypatch):
    cfg = tmp_path / "config.py"
    cfg.write_text(utils.render_config(client_id="1", cover_art_upload=True), encoding="utf-8")
    monkeypatch.setattr(main, "_config_path", lambda: str(cfg))
    assert main._set_config_values(COVER_ART_UPLOAD=False) is True
    assert utils.read_config_values(str(cfg))["COVER_ART_UPLOAD"] is False


def test_reload_of_a_config_broken_while_running(broken_cfg, tmp_path, log_text):
    good = utils.render_config(client_id="1475237860218241064")
    broken_cfg.write_text(good, encoding="utf-8")
    import config  # noqa: F401  (loaded while valid)

    broken_cfg.write_text(BROKEN + "\n# changed\n", encoding="utf-8")
    main._reload_config()  # must not raise
    assert "config" not in sys.modules
    assert "NameError" in log_text()
    assert SECRET not in log_text()


def test_clear_with_unreadable_config(broken_cfg, monkeypatch, log_text):
    used = []

    class Presence:
        def __init__(self, client_id):
            used.append(client_id)

        def connect(self):
            pass

        def clear(self, pid=None):
            pass

        def update(self, **kw):
            pass

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "pypresence", types.SimpleNamespace(Presence=Presence))
    monkeypatch.setattr(main.time, "sleep", lambda _s: None)
    monkeypatch.setattr(main, "_msgbox", lambda *a, **kw: pytest.fail("error dialog shown"))
    monkeypatch.setattr(sys, "argv", ["EternalRichPresence", "--clear"])
    assert main.main() == 0
    assert used == [EMBEDDED_CLIENT_ID]
    assert SECRET not in log_text()
