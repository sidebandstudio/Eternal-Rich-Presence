# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""
Standalone Discord IPC event listener for ACTIVITY_JOIN.

Opens its own named-pipe connection to Discord (separate from pypresence)
so we can receive join events when a friend clicks "Join" on the host's
Rich Presence.  Runs in a daemon thread.

pypresence's Presence class is send-only — it cannot receive events.
This module fills that gap using raw Windows named-pipe I/O.
"""

import ctypes
import ctypes.wintypes
import json
import os
import struct
import threading
import time
from collections.abc import Callable

from logger import get_logger

log = get_logger("erp.discord_events")

_GENERIC_RW = 0xC0000000
_OPEN_EXISTING = 3
_ERROR_PIPE_BUSY = 231

_OP_CLOSE = 2
_OP_PING = 3
_OP_PONG = 4

if os.name == "nt":
    from ctypes import wintypes as _wt

    _kernel32 = ctypes.windll.kernel32
    # Explicit argtypes/restype: without them a 64-bit HANDLE goes through
    # ctypes' default C-int conversion and a value >= 2**31 would raise
    # ArgumentError on every call, silently killing the listener.
    _CreateFileW = _kernel32.CreateFileW
    _CreateFileW.restype = _wt.HANDLE
    _CreateFileW.argtypes = [
        _wt.LPCWSTR,
        _wt.DWORD,
        _wt.DWORD,
        ctypes.c_void_p,
        _wt.DWORD,
        _wt.DWORD,
        _wt.HANDLE,
    ]
    _ReadFile = _kernel32.ReadFile
    _ReadFile.restype = _wt.BOOL
    _ReadFile.argtypes = [
        _wt.HANDLE,
        ctypes.c_void_p,
        _wt.DWORD,
        ctypes.POINTER(_wt.DWORD),
        ctypes.c_void_p,
    ]
    _WriteFile = _kernel32.WriteFile
    _WriteFile.restype = _wt.BOOL
    _WriteFile.argtypes = [
        _wt.HANDLE,
        ctypes.c_void_p,
        _wt.DWORD,
        ctypes.POINTER(_wt.DWORD),
        ctypes.c_void_p,
    ]
    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.restype = _wt.BOOL
    _CloseHandle.argtypes = [_wt.HANDLE]
    _PeekNamedPipe = _kernel32.PeekNamedPipe
    _PeekNamedPipe.restype = _wt.BOOL
    _PeekNamedPipe.argtypes = [
        _wt.HANDLE,
        ctypes.c_void_p,
        _wt.DWORD,
        ctypes.POINTER(_wt.DWORD),
        ctypes.POINTER(_wt.DWORD),
        ctypes.POINTER(_wt.DWORD),
    ]
    _WaitNamedPipeW = _kernel32.WaitNamedPipeW
    _WaitNamedPipeW.restype = _wt.BOOL
    _WaitNamedPipeW.argtypes = [_wt.LPCWSTR, _wt.DWORD]
    _GetLastError = _kernel32.GetLastError
    _INVALID_HANDLE = _wt.HANDLE(-1).value
else:
    # Non-Windows: keep the module importable so the pure framing/dispatch
    # logic stays testable on the Linux CI runner and the macOS dev machine.
    _kernel32 = None
    _CreateFileW = _ReadFile = _WriteFile = _CloseHandle = _PeekNamedPipe = None
    _WaitNamedPipeW = _GetLastError = None
    _INVALID_HANDLE = -1


def _is_valid_handle(h) -> bool:
    return h is not None and h != 0 and h != _INVALID_HANDLE


def _open_pipe() -> int | None:
    """Connect to the first available Discord IPC pipe."""
    for i in range(10):
        path = f"\\\\.\\pipe\\discord-ipc-{i}"
        # Raw ctypes call returns INVALID_HANDLE_VALUE on failure (it never
        # raises OSError), so _is_valid_handle covers every failure mode.
        handle = _CreateFileW(path, _GENERIC_RW, 0, None, _OPEN_EXISTING, 0, None)
        if _is_valid_handle(handle):
            log.debug("Connected to Discord pipe %d", i)
            return handle
        # Every instance busy: the canonical recovery is WaitNamedPipe +
        # one retry, instead of skipping the slot for a whole 10s cycle.
        if _GetLastError() == _ERROR_PIPE_BUSY and _WaitNamedPipeW(path, 500):
            handle = _CreateFileW(path, _GENERIC_RW, 0, None, _OPEN_EXISTING, 0, None)
            if _is_valid_handle(handle):
                log.debug("Connected to Discord pipe %d after busy-wait", i)
                return handle
    return None


def _write(handle: int, op: int, payload: dict):
    data = json.dumps(payload).encode("utf-8")
    header = struct.pack("<II", op, len(data))
    buf = header + data
    written = ctypes.wintypes.DWORD(0)
    if not _WriteFile(handle, buf, len(buf), ctypes.byref(written), None):
        raise _PipeBroken("WriteFile failed")
    if written.value != len(buf):
        raise _PipeBroken(f"Short write: expected {len(buf)}, sent {written.value}")


class _PipeBroken(Exception):
    """Raised when the Discord IPC pipe is no longer readable."""


def _read_exact(handle: int, n: int) -> bytes:
    """Read exactly ``n`` bytes from the pipe, looping over partial reads.

    A synchronous ReadFile on a byte-mode pipe may return fewer bytes than
    requested, so a single read can't be assumed to deliver a whole frame.
    Raises ``_PipeBroken`` on read failure or EOF (a 0-byte read).
    """
    chunks = bytearray()
    remaining = n
    while remaining > 0:
        buf = ctypes.create_string_buffer(remaining)
        read_n = ctypes.wintypes.DWORD(0)
        if not _ReadFile(handle, buf, remaining, ctypes.byref(read_n), None):
            raise _PipeBroken("ReadFile failed")
        got = read_n.value
        if got == 0:
            raise _PipeBroken("Pipe closed (EOF)")
        chunks += buf.raw[:got]
        remaining -= got
    return bytes(chunks)


def _wait_for_frame(handle: int, deadline: float) -> bool:
    """Poll until a frame header is available or the deadline passes."""
    peek_failures = 0
    while time.monotonic() < deadline:
        avail = ctypes.wintypes.DWORD(0)
        ok = _PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None)
        if not ok:
            peek_failures += 1
            if peek_failures > 3:
                raise _PipeBroken("PeekNamedPipe failed repeatedly")
            time.sleep(0.1)
            continue
        peek_failures = 0
        if avail.value >= 8:
            return True
        # Join latency is human-scale; 0.15s keeps idle wakeups modest
        # (the old 50ms cadence woke this thread ~20x/sec forever).
        time.sleep(0.15)
    return False


def _read(handle: int, timeout_ms: int = 5000) -> dict | None:
    """Blocking read of a single RPC frame with timeout.

    Returns the parsed JSON dict, ``None`` on timeout, or raises
    ``_PipeBroken`` if the pipe has been closed by Discord. Protocol frames
    are handled here: PING is echoed back as PONG, and CLOSE surfaces
    Discord's close code instead of a generic handshake error.
    """
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        if not _wait_for_frame(handle, deadline):
            return None

        op, length = struct.unpack("<II", _read_exact(handle, 8))
        if length > 1024 * 1024:
            raise _PipeBroken(f"Implausible frame length: {length}")

        payload: dict = {}
        if length:
            body = _read_exact(handle, length)
            try:
                payload = json.loads(body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                log.warning("Invalid RPC frame JSON: %s", e)
                raise _PipeBroken("Invalid JSON in RPC frame") from e
            if not isinstance(payload, dict):
                raise _PipeBroken(f"RPC frame is not a JSON object: {type(payload).__name__}")

        if op == _OP_PING:
            _write(handle, _OP_PONG, payload)
            continue
        if op == _OP_CLOSE:
            raise _PipeBroken(f"Discord closed the connection: {payload}")
        return payload


class DiscordEventListener:
    """Listens for ACTIVITY_JOIN events on a dedicated Discord IPC connection."""

    def __init__(self, client_id: str, on_join: Callable[[str], None], auto_accept: bool = True):
        self._client_id = client_id
        self._on_join = on_join
        self._auto_accept = auto_accept
        self._handle: int | None = None
        # Serializes handle teardown between stop() (tray/main thread) and the
        # worker's finally block — an unsynchronized double CloseHandle could
        # close an unrelated handle if Windows reused the value in between.
        self._handle_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self):
        # Idempotent: a second start() must not clear the stop flag the
        # running worker is watching and leak a duplicate listener.
        if self._thread is not None and self._thread.is_alive():
            log.debug("Event listener already running")
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="discord-events")
        self._thread.start()

    def stop(self):
        self._stop.set()
        # The worker notices the flag within one 2s read timeout and closes
        # its own handle. Closing it from here while the worker may still be
        # mid-call risked a ReadFile/WriteFile on a handle value Windows had
        # already reused; only force-close if the worker is stuck.
        if self._thread is not None:
            self._thread.join(timeout=3)
            if self._thread.is_alive():
                self._close_handle()
        else:
            self._close_handle()

    def set_auto_accept(self, enabled: bool):
        """Live-apply the AUTO_ACCEPT_JOIN_REQUESTS privacy toggle."""
        self._auto_accept = bool(enabled)

    def _close_handle(self):
        with self._handle_lock:
            handle, self._handle = self._handle, None
            if handle is None:
                return
            try:
                _CloseHandle(handle)
            except Exception as e:
                log.debug("CloseHandle: %s", e)

    def _run(self):
        while not self._stop.is_set():
            try:
                self._handle = _open_pipe()
                if self._handle is None:
                    log.debug("No Discord pipe found, retrying in 10s")
                    self._stop.wait(10)
                    continue

                self._handshake()
                self._subscribe()
                self._event_loop()
            except Exception as e:
                log.warning("Event listener error (will retry): %s", e, exc_info=True)
            finally:
                self._close_handle()
            if not self._stop.is_set():
                self._stop.wait(5)

    def _handshake(self):
        _write(self._handle, 0, {"v": 1, "client_id": self._client_id})
        resp = _read(self._handle, timeout_ms=5000)
        if resp is None:
            raise ConnectionError("Handshake timeout")
        if resp.get("evt") != "READY":
            raise ConnectionError(f"Unexpected handshake response: {resp}")
        log.debug("Event listener handshake OK")

    def _subscribe(self):
        for event_name in ("ACTIVITY_JOIN", "ACTIVITY_JOIN_REQUEST"):
            nonce = os.urandom(4).hex()
            _write(
                self._handle,
                1,
                {
                    "cmd": "SUBSCRIBE",
                    "evt": event_name,
                    "nonce": nonce,
                },
            )
            # Discord may interleave DISPATCH frames (real events) before the
            # subscribe ack; treat them as events instead of a fatal mismatch.
            for _ in range(5):
                resp = _read(self._handle, timeout_ms=3000)
                if resp is None:
                    raise ConnectionError(f"Timed out subscribing to {event_name}")
                if resp.get("evt") == "ERROR":
                    raise ConnectionError(f"Discord rejected {event_name} subscription: {resp}")
                if resp.get("cmd") == "DISPATCH":
                    self._handle_event(resp)
                    continue
                if resp.get("nonce") == nonce:
                    break
                log.debug("Ignoring unrelated frame during subscribe: %s", resp.get("cmd"))
            else:
                raise ConnectionError(f"No subscribe ack for {event_name}")
        log.debug("Subscribed to join events")

    def _event_loop(self):
        while not self._stop.is_set():
            try:
                data = _read(self._handle, timeout_ms=2000)
            except _PipeBroken as e:
                log.debug("Event pipe broken, will reconnect: %s", e)
                return

            if data is None:
                continue
            self._handle_event(data)

    def _handle_event(self, data: dict):
        evt = data.get("evt")
        # Event bodies come from another process; never assume their shape.
        body = data.get("data")
        if not isinstance(body, dict):
            body = {}
        if evt == "ACTIVITY_JOIN":
            secret = body.get("secret")
            if not isinstance(secret, str):
                secret = ""
            log.info("ACTIVITY_JOIN received: %s", secret)
            if secret:
                try:
                    self._on_join(secret)
                except Exception as e:
                    log.error("Join handler error: %s", e)

        elif evt == "ACTIVITY_JOIN_REQUEST":
            user = body.get("user")
            if not isinstance(user, dict):
                user = {}
            uid = str(user.get("id") or "")
            uname = str(user.get("username") or "?")
            if not self._auto_accept:
                log.info("Join request from %s ignored (auto-accept disabled)", uname)
                return
            log.info("Auto-accepting join from %s", uname)
            if uid:
                try:
                    _write(
                        self._handle,
                        1,
                        {
                            "cmd": "SEND_ACTIVITY_JOIN_INVITE",
                            "args": {"user_id": uid},
                            "nonce": os.urandom(4).hex(),
                        },
                    )
                except Exception as e:
                    log.debug("SEND_ACTIVITY_JOIN_INVITE failed: %s", e)
