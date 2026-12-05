# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""
EternalRichPresence — Discord Rich Presence bridge for Apple Music and Spotify.

Host mode broadcasts your current track with live cover art and a Listen Along
invite via a system tray app. Listener mode handles eternalrp:// URIs to sync
playback on the receiving end.
"""

import atexit
import ctypes
import os
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import webbrowser

# --noconsole builds set stdout/stderr to None; redirect to devnull so prints
# don't crash the process.
_HAS_CONSOLE = sys.stdout is not None
# UTF-8: the locale codec raised UnicodeEncodeError on non-Latin paths.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

_app_dir = (
    os.path.dirname(os.path.abspath(sys.executable))
    if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
if _app_dir and _app_dir not in sys.path:
    sys.path.insert(0, _app_dir)

from typing import TYPE_CHECKING

from app_info import (
    APP_AUTHOR,
    APP_NAME,
    APP_REPO_URL,
    APP_SUPPORT_EMAIL,
    APP_VERSION,
    APP_VERSION_DISPLAY,
    DEFAULT_ASSET_KEY,
    DEFAULT_SPOTIFY_REDIRECT_URI,
    EMBEDDED_CLIENT_ID,
    PLACEHOLDER_CLIENT_ID,
    is_valid_client_id,
)
from logger import get_log_path, get_logger, safe_error

if TYPE_CHECKING:
    from PIL import Image

log = get_logger("erp.main")

# Bundled by build.ps1 as the "assets" folder; resource_path finds it in
# _MEIPASS when frozen and in the repo when run from source.
_TRAY_ICON = os.path.join("assets", "tray.png")
_OWN_CONSOLE_ENV = "ETERNALRP_OWN_CONSOLE"
_HEADLESS_ENV = "ETERNALRP_HEADLESS"
POLL_INTERVAL_SEC = 5
IDLE_POLL_INTERVAL_SEC = 20
_IDLE_POLLS_BEFORE_BACKOFF = 24  # ≈2 minutes at the base cadence

_USAGE = f"""{APP_NAME} — Discord Rich Presence for Apple Music & Spotify

