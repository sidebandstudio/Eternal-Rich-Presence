# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Drive main.main() / run_host_mode() end to end with fake pystray, presence,
manager and event-listener modules: first-run registration, tray startup
failure, teardown and restart ordering, and repeated poll errors. Pure logic;
nothing here needs Windows, a display, Discord or Spotify."""

import os
import signal
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402
import utils  # noqa: E402
from app_info import EMBEDDED_CLIENT_ID  # noqa: E402


class FakeHost:
    """Records what the app shell does; tests set the hooks."""

    def __init__(self):
        self.events = []
        self.boxes = []
        self.polls = 0
        self.poll_error = None  # exception raised by every get_now_playing()
        self.run_hook = None  # (icon, setup) -> None; default: run setup, return
        self.show_error = None  # exception raised when the icon is made visible
        self.icon = None

    def record(self, event):
        self.events.append(event)


def _fake_modules(host):
    class Menu:
        SEPARATOR = object()

        def __init__(self, *items):
            self.items = items

    class MenuItem:
        def __init__(self, text, action, checked=None, enabled=True):
            self.text = text
            self.action = action

    class Icon:
        def __init__(self, name, image, title, menu):
            self.icon = image
            self.title = title
            self.menu = menu
            self._visible = False
            host.icon = self

        @property
        def visible(self):
            return self._visible

        @visible.setter
        def visible(self, value):
            if value and host.show_error is not None:
                raise host.show_error
            self._visible = value
            host.record("icon shown" if value else "icon hidden")

        def _show(self):
            host.record("icon re-added")

        def run(self, setup=None):
            host.record("tray run")
            if host.run_hook is not None:
                host.run_hook(self, setup)
            elif setup is not None:
                setup(self)
            else:
                self.visible = True

        def stop(self):
            host.record("tray stop")

    pystray = types.ModuleType("pystray")
    pystray.Icon, pystray.Menu, pystray.MenuItem = Icon, Menu, MenuItem

    class ProviderManager:
        def __init__(self, providers):
            self.state = "idle"
            self.status_detail = "Waiting for music"
            self.active_provider = None

        def get_now_playing(self):
            host.polls += 1
            if host.poll_error is not None:
                raise host.poll_error
            return None

    manager = types.ModuleType("manager")
    manager.ProviderManager = ProviderManager

    apple = types.ModuleType("providers.apple_music")
    apple.AppleMusicProvider = lambda: object()

    class DiscordConnectionError(RuntimeError):
        pass

    class DiscordPresence:
        def __init__(self, client_id, asset_key="", cover_upload=True):
            host.record(("presence", client_id))
            self.is_connected = False
            self.current_track = None

        def connect(self):
            self.is_connected = True

        def clear(self):
            pass

        def update(self, track, name=""):
            pass

        def disconnect(self):
            if self.is_connected or ("presence disconnected" not in host.events):
                host.record("presence disconnected")
            self.is_connected = False

        def set_cover_upload(self, enabled):
            pass

    presence = types.ModuleType("presence")
    presence.DiscordPresence = DiscordPresence
    presence.DiscordConnectionError = DiscordConnectionError

    class DiscordEventListener:
        def __init__(self, client_id, on_join, auto_accept=True):
            pass

        def start(self):
            host.record("listener started")

        def stop(self):
            host.record("listener stopped")

        def set_auto_accept(self, enabled):
            pass

    events = types.ModuleType("discord_events")
    events.DiscordEventListener = DiscordEventListener

    return {
        "pystray": pystray,
        "manager": manager,
        "providers.apple_music": apple,
        "presence": presence,
        "discord_events": events,
    }


@pytest.fixture
def host(monkeypatch, tmp_path):
    h = FakeHost()
    for name, module in _fake_modules(h).items():
        monkeypatch.setitem(sys.modules, name, module)

    cfg = tmp_path / "config.py"
    monkeypatch.setattr(main, "_config_path", lambda: str(cfg))
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "config", raising=False)

    monkeypatch.setattr(main, "_msgbox", lambda text, *a, **kw: h.boxes.append(text))
    monkeypatch.setattr(main, "_load_tray_icon", lambda *a: "tray-image")
    monkeypatch.setattr(main, "_acquire_single_instance", lambda: True)
    monkeypatch.setattr(main, "_release_single_instance", lambda: h.record("mutex released"))
    monkeypatch.setattr(main, "_HAS_CONSOLE", False)
    monkeypatch.setattr(main, "POLL_INTERVAL_SEC", 0.01)
    monkeypatch.setattr(main, "IDLE_POLL_INTERVAL_SEC", 0.01)
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    monkeypatch.setattr(main.atexit, "register", lambda *a: None)
    monkeypatch.setattr(main.atexit, "unregister", lambda *a: None)

    monkeypatch.setattr(utils, "register_uri_scheme", lambda *a, **kw: h.record("eternalrp") or 1)
    monkeypatch.setattr(
        utils,
        "register_discord_launch",
        lambda cid, *a, **kw: h.record(("discord handler", cid)) or True,
    )
    monkeypatch.setattr(utils, "is_autostart_enabled", lambda: False)
    monkeypatch.setattr(main, "_registered_discord_id", "", raising=False)
    h.cfg = cfg
    yield h
    sys.modules.pop("config", None)


def _write_valid_config(host, cid=EMBEDDED_CLIENT_ID):
    host.cfg.write_text(utils.render_config(client_id=cid), encoding="utf-8")


def _run_main(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["EternalRichPresence", *argv])
    return main.main()


def test_first_run_registers_the_discord_handler(host, monkeypatch):
    assert not host.cfg.exists()  # a clean account
    assert _run_main(monkeypatch) == 0
    assert host.cfg.exists()
    assert ("discord handler", EMBEDDED_CLIENT_ID) in host.events
    assert "eternalrp" in host.events


def test_discord_handler_registered_once_when_config_exists(host, monkeypatch):
    _write_valid_config(host)
    assert _run_main(monkeypatch) == 0
    assert host.events.count(("discord handler", EMBEDDED_CLIENT_ID)) == 1
