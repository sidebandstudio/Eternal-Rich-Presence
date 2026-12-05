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

import logging
import os
import queue
import signal
import sys
import threading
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
        # Called on the setup thread once setup returns; default: the user
        # picks Exit straight away.
        self.on_ready = lambda icon: icon.stop()
        self.show_error = None  # (image) -> exception to raise when shown, or None
        self.loop_timeout = 2.0  # how long the fake message loop waits for stop()
        # Raised by run() before readiness, like CreateWindowEx failing in
        # pystray's Windows backend.
        self.create_window_error = None
        self.setup_blocker = None  # an Event the setup thread waits on, if set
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
            error = host.show_error(self.icon) if (value and host.show_error) else None
            if error is not None:
                raise error
            self._visible = value
            host.record("icon shown" if value else "icon hidden")

        def _show(self):
            host.record("icon re-added")

        def run(self, setup=None):
            # As pystray 0.19.5 does: setup runs on its own thread, which
            # first blocks until the backend reports ready (_mark_ready puts
            # into the name-mangled queue); an exception in setup only kills
            # that thread, and the message loop keeps running until stop().
            host.record("tray run")
            self._stopped = threading.Event()
            self.__queue = queue.Queue()

            def setup_thread():
                self.__queue.get()
                if host.setup_blocker is not None:
                    host.setup_blocker.wait()
                try:
                    if setup is not None:
                        setup(self)
                    else:
                        self.visible = True
                except Exception:
                    host.record("setup thread died")
                    return
                host.on_ready(self)

            # pystray's thread is non-daemon; daemon here only so a broken
            # build can't hang the test run. Tests assert it finished.
            self._setup_thread = threading.Thread(target=setup_thread, daemon=True)
            self._setup_thread.start()
            if host.create_window_error is not None:
                raise host.create_window_error  # before _mark_ready
            self.__queue.put(True)  # _mark_ready
            if not self._stopped.wait(host.loop_timeout):
                host.record("loop still running")  # an invisible live process
            self._setup_thread.join(5)

        def stop(self):
            host.record("tray stop")
            self._stopped.set()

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
            host.cover_upload = cover_upload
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
            host.cover_upload = enabled

    presence = types.ModuleType("presence")
    presence.DiscordPresence = DiscordPresence
    presence.DiscordConnectionError = DiscordConnectionError

    class DiscordEventListener:
        def __init__(self, client_id, on_join, auto_accept=True):
            host.on_join = on_join
            host.auto_accept = auto_accept

        def start(self):
            host.record("listener started")

        def stop(self):
            host.record("listener stopped")

        def set_auto_accept(self, enabled):
            host.auto_accept = enabled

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
    # A real Tk window would block the test run; tests that want setup fake it.
    no_setup = types.ModuleType("setup_gui")
    no_setup.run_setup_gui = lambda: pytest.fail("the setup window would open")
    monkeypatch.setitem(sys.modules, "setup_gui", no_setup)

    cfg = tmp_path / "config.py"
    monkeypatch.setattr(main, "_config_path", lambda: str(cfg))
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "config", raising=False)

    monkeypatch.setattr(main, "_msgbox", lambda text, *a, **kw: h.boxes.append(text))
    monkeypatch.setattr(main, "_load_tray_icon", lambda *a: "tray-image")
    monkeypatch.setattr(main, "_fallback_tray_image", lambda: "fallback-image")
    monkeypatch.setattr(main, "_acquire_single_instance", lambda: True)
    monkeypatch.setattr(main, "_release_single_instance", lambda: h.record("mutex released"))
    monkeypatch.setattr(main, "_HAS_CONSOLE", False)
    # As if already in its own console: on Windows `python main.py` with no
    # arguments otherwise respawns itself as a real, separate app.
    monkeypatch.setenv("ETERNALRP_OWN_CONSOLE", "1")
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
    monkeypatch.setattr(
        utils, "unregister_protocols", lambda *a, **kw: h.record("unregistered") or True
    )
    h.cfg = cfg
    yield h
    sys.modules.pop("config", None)


def _write_valid_config(host, cid=EMBEDDED_CLIENT_ID):
    host.cfg.write_text(utils.render_config(client_id=cid), encoding="utf-8")


