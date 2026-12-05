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

# Once a frame header has arrived, its body must follow within this long.
_FRAME_BODY_TIMEOUT = 5.0
# Pipe polling cadence: join latency is human-scale, and 0.15 s keeps idle
# wakeups modest (the old 50 ms cadence woke this thread ~20x/sec).
_POLL_INTERVAL = 0.15
_THREAD_TERMINATE = 0x0001  # access right CancelSynchronousIo requires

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
    _OpenThread = _kernel32.OpenThread
    _OpenThread.restype = _wt.HANDLE
    _OpenThread.argtypes = [_wt.DWORD, _wt.BOOL, _wt.DWORD]
    _CancelSynchronousIo = _kernel32.CancelSynchronousIo
    _CancelSynchronousIo.restype = _wt.BOOL
    _CancelSynchronousIo.argtypes = [_wt.HANDLE]
    _INVALID_HANDLE = _wt.HANDLE(-1).value
else:
    # Non-Windows: keep the module importable so the pure framing/dispatch
    # logic stays testable on the Linux CI runner and the macOS dev machine.
    _kernel32 = None
    _CreateFileW = _ReadFile = _WriteFile = _CloseHandle = _PeekNamedPipe = None
    _WaitNamedPipeW = _GetLastError = None
    _OpenThread = _CancelSynchronousIo = None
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


def _sleep(stop: threading.Event | None, seconds: float) -> None:
    if stop is not None:
        stop.wait(seconds)
    else:
        time.sleep(seconds)


def _wait_for_bytes(handle: int, n: int, deadline: float, stop=None) -> int:
    """Poll until at least ``n`` bytes are buffered, returning how many are.

    Returns 0 if the deadline passes or ``stop`` is set first. Never calls
    ReadFile: a synchronous read with nothing buffered blocks until Discord
    writes, and nothing on this thread could then interrupt it.
    """
    peek_failures = 0
    while time.monotonic() < deadline and not (stop is not None and stop.is_set()):
        avail = ctypes.wintypes.DWORD(0)
        ok = _PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None)
        if not ok:
            peek_failures += 1
            if peek_failures > 3:
                raise _PipeBroken("PeekNamedPipe failed repeatedly")
            _sleep(stop, 0.1)
            continue
        peek_failures = 0
        if avail.value >= n:
            return avail.value
        _sleep(stop, _POLL_INTERVAL)
    return 0


def _read_exact(handle: int, n: int, deadline: float | None = None, stop=None) -> bytes:
    """Read exactly ``n`` bytes, reading only what is already buffered.

    A frame can arrive in pieces, so this loops; each ReadFile asks for no
    more than PeekNamedPipe reported, so it returns at once. Raises
    ``_PipeBroken`` on failure, EOF, the deadline, or ``stop``.
    """
    if deadline is None:
        deadline = time.monotonic() + _FRAME_BODY_TIMEOUT
    chunks = bytearray()
    remaining = n
    while remaining > 0:
        avail = _wait_for_bytes(handle, 1, deadline, stop)
        if not avail:
            raise _PipeBroken("Incomplete frame: stopped or timed out mid-frame")
        want = min(avail, remaining)
        buf = ctypes.create_string_buffer(want)
        read_n = ctypes.wintypes.DWORD(0)
        if not _ReadFile(handle, buf, want, ctypes.byref(read_n), None):
            raise _PipeBroken("ReadFile failed")
        got = read_n.value
        if got == 0:
            raise _PipeBroken("Pipe closed (EOF)")
        chunks += buf.raw[:got]
        remaining -= got
    return bytes(chunks)