Usage: EternalRichPresence [option | eternalrp:// link]

Options:
  --setup            Open the settings window
  --open-config      Open config.py in Notepad
  --open-log         Open the log file
  --print-paths      Print app/config/log paths
  --clear            Force-clear any stuck Discord presence
  --register-uri     Register the Listen Along link handlers
  --unregister-uri   Remove the Listen Along link handlers
  --version          Print the app version
  --help             Show this help

Run with no arguments to start the tray app.

Testing aid: ETERNALRP_HEADLESS=1 turns off message boxes (their text goes
to the log), the move into a console window, registry writes and the Listen
Along browser fallback. Spotify sign-in and the tray's Help item can still
open a browser."""

_KNOWN_FLAGS = {
    "--setup",
    "--open-config",
    "--open-log",
    "--print-paths",
    "--clear",
    "--register-uri",
    "--unregister-uri",
    "--version",
    "--help",
    "-h",
}

_single_instance_mutex = None


def _acquire_single_instance() -> bool:
    """Hold a named mutex so a double-launched exe (a common reflex when the
    tray icon isn't noticed) doesn't spawn two tray icons and two RPC
    connections fighting over the same presence."""
    global _single_instance_mutex
    try:
        from ctypes import wintypes

        # use_last_error: ctypes captures GetLastError right after the call.
        # Calling kernel32.GetLastError() separately can read a value that
        # the interpreter already overwrote, letting a second instance start.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.CreateMutexW(None, False, f"{APP_NAME}.SingleInstance")
        last_error = ctypes.get_last_error()
        if not handle:
            return True  # can't tell — don't block startup over it
        if last_error == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        _single_instance_mutex = handle  # keep the mutex alive for the process
        return True
    except Exception as e:
        log.debug("Single-instance check unavailable: %s", safe_error(e))
        return True


def _release_single_instance() -> None:
    """Drop the mutex early, so a restarted copy isn't turned away as a
    duplicate while this process finishes exiting."""
    global _single_instance_mutex
    handle, _single_instance_mutex = _single_instance_mutex, None
    if not handle:
        return
    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle(handle)
    except Exception as e:
        log.debug("Releasing the single-instance mutex failed: %s", safe_error(e))


def _next_poll_interval(state: str, idle_polls: int) -> int:
    """Poll cadence: back off after a stretch of idle (every idle poll spins
    up a WinRT fetch and possibly a Spotify API call — the 'negligible idle
    CPU' bar), snap back the moment anything plays or pauses."""
    if state == "idle" and idle_polls >= _IDLE_POLLS_BEFORE_BACKOFF:
        return IDLE_POLL_INTERVAL_SEC
    return POLL_INTERVAL_SEC


def _read_config():
    """One snapshot of config.py from the core reader (utils), which parses
    the file and never imports or executes it.

    Each operation (startup, a tray toggle, a link launch, --clear) takes all
    its settings from one snapshot, so an edit made part-way through can't
    mix two versions of the file. A damaged file yields the values that
    could be recovered, with unreadable privacy settings reading as off."""
    from utils import read_config_values

    return read_config_values(_config_path())


def _damaged_config_message(values) -> str:
    """Warning for a config.py that didn't load cleanly: setting names only,
    never values (those can be secrets)."""
    names = ", ".join(getattr(values, "unreadable", ())) or "none (other lines were damaged)"
    reason = getattr(values, "error", "") or "unknown error"
    return (
        f"config.py didn't load cleanly ({reason}), so some settings couldn't be read: "
        f"{names}.\n\n"
        "EternalRichPresence is running with the settings it could read; privacy "
        "options it couldn't read are off. Open Dev > Open Setup to check them "
        "and save a clean file (the old one is kept as a .bak copy)."
    )


def _create_default_config() -> None:
    """Write a starter config.py next to the exe/script if one doesn't exist."""
    cfg_path = _config_path()
    if os.path.isfile(cfg_path):
        return
    try:
        from utils import render_config, write_config_file

        cid = EMBEDDED_CLIENT_ID or PLACEHOLDER_CLIENT_ID
        write_config_file(render_config(client_id=cid), cfg_path)
        log.info("Created default config.py at %s", cfg_path)
    except Exception as e:
        log.error("Failed to create config.py: %s", safe_error(e))


def _enable_dpi_awareness() -> None:
    """Opt into system DPI awareness before the first window exists, so
    Windows stops bitmap-stretching the setup window and message boxes
    (blurry at 125% scaling and above). System-aware rather than
    per-monitor, because Tk 8.6 doesn't handle WM_DPICHANGED; IDLE does the
    same. Harmless if a manifest already set it."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # PROCESS_SYSTEM_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception as e:
            log.debug("DPI awareness unavailable: %s", safe_error(e))


def _log_safe(text: object) -> str:
    """``text`` as a single log line. Control characters and Unicode line or
    paragraph separators are escaped, so outside text (track metadata, link
    contents, exception messages) can't forge extra log entries."""
    return "".join(
        c.encode("unicode_escape").decode("ascii")
        if unicodedata.category(c) in ("Cc", "Zl", "Zp")
        else c
        for c in str(text)
    )


_LOG_TITLE_MAX = 80


def _log_title(text: str) -> str:
    """Track text for the log: one escaped line of at most 80 characters.
    The title (and artist) is the only part of a join link that is ever
    logged; never the link, its other query values or a join secret."""
    text = _log_safe(text)
    return text if len(text) <= _LOG_TITLE_MAX else text[: _LOG_TITLE_MAX - 1] + "…"


def _headless() -> bool:
    """ETERNALRP_HEADLESS=1, a testing aid for running main.py as a real
    process: message boxes are only logged, nothing respawns in a console,
    the registry is never written and a Listen Along link opens no browser
    (Spotify sign-in and the tray's Help item still can)."""
    return os.environ.get(_HEADLESS_ENV) == "1"


def _registry_writes_allowed(what: str) -> bool:
    if _headless():
        log.info("Headless: skipped %s", what)
        return False
    return True


def _msgbox(
    text: str, title: str = APP_NAME, info: bool = False, log_text: str | None = None
) -> None:
    """Show a native Windows message box (works even with --noconsole).

    The text is logged too, escaped to one line; ``log_text`` replaces it in
    the log when the dialog shows data that shouldn't be written to disk."""
    logged = _log_safe(text if log_text is None else log_text)
    if info:
        log.info("MSGBOX: %s", logged)
    else:
        log.error("MSGBOX: %s", logged)
    if _headless():
        return
    try:
        MB_SETFOREGROUND = 0x00010000
        MB_TASKMODAL = 0x00002000
        flags = (0x40 if info else 0x10) | MB_SETFOREGROUND | MB_TASKMODAL
        ctypes.windll.user32.MessageBoxW(0, text, title, flags)
    except Exception as e:
        log.warning("MessageBox failed: %s", safe_error(e))


def _icon_path() -> str | None:
    """Resolve the tray icon image, checking PyInstaller bundle first."""
    from utils import resource_path

    return resource_path(_TRAY_ICON)


def _load_tray_icon(path: str | None = None) -> "Image.Image":
    """The tray image, or a generated stand-in if the file is missing or bad.

    convert() forces the decode here: Image.open is lazy, so a truncated PNG
    used to pass this check and then fail inside pystray, killing the tray."""
    from PIL import Image

    path = path or _icon_path()
    if path:
        try:
            with Image.open(path) as img:
                return img.convert("RGBA")
        except Exception as e:
            log.warning("Could not load tray icon from %s: %s", path, safe_error(e))
    else:
        log.warning("Tray icon %s not found; using a generated icon", _TRAY_ICON)
    return _fallback_tray_image()


def _fallback_tray_image() -> "Image.Image":
    from PIL import Image

    return Image.new("RGBA", (64, 64), (233, 69, 96, 255))


# How long to keep retrying the notification-area icon before giving up:
# 30 x 2 s covers Explorer coming up late at sign-in (autostart).
_TRAY_CONFIRM_ATTEMPTS = 30
_TRAY_CONFIRM_INTERVAL_SEC = 2.0


def _native_tray_icon_present(icon) -> bool:
    """Whether the shell really has our notification-area icon.

    pystray 0.19.5 ignores Shell_NotifyIconW's result for NIM_ADD and marks
    the icon visible anyway. NIM_MODIFY fails for an icon the shell doesn't
    have, so it doubles as an existence check. Anything that stops the check
    itself (another backend, changed pystray internals) counts as present:
    the check must never turn a working tray into a startup failure."""
    if os.name != "nt":
        return True
    try:
        from pystray._util import win32

        data = win32.NOTIFYICONDATAW(
            cbSize=ctypes.sizeof(win32.NOTIFYICONDATAW),
            hWnd=icon._hwnd,
            hID=id(icon),
            uFlags=win32.NIF_TIP,
            szTip=_fit_tooltip(icon.title),
        )
        return bool(win32.Shell_NotifyIcon(win32.NIM_MODIFY, data))
    except Exception as e:
        log.debug("Tray icon check unavailable: %s", type(e).__name__)
        return True


def _confirm_tray_icon(is_present, re_add, stop_event: threading.Event) -> bool:
    """Wait for the native icon to exist, re-adding it between checks.

    NIM_ADD fails while Explorer is still starting and can time out on a busy
    system, so a single failed check isn't fatal. Returns False only if the
    icon never appeared; quitting during the wait isn't a startup failure."""
    for _ in range(_TRAY_CONFIRM_ATTEMPTS):
        if is_present():
            return True
        if stop_event.wait(_TRAY_CONFIRM_INTERVAL_SEC):
            return True
        try:
            re_add()
        except Exception as e:
            log.debug("Tray icon re-add failed: %s", type(e).__name__)
    return is_present()


# pystray 0.19.5 runs setup on a non-daemon thread that first waits on a
# private queue which only _mark_ready() feeds (_base.py, _start_setup). When
# run() fails before that, as with CreateWindowEx failing in the Windows
# backend (_win32.py, _run), nothing feeds it: the thread waits forever and
# the process never exits, keeping the single-instance mutex.
_TRAY_SETUP_JOIN_SEC = 5.0
_force_exit = False  # set when a non-daemon thread can't be ended


def _release_tray_setup_thread(icon) -> None:
    """Let pystray's setup thread finish after the tray has stopped.

    Feeding the readiness queue once more is harmless when the thread
    already took its item; _tray_setup returns at once because shutdown has
    begun. A thread that still doesn't end makes the process exit hard."""
    global _force_exit
    thread = getattr(icon, "_setup_thread", None)
    if thread is None or not thread.is_alive():
        return
    ready = getattr(icon, "_Icon__queue", None)  # pystray's name-mangled self.__queue
    if ready is not None:
        ready.put(True)
    thread.join(_TRAY_SETUP_JOIN_SEC)
    if thread.is_alive():
        log.warning("The tray's setup thread didn't finish; the process will exit hard")
        _force_exit = True


def _exit_process(code: int) -> None:
    """Exit with ``code``. os._exit when a non-daemon thread would otherwise
    keep the process (and its single-instance mutex) alive."""
    if _force_exit:
        for handler in log.parent.handlers:  # the "erp" logger's file handler
            handler.flush()
        os._exit(code)
    else:
        sys.exit(code)


def _clean_text(text: str) -> str:
    """Replace control characters (newline, tab, ...) from track metadata
    with spaces, so a title can't break the tooltip or menu layout."""
    return "".join(" " if unicodedata.category(c) == "Cc" else c for c in str(text))


def _fit_tooltip(text: str, limit: int = 127) -> str:
    """Trim the tray tooltip to ``limit`` UTF-16 code units.

    pystray copies it into NOTIFYICONDATAW.szTip, a fixed WCHAR[128]. Slicing
    by code points let titles with emoji (two units each) overflow it, and
    the resulting ValueError failed every tooltip update for that track."""
    if len(text.encode("utf-16-le")) // 2 <= limit:
        return text
    out, units = [], 1  # one unit reserved for the ellipsis
    for ch in text:
        n = 2 if ord(ch) > 0xFFFF else 1
        if units + n > limit:
            break
        out.append(ch)
        units += n
    return "".join(out) + "…"


def _menu_text(text: str, limit: int = 64) -> str:
    """Make provider/track text safe as a Win32 menu label: no control
    characters, a bounded width, and '&' doubled so it isn't swallowed as a
    keyboard mnemonic ("Simon & Garfunkel" showed as "Simon  Garfunkel")."""
    text = _clean_text(text)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text.replace("&", "&&")


def _open_apple_music_search(track_name: str, artist_name: str) -> bool:
    search_query = f"{track_name} {artist_name}".strip()
    if not search_query or search_query == "Unknown Track":
        return False

    search_url = "https://music.apple.com/search?term=" + urllib.parse.quote(search_query, safe="")
    if _headless():
        log.info("Headless: skipped opening an Apple Music search")
        return True
    try:
        opened = webbrowser.open(search_url)
        # Fixed messages: the URL carries the track from a join link.
        if opened:
            log.info("Opened an Apple Music search")
        else:
            log.warning("The browser declined the Apple Music search")
        return bool(opened)
    except Exception as e:
        log.warning("Could not open the browser for an Apple Music search (%s)", type(e).__name__)
        return False


def _restart_env() -> dict:
    """Environment for relaunching ourselves.

    A one-file PyInstaller child that inherits the parent's environment
    reuses the parent's _MEIPASS extraction folder, which the parent deletes
    as it exits, so the restarted app crashed on startup. The reset flag
    (PyInstaller 6.9+) makes the child unpack its own copy; _MEIPASS2 is the
    variable older bootloaders used."""
    env = os.environ.copy()
    if getattr(sys, "frozen", False):
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        env.pop("_MEIPASS2", None)
    return env


def _restart_self() -> None:
    if getattr(sys, "frozen", False):
        args = [sys.executable]
    else:
        args = [sys.executable, os.path.abspath(__file__)]
    try:
        subprocess.Popen(args, env=_restart_env(), close_fds=True)
    except OSError as e:
        log.error("Restart failed: %s", safe_error(e))
        _msgbox(f"{APP_NAME} couldn't restart itself. Please launch it again.")


def _config_path() -> str:
    from app_info import config_path

    return config_path()


def _copy_to_clipboard(text: str) -> bool:
    """Copy ``text`` to the Windows clipboard via clip.exe.

    clip.exe reads console-encoding bytes unless the stream starts with a
    UTF-16 BOM; piping UTF-8 pasted non-ASCII paths/links as mojibake."""
    try:
        subprocess.run(
            ["clip"],
            input=text.encode("utf-16"),
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        return True
    except Exception as e:
        log.warning("Clipboard copy failed: %s", safe_error(e))
        return False


def _open_path(path: str) -> None:
    os.startfile(path)


def _open_in_editor(path: str) -> None:
    """Open a text file for editing. os.startfile on config.py *runs* it
    wherever Python owns the .py association (and asks "how do you want to
    open this file?" elsewhere), so use Notepad, as the app's own messages
    tell users to; the shell's "edit" verb is the fallback."""
    try:
        subprocess.Popen(["notepad.exe", path])
    except OSError:
        os.startfile(path, "edit")


def _say(text: str) -> None:
    """CLI output. The release exe is windowed, so print() goes nowhere;
    without a console the text is shown in a message box instead."""
    print(text)
    if not _HAS_CONSOLE:
        _msgbox(text, info=True)


def _print_debug_paths() -> None:
    _say(f"app_dir={_app_dir}\nconfig={_config_path()}\nlog={get_log_path()}")


def _should_spawn_new_console(args: list[str], os_name: str = os.name) -> bool:
    """When launched from `python main.py`, move into a dedicated console window.

    ``os_name`` lets the test guard ask what Windows would decide."""
    if os_name != "nt" or getattr(sys, "frozen", False):
        return False
    if os.environ.get(_OWN_CONSOLE_ENV) == "1" or _headless():
        return False
    return not args


def _spawn_in_new_console(args: list[str]) -> int:
    env = os.environ.copy()
    env[_OWN_CONSOLE_ENV] = "1"
    subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), *args],
        cwd=_app_dir,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010),
        close_fds=False,
    )
    return 0