def _run_main(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["EternalRichPresence", *argv])
    return main.main()


def _registry_writes(host):
    return [e for e in host.events if e == "eternalrp" or e[0] == "discord handler"]


def test_first_run_registers_the_discord_handler(host, monkeypatch):
    assert not host.cfg.exists()  # a clean account
    assert _run_main(monkeypatch) == 0
    assert host.cfg.exists()
    assert _registry_writes(host) == ["eternalrp", ("discord handler", EMBEDDED_CLIENT_ID)]


def test_discord_handler_registered_once_when_config_exists(host, monkeypatch):
    _write_valid_config(host)
    assert _run_main(monkeypatch) == 0
    assert _registry_writes(host) == ["eternalrp", ("discord handler", EMBEDDED_CLIENT_ID)]


def test_host_launch_registers_once_with_the_final_client_id(host, monkeypatch):
    # config.py is removed after the CLI starts and before host mode reads it:
    # host mode recreates it with the embedded id, and only that id is written.
    _write_valid_config(host, cid="12345678901234567")
    monkeypatch.setattr(main, "_acquire_single_instance", lambda: host.cfg.unlink() is None or True)
    assert _run_main(monkeypatch) == 0
    assert ("presence", EMBEDDED_CLIENT_ID) in host.events
    assert _registry_writes(host) == ["eternalrp", ("discord handler", EMBEDDED_CLIENT_ID)]


@pytest.mark.parametrize(
    "flag",
    ["--version", "--help", "--print-paths", "--open-log", "--open-config", "--clear", "--setup"],
)
def test_information_and_maintenance_flags_never_write_the_registry(host, monkeypatch, flag):
    _write_valid_config(host)
    host.events.clear()
    monkeypatch.setattr(main, "_open_path", lambda path: host.record("opened"))
    monkeypatch.setattr(main, "_open_in_editor", lambda path: host.record("edited"))
    monkeypatch.setattr(main, "_clear_presence", lambda: host.record("cleared") or 0)
    fake_setup = types.ModuleType("setup_gui")
    fake_setup.run_setup_gui = lambda: host.record("setup") or True
    monkeypatch.setitem(sys.modules, "setup_gui", fake_setup)
    assert _run_main(monkeypatch, flag) == 0
    assert _registry_writes(host) == []
    assert "unregistered" not in host.events


def test_register_uri_writes_both_handlers_once(host, monkeypatch):
    _write_valid_config(host)
    assert _run_main(monkeypatch, "--register-uri") == 0
    assert _registry_writes(host) == ["eternalrp", ("discord handler", EMBEDDED_CLIENT_ID)]


def test_listen_along_link_launch_never_writes_the_registry(host, monkeypatch):
    monkeypatch.setattr(main.webbrowser, "open", lambda url: True)
    _write_valid_config(host)
    assert _run_main(monkeypatch, "eternalrp://sync?track=Song&artist=A&pos=1") == 0
    assert _registry_writes(host) == []


def _assert_clean_teardown(host):
    assert "loop still running" not in host.events
    assert "listener stopped" in host.events
    assert "presence disconnected" in host.events


def test_tray_icon_load_failure_exits_through_teardown(host, monkeypatch):
    # LoadImage failing inside pystray's setup thread, for any image.
    host.show_error = lambda image: OSError("LoadImage failed")
    _write_valid_config(host)
    assert _run_main(monkeypatch) == 1
    _assert_clean_teardown(host)
    assert "tray stop" in host.events
    assert any("will close" in box for box in host.boxes)


def test_tray_falls_back_to_generated_icon(host, monkeypatch):
    host.show_error = lambda image: OSError("bad ico") if image == "tray-image" else None
    _write_valid_config(host)
    assert _run_main(monkeypatch) == 0
    assert host.icon.icon == "fallback-image"
    assert not any("failed" in box for box in host.boxes)
    _assert_clean_teardown(host)


def test_unconfirmed_native_icon_exits_through_teardown(host, monkeypatch):
    # Shell_NotifyIconW(NIM_ADD) failed and pystray discarded the result.
    monkeypatch.setattr(main, "_native_tray_icon_present", lambda icon: False)
    monkeypatch.setattr(main, "_TRAY_CONFIRM_ATTEMPTS", 3)
    monkeypatch.setattr(main, "_TRAY_CONFIRM_INTERVAL_SEC", 0.01)
    _write_valid_config(host)
    assert _run_main(monkeypatch) == 1
    assert host.events.count("icon re-added") == 3  # retried, as at a slow sign-in
    _assert_clean_teardown(host)
    assert any("will close" in box for box in host.boxes)