def _read(handle: int, timeout_ms: int = 5000, stop=None) -> dict | None:
    """Read one RPC frame, waiting up to ``timeout_ms`` for it to start.

    Returns the parsed JSON dict, ``None`` on timeout or when ``stop`` is
    set while idle, or raises ``_PipeBroken`` if the pipe is closed or a
    frame stays incomplete. Protocol frames are handled here: PING is echoed
    back as PONG, and CLOSE surfaces Discord's close code.
    """
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        if not _wait_for_bytes(handle, 8, deadline, stop):
            return None

        op, length = struct.unpack("<II", _read_exact(handle, 8, stop=stop))
        if length > 1024 * 1024:
            raise _PipeBroken(f"Implausible frame length: {length}")

        payload: dict = {}
        if length:
            body = _read_exact(handle, length, time.monotonic() + _FRAME_BODY_TIMEOUT, stop)
            try:
                payload = json.loads(body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                log.warning("Invalid RPC frame JSON: %s", type(e).__name__)
                raise _PipeBroken("Invalid JSON in RPC frame") from e
            if not isinstance(payload, dict):
                raise _PipeBroken(f"RPC frame is not a JSON object: {type(payload).__name__}")

        if op == _OP_PING:
            _write(handle, _OP_PONG, payload)
            continue
        if op == _OP_CLOSE:
            raise _PipeBroken(
                f"Discord closed the connection: {payload.get('code')} {payload.get('message')}"
            )
        return payload


def _cancel_thread_io(native_id: int | None) -> None:
    """Cancel a synchronous call (a WriteFile into a full pipe) the worker
    thread is stuck in, so it can unwind and close its own handle."""
    if native_id is None or _OpenThread is None:
        return
    thread = _OpenThread(_THREAD_TERMINATE, False, native_id)
    if not _is_valid_handle(thread):
        return
    try:
        _CancelSynchronousIo(thread)
    finally:
        _CloseHandle(thread)


class DiscordEventListener:
    """Listens for ACTIVITY_JOIN events on a dedicated Discord IPC connection."""

    def __init__(self, client_id: str, on_join: Callable[[str], None], auto_accept: bool = True):
        self._client_id = client_id
        self._on_join = on_join
        self._auto_accept = auto_accept
        # Owned by the worker thread: only it opens and closes the handle
        # while it runs, so no call can use a value Windows already reused.
        self._handle: int | None = None
        self._handle_lock = threading.Lock()
        self._worker_tid: int | None = None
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
        """Stop the worker; it notices within one poll interval (reads never
        block) and closes its own handle on the way out."""
        self._stop.set()
        if self._thread is None:
            self._close_handle()  # never started: nobody else owns it
            return
        self._thread.join(timeout=2)
        if self._thread.is_alive():
            # Stuck in a synchronous WriteFile: cancel that call instead of
            # closing the handle under it.
            _cancel_thread_io(self._worker_tid)
            self._thread.join(timeout=2)
        if self._thread.is_alive():
            log.warning("Discord event listener did not stop in time")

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
        self._worker_tid = threading.get_native_id()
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
                log.warning("Event listener error (will retry): %s", e)
            finally:
                self._close_handle()
            if not self._stop.is_set():
                self._stop.wait(5)

    def _handshake(self):
        _write(self._handle, 0, {"v": 1, "client_id": self._client_id})
        resp = _read(self._handle, timeout_ms=5000, stop=self._stop)
        if resp is None:
            raise ConnectionError("Handshake timeout")
        if resp.get("evt") != "READY":
            raise ConnectionError(f"Unexpected handshake response: {resp.get('evt')!r}")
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
                resp = _read(self._handle, timeout_ms=3000, stop=self._stop)
                if resp is None:
                    raise ConnectionError(f"Timed out subscribing to {event_name}")
                if resp.get("evt") == "ERROR":
                    err = resp.get("data") if isinstance(resp.get("data"), dict) else {}
                    raise ConnectionError(
                        f"Discord rejected {event_name} subscription: "
                        f"{err.get('code')} {err.get('message')}"
                    )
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
                data = _read(self._handle, timeout_ms=2000, stop=self._stop)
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
            # The secret names the host's track: it goes to the callback,
            # never into the log file.
            if not secret:
                log.info("ACTIVITY_JOIN received without a secret; ignored")
                return
            try:
                self._on_join(secret)
                log.info("ACTIVITY_JOIN received; dispatched to Listen Along")
            except Exception as e:
                log.error("ACTIVITY_JOIN received; join handler failed (%s)", type(e).__name__)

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