def _configured_client_id(values=None) -> str:
    """CLIENT_ID from a config snapshot (read now if not given), normalized,
    or "" when missing, still the placeholder, or not a Discord id."""
    values = _read_config() if values is None else values
    cid = str(values.get("CLIENT_ID") or "").strip()
    return cid if is_valid_client_id(cid) else ""


def _register_link_handlers(cid: str, silent: bool = True) -> bool:
    """Point eternalrp:// and, for a valid ``cid``, discord-<cid>:// at this
    copy of the app (HKCU only). Returns whether every write succeeded.

    Only host mode (once, with its final client id), --register-uri and the
    tray's Repair item call this; information and maintenance flags must
    never touch the registry. Host mode doing it on every start also heals
    the handlers after the exe is moved. ``cid`` must already be validated,
    because it becomes part of a registry key path."""
    if not _registry_writes_allowed("registering the Listen Along links"):
        return False
    try:
        from utils import register_discord_launch, register_uri_scheme

        ok = register_uri_scheme(silent=silent)
        if ok:
            log.info("eternalrp:// protocol registered successfully")
        else:
            log.warning("eternalrp:// registration failed for the current Windows user")
        if cid:
            if register_discord_launch(cid, silent=silent):
                log.info("discord-%s:// protocol registered successfully", cid)
            else:
                log.warning("discord-%s:// registration failed", cid)
                ok = False
        return ok
    except Exception as e:
        log.warning("Listen Along link registration error: %s", type(e).__name__)
        return False