def test_quitting_while_waiting_for_the_icon_is_not_a_failure(monkeypatch):
    monkeypatch.setattr(main, "_TRAY_CONFIRM_INTERVAL_SEC", 0.01)
    stop = threading.Event()
    stop.set()
    assert main._confirm_tray_icon(lambda: False, lambda: None, stop) is True


def test_native_icon_check_never_fails_off_windows():
    assert main._native_tray_icon_present(object()) is True


MARKER = "ZQXJ-PRIVATE-9931"
# %0A decodes to a newline in the title: logged raw, it would forge a line.
SECRET = f"eternalrp://sync?track=Song%0AForged&artist=Queen&pos=42&token={MARKER}"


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


def _assert_secret_not_logged(text):
    assert MARKER not in text
    assert "eternalrp://sync" not in text and "eternalrp%3A" not in text
    assert "track=" not in text and "token=" not in text and "term=" not in text
    assert not any(line.startswith("Forged") for line in text.splitlines())


def test_activity_join_secret_never_logged(host, monkeypatch, log_text):
    opened = threading.Event()
    monkeypatch.setattr(main.webbrowser, "open", lambda url: opened.set() or True)

    def join_then_exit(icon):
        host.on_join(SECRET)
        assert opened.wait(5), "the join never reached the browser fallback"
        icon.stop()

    host.on_ready = join_then_exit
    _write_valid_config(host)
    assert _run_main(monkeypatch) == 0
    text = log_text()
    _assert_secret_not_logged(text)
    assert "join received" in text.lower()


def test_link_launch_never_logs_the_url(host, monkeypatch, log_text):
    monkeypatch.setattr(main.webbrowser, "open", lambda url: True)
    _write_valid_config(host)
    assert _run_main(monkeypatch, SECRET) == 0
    text = log_text()
    _assert_secret_not_logged(text)
    assert "Apple Music search" in text


def test_discord_wrapped_link_never_logs_the_url(host, monkeypatch, log_text):
    monkeypatch.setattr(main.webbrowser, "open", lambda url: True)
    _write_valid_config(host)
    wrapped = "discord-1475237860218241064://join/" + main.urllib.parse.quote(SECRET, safe="")
    assert _run_main(monkeypatch, wrapped) == 0
    _assert_secret_not_logged(log_text())


def test_logged_titles_are_capped(host, monkeypatch, log_text):
    monkeypatch.setattr(main.webbrowser, "open", lambda url: True)
    _write_valid_config(host)
    assert _run_main(monkeypatch, "eternalrp://sync?track=" + "T" * 900 + "&pos=0") == 0
    assert "T" * 81 not in log_text()


@pytest.mark.allow_side_effects("subprocess")
def test_real_process_link_launch_ignores_smuggled_flags(tmp_path):
    """main.py as a real process with real argv: the listener runs for real
    (Spotify unconfigured), the smuggled flag is never honored and the link
    never reaches the log. Headless, so no browser, message box or registry
    write happens on the machine running the tests."""
    import subprocess

    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.exists(os.path.join(repo, "config.py")):
        pytest.skip("a local config.py would make this depend on its contents")
    env = {
        **os.environ,
        "LOCALAPPDATA": str(tmp_path),  # the log lands here
        "ETERNALRP_HEADLESS": "1",
    }
    result = subprocess.run(
        [sys.executable, os.path.join(repo, "main.py"), SECRET, "--unregister-uri"],
        env=env,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    text = (tmp_path / "EternalRichPresence" / "eternalrp.log").read_text(encoding="utf-8")
    assert "Ignoring 1 extra argument(s) after a link" in text
    assert "Headless: skipped opening an Apple Music search" in text
    assert "handlers were removed" not in text
    _assert_secret_not_logged(text)


def _menu_action(icon, *path):
    items = icon.menu.items
    for name in path:
        item = next(i for i in items if getattr(i, "text", None) == name)
        items = getattr(item.action, "items", None)
    return item


def test_restart_after_settings_saved_happens_after_teardown(host, monkeypatch):
    fake_setup = types.ModuleType("setup_gui")
    fake_setup.run_setup_gui = lambda: True  # the user saved
    monkeypatch.setitem(sys.modules, "setup_gui", fake_setup)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "C:\\Apps\\EternalRichPresence.exe")
    spawned = []
    monkeypatch.setattr(
        main.subprocess,
        "Popen",
        lambda args, env=None, **kw: spawned.append(env) or host.record(("spawn", tuple(args))),
    )

    def open_setup(icon):
        item = _menu_action(icon, "Dev", "Open Setup")
        item.action(icon, item)

    host.on_ready = open_setup
    _write_valid_config(host)
    assert main.run_host_mode() == 0
    order = [
        "listener stopped",
        "presence disconnected",
        "mutex released",
        ("spawn", ("C:\\Apps\\EternalRichPresence.exe",)),
    ]
    assert [e for e in host.events if e in order] == order
    assert spawned[0]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


