# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Guards that keep the test run from touching the machine it runs on.

Tests that reached a Windows-only branch used to start real copies of the
app (the dedicated-console respawn), write HKCU protocol keys pointing at the
checkout, create config.py in the source folder and leave processes running
that kept pytest from finishing. On every platform each of these effects now
fails the test that caused it unless the test replaces it with its own fake,
or opts in with ``@pytest.mark.allow_side_effects("subprocess", ...)``:

- ``subprocess``: subprocess.Popen / subprocess.run (and so the restart
  relaunch and webbrowser's helpers)
- ``startfile``: os.startfile
- ``msgbox``: ctypes.windll.user32.MessageBoxW
- ``registry``: HKCU writes (protocol handlers, autostart, any winreg write)
- ``console``: main.py's respawn into a dedicated console, judged as Windows
  would judge it
- ``resolver``: a name lookup (forward or reverse) through the machine's
  resolver; numeric addresses are still parsed

config.py is redirected into the test's tmp_path, the log goes to a per-run
temporary folder, and a test that leaves a new file in the checkout fails.
"""

import ctypes
import ipaddress
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import types

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

# logger.py picks its folder on first import, which happens while test modules
# are collected; LOCALAPPDATA must already point away from the real profile
# (Windows) and from the checkout (its fallback elsewhere).
_RUN_DIR = tempfile.mkdtemp(prefix="erp-tests-")
os.environ["LOCALAPPDATA"] = _RUN_DIR

_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")
_KINDS = {"subprocess", "startfile", "msgbox", "registry", "console", "resolver"}


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "allow_side_effects(*kinds): let the test use real "
        + ", ".join(sorted(_KINDS))
        + " effects",
    )


def pytest_unconfigure(config):
    for handler in logging.getLogger("erp").handlers:
        handler.close()
    shutil.rmtree(_RUN_DIR, ignore_errors=True)


class UnexpectedSideEffect(BaseException):
    """Raised in place of a real effect. A BaseException, so the app's own
    ``except Exception`` handlers can't swallow it."""


def _fake_winreg(blocked):
    """Stands in for winreg on Windows: no write reaches the real registry
    and every read finds nothing, so results don't depend on the machine."""
    module = types.ModuleType("winreg")
    module.HKEY_CURRENT_USER, module.HKEY_CLASSES_ROOT, module.HKEY_LOCAL_MACHINE = 1, 2, 3
    module.REG_SZ, module.KEY_READ, module.KEY_SET_VALUE = 1, 0x20019, 0x0002
    module.KEY_WRITE, module.KEY_ALL_ACCESS, module.KEY_CREATE_SUB_KEY = 0x20006, 0xF003F, 0x0004

    def missing(*_args, **_kwargs):
        raise FileNotFoundError(2, "faked by tests/conftest.py")

    def open_key(_root, _subkey, _reserved=0, access=0x20019):
        if access & 0x0006:  # KEY_SET_VALUE | KEY_CREATE_SUB_KEY
            blocked("registry", "winreg.OpenKey for writing")
        missing()

    def write(name):
        return lambda *_a, **_kw: blocked("registry", f"winreg.{name}")

    for name in ("CreateKey", "CreateKeyEx", "SetValue", "SetValueEx"):
        setattr(module, name, write(name))
    for name in ("DeleteKey", "DeleteKeyEx", "DeleteValue"):
        setattr(module, name, write(name))
    module.OpenKey = module.OpenKeyEx = open_key
    module.QueryValue = module.QueryValueEx = module.EnumKey = module.EnumValue = missing
    return module


@pytest.fixture(autouse=True)
def _no_real_side_effects(request, monkeypatch, tmp_path):
    marker = request.node.get_closest_marker("allow_side_effects")
    allowed = set(marker.args) if marker else set()
    unknown = allowed - _KINDS
    if unknown:
        pytest.fail(f"unknown side-effect kind(s): {sorted(unknown)}")
    seen = []

    def blocked(kind, what):
        seen.append(f"{kind}: {what}")
        raise UnexpectedSideEffect(f"{what} — fake it or mark the test allow_side_effects")

    def guard(kind, what):
        return lambda *_a, **_kw: blocked(kind, what)

    # Tests must exercise the guards, not the headless switch that skips them.
    monkeypatch.delenv("ETERNALRP_HEADLESS", raising=False)
    monkeypatch.delenv("ETERNALRP_OWN_CONSOLE", raising=False)
    # Loopback test servers must not be reached through a proxy: neither one
    # from the environment nor the system's (urllib falls back to macOS's and
    # Windows' own proxy settings when no proxy variable is set, so NO_PROXY
    # must say "bypass everything" rather than be empty).
    for name in _PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))

    if "resolver" not in allowed:

        def numeric(host) -> bool:
            if host is None:
                return True
            if isinstance(host, bytes):
                host = host.decode("ascii", "replace")
            try:
                ipaddress.ip_address(str(host).strip("[]").split("%")[0])
                return True
            except ValueError:
                return False

        real_getaddrinfo = socket.getaddrinfo

        def getaddrinfo(host, *args, **kwargs):
            if not numeric(host):
                blocked("resolver", f"socket.getaddrinfo({host!r})")
            return real_getaddrinfo(host, *args, **kwargs)

        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        for name in ("gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getfqdn"):
            monkeypatch.setattr(socket, name, guard("resolver", f"socket.{name}"))
    if "subprocess" not in allowed:
        monkeypatch.setattr(subprocess, "Popen", guard("subprocess", "subprocess.Popen"))
        monkeypatch.setattr(subprocess, "run", guard("subprocess", "subprocess.run"))
    if "startfile" not in allowed:
        monkeypatch.setattr(os, "startfile", guard("startfile", "os.startfile"), raising=False)
    if "msgbox" not in allowed:
        user32 = getattr(getattr(ctypes, "windll", None), "user32", None)
        if user32 is not None:
            monkeypatch.setattr(user32, "MessageBoxW", guard("msgbox", "MessageBoxW"))
        else:
            # Off Windows only MessageBoxW exists; anything else raises
            # AttributeError, as a missing ctypes.windll did.
            fake = types.SimpleNamespace(
                user32=types.SimpleNamespace(MessageBoxW=guard("msgbox", "MessageBoxW"))
            )
            monkeypatch.setattr(ctypes, "windll", fake, raising=False)
    if "registry" not in allowed:
        utils = sys.modules.get("utils")
        if utils is not None:
            for name in ("_register_protocol", "set_autostart", "unregister_protocols"):
                monkeypatch.setattr(utils, name, guard("registry", f"utils.{name}"))
        if sys.platform == "win32":
            monkeypatch.setitem(sys.modules, "winreg", _fake_winreg(blocked))

    main = sys.modules.get("main")
    if main is not None and "console" not in allowed:
        real = main._should_spawn_new_console

        def should_spawn(args):
            if real(args, os_name="nt"):
                blocked("console", "main.py respawning itself in a new console")
            return False

        monkeypatch.setattr(main, "_should_spawn_new_console", should_spawn)

    cfg = str(tmp_path / "config.py")
    import app_info

    monkeypatch.setattr(app_info, "config_path", lambda: cfg)
    for name in ("utils", "setup_gui"):
        module = sys.modules.get(name)
        if module is not None and hasattr(module, "config_path"):
            monkeypatch.setattr(module, "config_path", lambda: cfg)

    logger = sys.modules.get("logger")
    if logger is not None and not os.path.abspath(logger.get_log_path()).startswith(_RUN_DIR):
        pytest.fail(f"the app log is outside the test run's folder: {logger.get_log_path()}")

    before = set(os.listdir(REPO))
    yield
    created = sorted(set(os.listdir(REPO)) - before)
    problems = seen + [f"created in the checkout: {name}" for name in created]
    if problems:
        pytest.fail("Real side effects:\n" + "\n".join(problems), pytrace=False)