def _build_spotify_provider(values=None, interactive: bool = True):
    """Construct a SpotifyProvider from a config snapshot (read now if not
    given), or None if Spotify isn't configured.

    Shared by host mode and listener mode so the Spotify bootstrap (creds,
    redirect default, provider construction) lives in exactly one place.
    ``interactive=False`` never starts a browser sign-in.
    """
    values = _read_config() if values is None else values
    client_id = str(values.get("SPOTIFY_CLIENT_ID") or "").strip()
    secret = str(values.get("SPOTIFY_CLIENT_SECRET") or "").strip()
    if not (client_id and secret):
        return None
    redirect = str(values.get("SPOTIFY_REDIRECT_URI") or "").strip()
    from providers.spotify import SpotifyProvider

    return SpotifyProvider(
        client_id, secret, redirect or DEFAULT_SPOTIFY_REDIRECT_URI, interactive=interactive
    )


def run_listener_mode(uri: str, spotify_provider=None) -> int:
    """
    Parse an eternalrp:// URI and attempt to start playback on the listener's
    device. Tries Spotify first (if configured), then opens an Apple Music search.

    ``spotify_provider`` lets host mode pass its existing provider in, so an
    in-process ACTIVITY_JOIN doesn't build a second client racing the first
    over the shared token cache.
    """
    from utils import parse_join_secret

    parsed, error = parse_join_secret(uri)
    if error:
        log.info("Listen Along link ignored: %s", _log_safe(error)[:40])  # a reason code
        _msgbox(
            "This Listen Along link is invalid or incomplete.\n\n"
            "Ask your friend to copy a fresh link and try again.",
            "Listen Along",
            info=True,
        )
        return 1

    track_name = parsed["track"]
    artist_name = parsed["artist"]
    position_sec = parsed["position_sec"]

    display = f"{track_name} by {artist_name}" if artist_name else track_name
    # The title comes from a link anyone can craft: escaped and capped.
    log.info("[SYNC] Attempting to join '%s' at %ds", _log_title(display), position_sec)

    position_ms = position_sec * 1000

    try:
        # A link launch never starts a browser sign-in: the user clicked a
        # friend's link, not "connect Spotify". Host mode signs in.
        sp = (
            spotify_provider
            if spotify_provider is not None
            else _build_spotify_provider(interactive=False)
        )
        if sp is not None:
            if sp.search_and_play(track_name, artist_name, position_ms=position_ms):
                log.info(
                    "Playback started on Spotify: '%s' at %ds", _log_title(display), position_sec
                )
                return 0
            err = sp.last_error or ""
            # Transient Spotify states (no active device / server error) tell the
            # user to retry Spotify, so don't also open an Apple Music search.
            if err == "no_active_device":
                _msgbox(
                    "Spotify is open but idle.\n\n"
                    "Please press Play on any song in your Spotify\n"
                    "app first, then try Listen Along again.",
                    "Listen Along — No Active Device",
                    info=True,
                )
                return 1
            elif err == "server_error":
                _msgbox(
                    "Spotify's servers are temporarily unavailable.\nPlease try again in a moment.",
                    "Listen Along — Spotify Error",
                    info=True,
                )
                return 1
            elif err == "premium_required":
                _msgbox(
                    "Listen Along requires a Spotify Premium account\n"
                    "to control playback remotely.\n\n"
                    "Falling back to Apple Music search.",
                    "Listen Along — Premium Required",
                    info=True,
                )
            elif err == "no_match":
                _msgbox(
                    "We couldn't find the exact Spotify track for this invite.\n\n"
                    "Opening an Apple Music search instead.",
                    "Listen Along — Track Not Found",
                    info=True,
                )
            elif err == "init_failed":
                _msgbox(
                    "Spotify isn't ready on this device yet.\n\n"
                    "Opening an Apple Music search instead.",
                    "Listen Along — Spotify Setup Needed",
                    info=True,
                )
            else:
                log.debug("Spotify join failed (reason: %s)", _log_safe(err)[:40])
            log.debug("Spotify search_and_play returned False, falling back to Apple Music")
    except Exception as e:
        # Type only: Spotify errors can quote the search URL, i.e. the track.
        log.warning("Spotify sync unavailable (%s); falling back to Apple Music", type(e).__name__)

    if _open_apple_music_search(track_name, artist_name):
        return 0

    _msgbox(
        f"We couldn't start playback automatically.\n\nSearch for this track manually:\n{display}",
        "Listen Along",
        info=True,
        log_text="Listen Along: couldn't start playback automatically",
    )
    return 1