def test_no_restart_on_plain_exit(host, monkeypatch):
    monkeypatch.setattr(main.subprocess, "Popen", lambda *a, **kw: pytest.fail("restarted"))
    _write_valid_config(host)
    assert main.run_host_mode() == 0
    assert "mutex released" not in host.events


def test_repeated_poll_error_logs_one_traceback(host, monkeypatch, log_text):
    def wait_for(count):
        deadline = main.time.monotonic() + 5
        while host.polls < count and main.time.monotonic() < deadline:
            main.time.sleep(0.005)
        assert host.polls >= count

    def fail_recover_fail(icon):
        host.poll_error = RuntimeError("boom")
        wait_for(6)
        host.poll_error = None  # one good poll resets the dedupe
        wait_for(host.polls + 2)
        host.poll_error = RuntimeError("boom")
        wait_for(host.polls + 3)
        icon.stop()

    host.on_ready = fail_recover_fail
    _write_valid_config(host)
    assert main.run_host_mode() == 0
    text = log_text()
    assert text.count("Poll error (will retry)") == 2
    assert text.count("Traceback") == 2
    assert text.count("Poll error repeated") >= 5


def test_poll_error_text_is_logged_on_one_line_without_links(host, monkeypatch, log_text):
    # A dependency's exception put a multi-line diagnostic and a whole invite
    # link in the log.
    def fail_then_exit(icon):
        host.poll_error = RuntimeError(f"Upstream said:\n  502 Bad Gateway\n{SECRET}")
        deadline = main.time.monotonic() + 5
        while host.polls < 3 and main.time.monotonic() < deadline:
            main.time.sleep(0.005)
        icon.stop()

    host.on_ready = fail_then_exit
    _write_valid_config(host)
    assert main.run_host_mode() == 0
    text = log_text()
    _assert_secret_not_logged(text)
    assert "Poll error (will retry): RuntimeError: Upstream said: 502 Bad Gateway <redacted>" in (
        text.splitlines()
    )


# --- config snapshots: the shell reads only through the core reader ---------

CFG_SECRET = "sk_live_4f9a8b7c6d5e"
CFG_SPOTIFY_ID = "0123456789abcdef0123456789abcdef"
DAMAGED_CFG = (
    'CLIENT_ID = "1475237860218241064"\n'
    f'SPOTIFY_CLIENT_ID = "{CFG_SPOTIFY_ID}"\n'
    f"SPOTIFY_CLIENT_SECRET = {CFG_SECRET} oops\n"
    "AUTO_ACCEPT_JOIN_REQUESTS = maybe()\n"
    "COVER_ART_UPLOAD = False\n"
)


def _sentinel_config(host, tmp_path):
    """A valid config.py that leaves a file behind if anything executes it."""
    sentinel = tmp_path / "config-was-executed"
    host.cfg.write_text(
        f"import pathlib\npathlib.Path({str(sentinel)!r}).write_text('x')\n"
        + utils.render_config(client_id=EMBEDDED_CLIENT_ID),
        encoding="utf-8",
    )
    return sentinel


def _click(icon, *path):
    item = _menu_action(icon, *path)
    item.action(icon, item)