def run_host_mode() -> int:
    """
    Poll music providers, update Discord Rich Presence, and sit in the system
    tray until the user exits.
    """
    log.info("Starting host mode")

    if not _acquire_single_instance():
        log.info("Another instance is already running; exiting")
        _msgbox(
            f"{APP_NAME} is already running.\n\n"
            "Look for its icon in the system tray (check the overflow area).",
            info=True,
        )
        return 0

    try:
        from utils import is_autostart_enabled, set_autostart

        # Same self-heal as the protocol handlers: after the exe is moved or
        # renamed, the Run entry still pointed at the old path and sign-in
        # silently started nothing. Only an existing entry is rewritten.
        if is_autostart_enabled() and _registry_writes_allowed("refreshing autostart"):
            set_autostart(True)
    except Exception as e:
        log.debug("Autostart refresh skipped: %s", safe_error(e))

    setup_completed = False
    cfg_path = _config_path()

    # Zero-config first run: if we ship an embedded Client ID and no config
    # exists yet, write one so the setup GUI can be skipped.
    if EMBEDDED_CLIENT_ID and not os.path.isfile(cfg_path):
        _create_default_config()
        log.info("Created config with embedded Discord Client ID")

    # Resolve and validate CLIENT_ID on a live path: a missing config, or one
    # still holding the placeholder, must trigger the setup GUI. (Previously this
    # check was unreachable, so a placeholder config silently failed to connect.)
    # An unquoted, garbage or syntactically broken CLIENT_ID (a plausible
    # Notepad edit) routes into the setup GUI, which rewrites the file, rather
    # than crashing every launch or failing silently in pypresence.
    # Every setting this run uses comes from this one snapshot (re-read only
    # after Setup rewrites the file).
    cfg = _read_config()
    CLIENT_ID = _configured_client_id(cfg)

    if not CLIENT_ID:
        log.info("Config missing or incomplete — launching setup GUI")
        try:
            from setup_gui import run_setup_gui

            if not run_setup_gui():
                log.info("Setup cancelled by user")
                return 1
            setup_completed = True
            cfg = _read_config()
            CLIENT_ID = _configured_client_id(cfg)
            if not CLIENT_ID:
                _msgbox("Discord Client ID is still not set. Please try again.")
                return 1
        except Exception as e:
            log.error("Setup GUI failed: %s", safe_error(e))
            _create_default_config()
            _msgbox(
                "Could not open the setup window.\n\n"
                "A config.py has been created next to the app.\n"
                "Open it in Notepad, paste your Discord CLIENT_ID, "
                "save, and launch again."
            )
            return 1

    if getattr(cfg, "recovered", False):
        _msgbox(_damaged_config_message(cfg), "Settings Need Attention", info=True)

    # Tray toggles flip these and write them through the core writer. A
    # privacy setting is on only if it was read as a real True.
    settings = {
        "COVER_ART_UPLOAD": cfg["COVER_ART_UPLOAD"] is True,
        "AUTO_ACCEPT_JOIN_REQUESTS": cfg["AUTO_ACCEPT_JOIN_REQUESTS"] is True,
    }

    _register_link_handlers(CLIENT_ID)

    from manager import ProviderManager

    provider_list = []
    spotify_provider = None

    try:
        spotify_provider = _build_spotify_provider(cfg)
        if spotify_provider is not None:
            provider_list.append(spotify_provider)
            log.info("Spotify provider loaded")
    except Exception as e:
        log.warning("Spotify provider not loaded: %s", safe_error(e, trace=True))

    try:
        from providers.apple_music import AppleMusicProvider

        provider_list.append(AppleMusicProvider())
        log.info("Apple Music provider loaded")
    except Exception as e:
        log.warning("Apple Music provider not loaded: %s", safe_error(e, trace=True))

    if not provider_list:
        _msgbox(
            "EternalRichPresence couldn't start either music provider.\n\n"
            "Open the setup window or reinstall the app and try again."
        )
        return 1

    mgr = ProviderManager(provider_list)

    from presence import DiscordConnectionError, DiscordPresence

    dp = DiscordPresence(
        CLIENT_ID,
        asset_key=str(cfg["ASSET_KEY"] or DEFAULT_ASSET_KEY).strip() or DEFAULT_ASSET_KEY,
        cover_upload=settings["COVER_ART_UPLOAD"],
    )

    def _cleanup():
        dp.disconnect()

    atexit.register(_cleanup)

    evt_listener = None
    try:
        from discord_events import DiscordEventListener

        def _on_join_event(secret: str):
            # Never the secret itself, at any level.
            log.info("Join received from Discord; starting Listen Along")
            threading.Thread(
                target=run_listener_mode,
                args=(secret,),
                kwargs={"spotify_provider": spotify_provider},
                daemon=True,
            ).start()

        evt_listener = DiscordEventListener(
            CLIENT_ID,
            _on_join_event,
            auto_accept=settings["AUTO_ACCEPT_JOIN_REQUESTS"],
        )
        evt_listener.start()
        log.info("Discord event listener started")
    except Exception as e:
        log.warning("Discord event listener failed to start: %s", safe_error(e))

    stop_event = threading.Event()
    paused = threading.Event()
    restart_requested = threading.Event()
    tray_failed = threading.Event()
    setup_lock = threading.Lock()
    tray = None

    def _refresh_tray_title(current_track=None):
        if tray is None:
            return
        if paused.is_set():
            tip = f"{APP_NAME} | Paused"
        elif current_track:
            src = mgr.active_provider.name if mgr.active_provider else "Music"
            track = _clean_text(f"{current_track.title} — {current_track.artist}")
            tip = f"{APP_NAME} | {src}\n{track}"
        elif mgr.state == "paused":
            tip = f"{APP_NAME} | Playback paused"
        elif mgr.state == "error":
            tip = f"{APP_NAME} | {mgr.status_detail}"
        else:
            tip = f"{APP_NAME} | Idle"
        tray.title = _fit_tooltip(tip)

    def _poll_loop():
        idle_polls = 0
        last_error = None
        while not stop_event.is_set():
            if not paused.is_set():
                try:
                    if not dp.is_connected:
                        try:
                            dp.connect()
                            log.info("Connected to Discord RPC")
                        except Exception as e:
                            log.debug("Discord RPC connect retry failed: %s", safe_error(e))

                    t = mgr.get_now_playing()
                    if dp.is_connected:
                        if t is None:
                            dp.clear()
                        else:
                            name = mgr.active_provider.name if mgr.active_provider else ""
                            dp.update(t, name)
                            if paused.is_set():
                                # Pause raced the in-flight update; undo it so
                                # the presence doesn't stay stuck visible.
                                dp.clear()
                    _refresh_tray_title(t)
                    last_error = None
                except DiscordConnectionError as e:
                    log.warning("Discord connection dropped, retrying: %s", safe_error(e))
                except Exception as e:
                    # One traceback per distinct error: a persistent failure
                    # used to log one every 5 s (~35 MB a day), rotating the
                    # useful history out of the log within hours.
                    error = safe_error(e)
                    if error != last_error:
                        log.warning("Poll error (will retry): %s", safe_error(e, trace=True))
                    else:
                        log.debug("Poll error repeated: %s", error)
                    last_error = error
            idle_polls = idle_polls + 1 if mgr.state == "idle" else 0
            stop_event.wait(_next_poll_interval(mgr.state, idle_polls))

    poll_thread = threading.Thread(target=_poll_loop, daemon=True)
    poll_thread.start()

    import signal

    def _sigint_handler(_sig, _frame):
        stop_event.set()
        if tray:
            try:
                tray.stop()
            except Exception as e:
                log.debug("Tray stop on SIGINT: %s", safe_error(e))

    signal.signal(signal.SIGINT, _sigint_handler)

    tray_error = None
    try:
        import pystray

        icon_image = _load_tray_icon()

        def _status_label(_item):
            if paused.is_set():
                return "Status: Paused"
            if mgr.state == "error":
                return "Status: Needs attention"
            if mgr.state == "paused":
                return "Status: Playback paused"
            if mgr.state == "playing":
                return "Status: Live"
            return "Status: Waiting for music"

        def _now_playing_label(_item):
            t = dp.current_track
            if paused.is_set():
                return "Paused"
            if mgr.state == "error":
                return _menu_text(mgr.status_detail)
            if mgr.state == "paused":
                return "Playback paused"
            if t is None:
                return "No track playing"
            label = t.title
            if t.artist and t.artist != "Unknown Artist":
                label += f" — {t.artist}"
            return _menu_text(label)

        def _provider_label(_item):
            p = mgr.active_provider
            return f"Source: {p.name}" if p else "Source: —"

        def _discord_status_label(_item):
            return "Discord: Connected" if dp.is_connected else "Discord: Disconnected"

        def _details_label(_item):
            return _menu_text(mgr.status_detail)

        def on_toggle(_icon, _item):
            if paused.is_set():
                paused.clear()
                log.info("Resumed")
            else:
                paused.set()
                dp.clear()
                log.info("Paused")
            _refresh_tray_title()

        def on_reconnect(_icon, _item):
            log.info("Manual reconnect requested")
            try:
                dp.clear()
                dp.disconnect()
                dp.connect()
                # Deliberately does NOT resume a paused session: a user who
                # paused broadcasting for privacy keeps that choice.
                log.info("Reconnected to Discord RPC")
            except Exception as e:
                log.error("Reconnect failed: %s", safe_error(e))
                _msgbox(
                    "Discord couldn't be reached right now.\n\n"
                    "Make sure Discord is open, then try again.",
                    "Reconnect to Discord",
                )

        def on_open_log(_icon, _item):
            log.info("Opening log file: %s", get_log_path())
            try:
                os.startfile(get_log_path())
            except Exception as e:
                log.warning("Could not open log file: %s", safe_error(e))
                _msgbox(f"Log file:\n{get_log_path()}")

        def on_open_setup(_icon, _item):
            # The setup window's Tk loop also pumps the tray's messages, so the
            # menu stays clickable while it is open; a second Open Setup would
            # nest another Tk root inside the first.
            if not setup_lock.acquire(blocking=False):
                log.info("Setup window is already open")
                return
            try:
                from setup_gui import run_setup_gui

                if run_setup_gui():
                    _msgbox(
                        "Your settings were saved.\n\n"
                        "EternalRichPresence will restart now so everything refreshes cleanly.",
                        "Settings Saved",
                        info=True,
                    )
                    # Relaunch only after teardown (see the end of this
                    # function): spawning here raced the still-held
                    # single-instance mutex, so the new copy reported
                    # "already running" and exited, leaving no app at all.
                    restart_requested.set()
                    stop_event.set()
                    _icon.stop()
            except Exception as e:
                log.error("Could not open setup window: %s", safe_error(e, trace=True))
                _msgbox(
                    "The setup window couldn't be opened.\n\n"
                    f"Check the log file for details:\n{get_log_path()}"
                )
            finally:
                setup_lock.release()

        def on_open_config(_icon, _item):
            try:
                if not os.path.isfile(_config_path()):
                    _create_default_config()
                _open_in_editor(_config_path())
            except Exception as e:
                log.error("Could not open config file: %s", safe_error(e, trace=True))
                _msgbox(f"The config file couldn't be opened.\n\nPath:\n{_config_path()}")

        def on_open_app_folder(_icon, _item):
            try:
                _open_path(_app_dir)
            except Exception as e:
                log.error("Could not open app folder: %s", safe_error(e, trace=True))
                _msgbox(f"The app folder couldn't be opened.\n\nPath:\n{_app_dir}")

        def on_repair_listen_along(_icon, _item):
            try:
                if _register_link_handlers(CLIENT_ID, silent=False):
                    _msgbox(
                        "Listen Along links are ready for this Windows account.",
                        "Repair Listen Along",
                        info=True,
                    )
                else:
                    _msgbox(
                        "Some link handlers could not be refreshed.\n\n"
                        "Open Dev > Open Log File for details.",
                        "Repair Listen Along",
                    )
            except Exception as e:
                log.error("Listen Along repair failed: %s", safe_error(e, trace=True))
                _msgbox(
                    "Listen Along repair failed.\n\n"
                    f"Check the log file for details:\n{get_log_path()}"
                )

        def on_copy_log_path(_icon, _item):
            if _copy_to_clipboard(get_log_path()):
                log.debug("Log path copied to clipboard")
            else:
                _msgbox(f"Log path:\n{get_log_path()}")

        def on_unregister_listen_along(_icon, _item):
            try:
                from utils import unregister_protocols

                ok = _registry_writes_allowed("removing the links") and unregister_protocols(
                    CLIENT_ID
                )
                _msgbox(
                    "Listen Along link handlers were removed for this Windows account."
                    if ok
                    else "Some link handlers could not be removed.",
                    "Remove Listen Along Links",
                    info=ok,
                )
            except Exception as e:
                log.error("Unregister failed: %s", safe_error(e, trace=True))

        def _autostart_checked(_item):
            from utils import is_autostart_enabled

            return is_autostart_enabled()

        def on_toggle_autostart(_icon, _item):
            from utils import is_autostart_enabled, set_autostart

            target = not is_autostart_enabled()
            if _registry_writes_allowed("changing autostart") and set_autostart(target):
                log.info("Start with Windows %s", "enabled" if target else "disabled")
            else:
                _msgbox("Couldn't update 'Start with Windows'. Check the log for details.")

        def _toggle_setting(key: str) -> bool | None:
            """Flip a privacy setting. The menu shows ``settings``, so that is
            what the click flips; update_config_values reads the rest of the
            file once, in the same call, and writes it through the core
            writer (which backs up a damaged file first). Returns the new
            value, or None if it couldn't be saved."""
            new_value = not settings[key]
            try:
                from utils import update_config_values

                update_config_values(_config_path(), **{key: new_value})
            except Exception as e:
                log.error("Could not update %s: %s", key, type(e).__name__)
                _msgbox("The setting couldn't be saved. Check the log for details.")
                return None
            settings[key] = new_value
            return new_value

        def _cover_upload_checked(_item):
            return settings["COVER_ART_UPLOAD"]

        def on_toggle_cover_upload(_icon, _item):
            new_value = _toggle_setting("COVER_ART_UPLOAD")
            if new_value is not None:
                dp.set_cover_upload(new_value)
                log.info("Album art %s", "enabled" if new_value else "disabled")

        def _auto_accept_checked(_item):
            return settings["AUTO_ACCEPT_JOIN_REQUESTS"]

        def on_toggle_auto_accept(_icon, _item):
            new_value = _toggle_setting("AUTO_ACCEPT_JOIN_REQUESTS")
            if new_value is not None:
                if evt_listener is not None:
                    evt_listener.set_auto_accept(new_value)
                log.info("Auto-accept join requests %s", "enabled" if new_value else "disabled")

        def on_help(_icon, _item):
            webbrowser.open(APP_REPO_URL)

        def on_print_paths(_icon, _item):
            log.info("App directory: %s", _app_dir)
            log.info("Config path: %s", _config_path())
            log.info("Log path: %s", get_log_path())
            _print_debug_paths()

        def on_about(_icon, _item):
            _msgbox(
                f"{APP_NAME}  v{APP_VERSION_DISPLAY}\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"Created by {APP_AUTHOR}\n\n"
                "Discord Rich Presence bridge for\n"
                "Apple Music and Spotify — with live\n"
                "cover art and Listen Along.\n\n"
                "Official repo:\n"
                "github.com/sidebandstudio/Eternal-Rich-Presence\n\n"
                f"Contact: {APP_SUPPORT_EMAIL}\n\n"
                "© 2026 Ali Younes — licensed under GPL-3.0-or-later.",
                f"About {APP_NAME}",
                info=True,
            )

        def on_exit(icon, _item):
            log.info("Exit requested")
            stop_event.set()
            icon.stop()

        def _build_listen_link():
            """Build the current Listen Along link from dp state."""
            t = dp.current_track
            if t is None:
                return None
            pos = int(t.position_sec) if t.position_sec is not None else 0
            from utils import build_join_secret

            return build_join_secret(t.title, t.artist, pos)

        def on_copy_listen_link(_icon, _item):
            link = _build_listen_link()
            if link is None:
                _msgbox(
                    "No track is currently playing.\nStart playing music first.",
                    "Listen Along",
                    info=True,
                )
                return
            if _copy_to_clipboard(link):
                log.info("Listen Along link copied")
            else:
                _msgbox(f"Listen Along link:\n{link}", info=True, log_text="Showed the link")

        def on_show_join_secret(_icon, _item):
            # On screen only: a join secret never goes into the log.
            link = _build_listen_link()
            if link is None:
                _msgbox("No track is playing, so there is no join secret.", info=True)
                return
            _msgbox(
                f"Current join secret:\n{link}",
                "Join Secret",
                info=True,
                log_text="Showed the current join secret",
            )

        dev_menu = pystray.Menu(
            pystray.MenuItem(_discord_status_label, lambda: None, enabled=False),
            pystray.MenuItem(_details_label, lambda: None, enabled=False),
            pystray.MenuItem(
                lambda _item: f"Log: {os.path.basename(get_log_path())}",
                lambda: None,
                enabled=False,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open Setup", on_open_setup),
            pystray.MenuItem("Open Config File", on_open_config),
            pystray.MenuItem("Open App Folder", on_open_app_folder),
            pystray.MenuItem("Print Paths To Console", on_print_paths),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Show Join Secret", on_show_join_secret),
            pystray.MenuItem("Open Log File", on_open_log),
            pystray.MenuItem("Copy Log Path", on_copy_log_path),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Remove Listen Along Links", on_unregister_listen_along),
        )

        settings_menu = pystray.Menu(
            pystray.MenuItem("Start with Windows", on_toggle_autostart, checked=_autostart_checked),
            pystray.MenuItem(
                "Show Album Art", on_toggle_cover_upload, checked=_cover_upload_checked
            ),
            pystray.MenuItem(
                "Auto-Accept Join Requests", on_toggle_auto_accept, checked=_auto_accept_checked
            ),
        )

        menu = pystray.Menu(
            pystray.MenuItem(f"About {APP_NAME}", on_about),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(_status_label, lambda: None, enabled=False),
            pystray.MenuItem(_now_playing_label, lambda: None, enabled=False),
            pystray.MenuItem(_provider_label, lambda: None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Copy Listen Along Link", on_copy_listen_link),
            pystray.MenuItem("Repair Listen Along", on_repair_listen_along),
            pystray.MenuItem(
                lambda _item: "Resume" if paused.is_set() else "Pause",
                on_toggle,
            ),
            pystray.MenuItem("Reconnect to Discord", on_reconnect),
            pystray.MenuItem("Settings", settings_menu),
            pystray.MenuItem("Help", on_help),
            pystray.MenuItem("Dev", dev_menu),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", on_exit),
        )

        def _tray_setup(icon):
            # Runs on pystray's setup thread. An exception here never reaches
            # the try around tray.run(), and pystray keeps the message loop
            # (and our polling) alive with no icon: an invisible process that
            # holds the single-instance mutex. Every failure therefore ends
            # the loop explicitly so startup falls through to teardown.
            if stop_event.is_set():
                return  # shutting down, or released after run() failed
            try:
                try:
                    icon.visible = True
                except Exception as e:
                    log.warning(
                        "Tray icon image rejected (%s); using the generated icon",
                        type(e).__name__,
                    )
                    icon.icon = _fallback_tray_image()
                    icon.visible = True
                ok = _confirm_tray_icon(
                    lambda: _native_tray_icon_present(icon),
                    getattr(icon, "_show", lambda: None),
                    stop_event,
                )
            except Exception as e:
                log.error("Tray icon could not be shown: %s", safe_error(e, trace=True))
                ok = False
            if not ok:
                tray_failed.set()
                icon.stop()
                return
            log.info("System tray started")
            if setup_completed:
                _msgbox(
                    "Setup is complete.\n\n"
                    "EternalRichPresence is now running in your system tray.\n"
                    "Right-click the tray icon any time for controls or troubleshooting.",
                    "Setup Complete",
                    info=True,
                )

        tray = pystray.Icon(APP_NAME, icon_image, APP_NAME, menu)
        _refresh_tray_title()
        tray.run(setup=_tray_setup)
        if tray_failed.is_set():
            tray_error = "The notification-area icon couldn't be shown."
    except Exception as e:
        log.error("System tray failed: %s", safe_error(e, trace=True))
        tray_error = safe_error(e)

    if tray_error is not None:
        # No tray means no app, with or without a console: the console
        # fallback left a process broadcasting presence, holding the mutex
        # that blocks every relaunch, until someone pressed Ctrl+C.
        _msgbox(f"System tray failed to start:\n{tray_error}\n\n{APP_NAME} will close.")

    # --- teardown ---
    log.info("Shutting down")
    stop_event.set()
    if tray is not None:
        _release_tray_setup_thread(tray)
    if evt_listener:
        evt_listener.stop()
    poll_thread.join(timeout=10)
    atexit.unregister(_cleanup)
    dp.disconnect()

    if restart_requested.is_set():
        _release_single_instance()
        _restart_self()

    return 1 if tray_error is not None else 0


def _clear_presence() -> int:
    """Connect to Discord RPC and forcibly clear any stuck activity."""
    CLIENT_ID = _configured_client_id() or EMBEDDED_CLIENT_ID
    if not CLIENT_ID:
        _msgbox("Set CLIENT_ID in config.py.")
        return 1
    try:
        from pypresence import Presence
    except ImportError:
        _msgbox("pypresence is missing. Reinstall or rebuild the app.")
        return 1

    rpc = Presence(CLIENT_ID)
    try:
        rpc.connect()
        rpc.clear(pid=os.getpid())
        try:
            rpc.clear(pid=0)
        except Exception as e:
            log.debug("clear(pid=0) failed (non-fatal): %s", safe_error(e))
        try:
            rpc.update(state="", details="", pid=os.getpid())
            time.sleep(0.3)
            rpc.clear(pid=os.getpid())
        except Exception as e:
            log.debug("Interim clear failed (non-fatal): %s", safe_error(e))
        log.info("Rich Presence cleared")
    except Exception as e:
        log.error("Could not clear presence: %s", safe_error(e, trace=True))
        _msgbox(f"Could not clear (is Discord running?):\n{safe_error(e)}")
        return 1
    finally:
        try:
            rpc.close()
        except Exception as e:
            log.debug("RPC close: %s", safe_error(e))
    return 0


_BANNER = r"""
  _____ _                        _
 | ____| |_ ___ _ __ _ __   __ _| |
 |  _| | __/ _ \ '__| '_ \ / _` | |
 | |___| ||  __/ |  | | | | (_| | |
 |_____|_| \___|_|  |_| |_|\__,_|_|
  ____  _      _       ____
 |  _ \(_) ___| |__   |  _ \ _ __ ___  ___  ___ _ __   ___ ___
 | |_) | |/ __| '_ \  | |_) | '__/ _ \/ __|/ _ \ '_ \ / __/ _ \
 |  _ <| | (__| | | | |  __/| | |  __/\__ \  __/ | | | (_|  __/
 |_| \_\_|\___|_| |_| |_|   |_|  \___||___/\___|_| |_|\___\___|

       by Ali Younes (@whoisaldo)
       https://github.com/sidebandstudio/Eternal-Rich-Presence
"""


def main() -> int:
    _enable_dpi_awareness()
    if not getattr(sys, "frozen", False):
        print(_BANNER)
    log.info("%s starting (frozen=%s, dir=%s)", APP_NAME, getattr(sys, "frozen", False), _app_dir)
    args = sys.argv[1:]

    if _should_spawn_new_console(args):
        log.info("Re-launching in a dedicated console window")
        return _spawn_in_new_console(args)

    if args and _is_link_arg(args[0]):
        return _run_link(args)

    if "--version" in args:
        _say(f"{APP_NAME} {APP_VERSION}")
        return 0

    if "--help" in args or "-h" in args:
        _say(_USAGE)
        return 0

    unknown = [a for a in args if a.startswith("-") and a not in _KNOWN_FLAGS]
    if unknown:
        # A mistyped flag must not silently fall through to host mode.
        print(f"Unknown option: {unknown[0]}\n\n{_USAGE}")
        _msgbox(f"Unknown option: {unknown[0]}\n\nRun with --help for available options.")
        return 2

    if "--unregister-uri" in args:
        from utils import unregister_protocols

        ok = _registry_writes_allowed("removing the links") and unregister_protocols(
            _configured_client_id() or EMBEDDED_CLIENT_ID
        )
        msg = (
            "Listen Along link handlers were removed for this Windows account."
            if ok
            else "Some link handlers could not be removed."
        )
        log.info(msg)
        _msgbox(msg, "Listen Along", info=ok)
        return 0 if ok else 1

    if "--register-uri" in args:
        ok = _register_link_handlers(_configured_client_id(), silent=False)
        msg = (
            "Listen Along link registration is ready for this Windows account."
            if ok
            else "Listen Along link registration failed."
        )
        log.info(msg)
        _msgbox(msg, "Listen Along Registration", info=ok)
        return 0 if ok else 1

    if "--setup" in args:
        from setup_gui import run_setup_gui

        return 0 if run_setup_gui() else 1

    if "--open-config" in args:
        try:
            if not os.path.isfile(_config_path()):
                _create_default_config()
            _open_in_editor(_config_path())
            return 0
        except Exception as e:
            log.error("Could not open config file: %s", safe_error(e))
            _msgbox(f"The config file couldn't be opened.\n\nPath:\n{_config_path()}")
            return 1

    if "--open-log" in args:
        try:
            _open_path(get_log_path())
            return 0
        except Exception as e:
            log.error("Could not open log file: %s", safe_error(e))
            _msgbox(f"Log file:\n{get_log_path()}")
            return 1

    if "--print-paths" in args:
        _print_debug_paths()
        return 0

    if "--clear" in args:
        return _clear_presence()

    return run_host_mode()


# Real join links are at most ~170 characters (a 128-char Discord secret plus
# the discord-<id>://join/ wrapper); anything far longer is not one of ours.
_MAX_LINK_LEN = 1024


def _is_link_arg(arg: str) -> bool:
    return arg.lower().startswith(("eternalrp:", "discord-"))


def _run_link(args: list[str]) -> int:
    """Handle a protocol-handler launch.

    The link is attacker-controlled input. Windows runs the handler as
    ``exe "%1"``, so the link is always the only argument; anything after it
    can only come from a crafted link that broke out of the quoting, so it
    is dropped, and flags such as --unregister-uri are never honored."""
    link = args[0]
    if len(args) > 1:
        log.warning("Ignoring %d extra argument(s) after a link", len(args) - 1)
    if len(link) > _MAX_LINK_LEN:
        log.warning("Ignoring an oversized link (%d chars)", len(link))
        return run_listener_mode("")  # reports the link as invalid
    if link.lower().startswith("eternalrp:"):
        # URI schemes are case-insensitive; the parser expects lowercase.
        return run_listener_mode("eternalrp:" + link[len("eternalrp:") :])
    secret = _extract_discord_join(link)
    if secret:
        return run_listener_mode(secret)
    # Discord launching the app for a Join without a secret in the URL: the
    # host's event listener receives the ACTIVITY_JOIN over IPC instead.
    return run_host_mode()


def _extract_discord_join(arg: str) -> str:
    """Parse ``discord-{client_id}://join/{secret}`` into the raw join secret."""
    if not arg.startswith("discord-"):
        return ""
    try:
        rest = arg.split("://", 1)
        if len(rest) < 2:
            return ""
        path = rest[1]
        if path.startswith("join/"):
            secret = urllib.parse.unquote(path[5:])
        else:
            secret = urllib.parse.unquote(path.lstrip("/"))
        if secret.startswith("eternalrp://") or ("track=" in secret):
            return secret if secret.startswith("eternalrp://") else f"eternalrp://sync?{secret}"
        return ""
    except Exception as e:
        log.debug("Discord join link could not be parsed (%s)", type(e).__name__)
        return ""


if __name__ == "__main__":
    try:
        _code = main()
    except Exception as _fatal:
        log.critical("Fatal crash: %s", safe_error(_fatal, trace=True))
        _msgbox(f"{APP_NAME} crashed:\n\n{safe_error(_fatal)}")
        _code = 1
    _exit_process(_code)