def test_host_mode_and_tray_toggles_never_execute_config(host, monkeypatch, tmp_path):
    sentinel = _sentinel_config(host, tmp_path)

    def toggle_then_exit(icon):
        _click(icon, "Settings", "Show Album Art")
        _click(icon, "Settings", "Auto-Accept Join Requests")
        icon.stop()

    host.on_ready = toggle_then_exit
    assert _run_main(monkeypatch) == 0
    assert not sentinel.exists()
    assert "config" not in sys.modules
    assert host.cover_upload is False and host.auto_accept is False


def test_link_launch_and_clear_never_execute_config(host, monkeypatch, tmp_path):
    sentinel = _sentinel_config(host, tmp_path)
    monkeypatch.setattr(main.webbrowser, "open", lambda url: True)
    assert _run_main(monkeypatch, "eternalrp://sync?track=Song&artist=A&pos=1") == 0

    class Presence:
        def __init__(self, client_id):
            host.record(("clear for", client_id))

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
    assert _run_main(monkeypatch, "--clear") == 0
    assert ("clear for", EMBEDDED_CLIENT_ID) in host.events
    assert not sentinel.exists()
    assert "config" not in sys.modules


def test_damaged_config_runs_on_recovered_values_with_a_warning(host, monkeypatch, log_text):
    host.cfg.write_text(DAMAGED_CFG, encoding="utf-8")
    assert _run_main(monkeypatch) == 0
    assert ("presence", "1475237860218241064") in host.events
    assert host.cover_upload is False  # recovered as a real False
    assert host.auto_accept is False  # unreadable, so off
    warning = [b for b in host.boxes if "couldn't be read" in b]
    assert warning and "SPOTIFY_CLIENT_SECRET" in warning[0]
    assert "AUTO_ACCEPT_JOIN_REQUESTS" in warning[0]
    assert CFG_SECRET not in "\n".join(host.boxes) and CFG_SECRET not in log_text()


def test_tray_toggle_writes_one_core_snapshot_after_an_external_edit(host, monkeypatch, log_text):
    _write_valid_config(host)

    def damage_then_toggle(icon):
        host.cfg.write_text(DAMAGED_CFG, encoding="utf-8")  # edited in Notepad meanwhile
        _click(icon, "Settings", "Show Album Art")  # on at startup, so now off
        icon.stop()

    host.on_ready = damage_then_toggle
    assert _run_main(monkeypatch) == 0
    saved = utils.read_config_values(str(host.cfg))
    assert not saved.recovered
    assert saved["COVER_ART_UPLOAD"] is False
    assert saved["SPOTIFY_CLIENT_ID"] == CFG_SPOTIFY_ID  # recovered values carried over
    assert saved["AUTO_ACCEPT_JOIN_REQUESTS"] is False  # never re-enabled
    backups = sorted(p.name for p in host.cfg.parent.iterdir() if p.name.endswith(".bak"))
    assert backups == ["config.py.bak"]
    assert (host.cfg.parent / "config.py.bak").read_text(encoding="utf-8") == DAMAGED_CFG
    assert CFG_SECRET not in log_text()


# --- tray failures before readiness, console runs, late Explorer ----------


def test_window_failure_before_ready_releases_pystrays_setup_thread(host, monkeypatch):
    host.create_window_error = OSError("CreateWindowEx failed")
    _write_valid_config(host)
    assert main.run_host_mode() == 1
    assert not host.icon._setup_thread.is_alive()  # the process can exit
    assert main._force_exit is False
    _assert_clean_teardown(host)
    assert any("will close" in box for box in host.boxes)


def test_stuck_setup_thread_forces_the_process_to_exit(host, monkeypatch):
    host.create_window_error = OSError("CreateWindowEx failed")
    host.setup_blocker = threading.Event()  # never set: the thread can't finish
    monkeypatch.setattr(main, "_TRAY_SETUP_JOIN_SEC", 0.05)
    monkeypatch.setattr(main, "_force_exit", False)
    _write_valid_config(host)
    try:
        assert main.run_host_mode() == 1
        assert main._force_exit is True
    finally:
        host.setup_blocker.set()
    exits = []
    monkeypatch.setattr(main.os, "_exit", lambda code: exits.append(code))
    main._exit_process(1)
    assert exits == [1]


def test_exit_process_normally_uses_sys_exit(monkeypatch):
    monkeypatch.setattr(main, "_force_exit", False)
    monkeypatch.setattr(main.os, "_exit", lambda code: pytest.fail("forced exit"))
    with pytest.raises(SystemExit) as exc:
        main._exit_process(3)
    assert exc.value.code == 3


def test_console_run_exits_when_the_icon_never_appears(host, monkeypatch):
    monkeypatch.setattr(main, "_HAS_CONSOLE", True)
    monkeypatch.setattr(main, "_native_tray_icon_present", lambda icon: False)
    monkeypatch.setattr(main, "_TRAY_CONFIRM_ATTEMPTS", 2)
    monkeypatch.setattr(main, "_TRAY_CONFIRM_INTERVAL_SEC", 0.01)
    _write_valid_config(host)
    result = []
    runner = threading.Thread(target=lambda: result.append(main.run_host_mode()), daemon=True)
    runner.start()
    runner.join(10)
    assert result == [1], "a console run waited for Ctrl+C instead of exiting"
    _assert_clean_teardown(host)


def test_late_icon_is_re_added_before_startup_is_reported(host, monkeypatch, log_text):
    answers = iter([False, False, True])
    monkeypatch.setattr(main, "_native_tray_icon_present", lambda _icon: next(answers))
    monkeypatch.setattr(main, "_TRAY_CONFIRM_INTERVAL_SEC", 0.01)
    host.on_ready = lambda icon: (host.record("ready"), icon.stop())
    _write_valid_config(host)
    assert main.run_host_mode() == 0
    events = host.events
    assert events.count("icon re-added") == 2
    last_re_add = len(events) - 1 - events[::-1].index("icon re-added")
    assert last_re_add < events.index("ready")
    assert "System tray started" in log_text()


# --- ETERNALRP_HEADLESS: a real process that shows and writes nothing --------


@pytest.mark.allow_side_effects("console")
def test_headless_never_respawns_in_a_console(monkeypatch):
    assert main._should_spawn_new_console([], os_name="nt") is True
    monkeypatch.setenv("ETERNALRP_HEADLESS", "1")
    assert main._should_spawn_new_console([], os_name="nt") is False


def test_headless_host_mode_writes_no_registry(host, monkeypatch):
    monkeypatch.setenv("ETERNALRP_HEADLESS", "1")
    monkeypatch.setattr(utils, "is_autostart_enabled", lambda: True)
    monkeypatch.setattr(utils, "set_autostart", lambda on: host.record("autostart") or True)

    def toggle_autostart_then_exit(icon):
        _click(icon, "Settings", "Start with Windows")
        _click(icon, "Dev", "Remove Listen Along Links")
        icon.stop()

    host.on_ready = toggle_autostart_then_exit
    _write_valid_config(host)
    assert _run_main(monkeypatch) == 0
    assert _registry_writes(host) == []
    assert "autostart" not in host.events and "unregistered" not in host.events


@pytest.mark.parametrize("flag", ["--register-uri", "--unregister-uri"])
def test_headless_registry_flags_write_nothing(host, monkeypatch, flag):
    monkeypatch.setenv("ETERNALRP_HEADLESS", "1")
    _write_valid_config(host)
    _run_main(monkeypatch, flag)
    assert _registry_writes(host) == [] and "unregistered" not in host.events


def test_headless_message_box_is_logged_not_shown(monkeypatch, log_text):
    monkeypatch.setenv("ETERNALRP_HEADLESS", "1")
    main._msgbox("Something happened", info=True)  # MessageBoxW would fail the test
    assert "MSGBOX: Something happened" in log_text()


def test_help_mentions_the_headless_switch():
    assert "ETERNALRP_HEADLESS=1" in main._USAGE


def test_host_privacy_settings_are_off_unless_read_as_real_booleans(host, monkeypatch):
    from test_shell_config_recovery import _non_boolean_snapshot

    monkeypatch.setattr(utils, "read_config_values", _non_boolean_snapshot)
    _write_valid_config(host)
    assert _run_main(monkeypatch) == 0
    assert host.cover_upload is False and host.auto_accept is False
    assert any("(SyntaxError)" in box and "ASSET_KEY" in box for box in host.boxes)
