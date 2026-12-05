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
This module fills that gap with overlapped (asynchronous) Windows named-pipe
I/O: every read and write has a deadline and ends as soon as the listener is
stopped, and only the worker thread ever touches or closes the pipe.

Nothing a peer sends (event text, error messages, usernames, join secrets)
is ever written to the log: only fixed messages and numeric protocol codes.
"""

import ctypes
import ctypes.wintypes
import json
import os
import re
import struct
import threading
import time
from collections.abc import Callable

from logger import get_logger, safe_error

log = get_logger("erp.discord_events")

_GENERIC_RW = 0xC0000000
_OPEN_EXISTING = 3
_FILE_FLAG_OVERLAPPED = 0x40000000
_ERROR_PIPE_BUSY = 231
_ERROR_OPERATION_ABORTED = 995
_ERROR_IO_PENDING = 997
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 0x102

_OP_HANDSHAKE = 0
_OP_FRAME = 1
_OP_CLOSE = 2
_OP_PING = 3
_OP_PONG = 4

_MAX_FRAME = 1024 * 1024
# Once a frame's first byte arrives, the rest of it (header and body) must
# follow within this long, or the connection is dropped.
_FRAME_TIMEOUT = 5.0
# A write that Discord does not drain within this long (a full pipe) fails.
_WRITE_TIMEOUT = 5.0
# How long an idle read waits before it is reissued. Stopping does not wait
# for it: every wait also watches the stop event.
_IDLE_READ_TIMEOUT = 60.0
# stop() waits this long for the worker; every wait it can be in wakes on
# the stop event, so this is a backstop, not the normal case.
_STOP_TIMEOUT = 5.0
# Discord's pipes, tried in order. Tests point this at a private pipe name.
_PIPE_PATH = "\\\\.\\pipe\\discord-ipc-{}"
_PIPE_SLOTS = 10
_SNOWFLAKE = re.compile(r"[0-9]{1,25}")

if os.name == "nt":
    from ctypes import wintypes as _wt

    # use_last_error: ctypes saves GetLastError() right after each call, so a
    # Python-level call in between can't clobber it.
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", _wt.DWORD),
            ("OffsetHigh", _wt.DWORD),
            ("hEvent", _wt.HANDLE),
        ]

    def _bind(name, restype, argtypes):
        fn = getattr(_kernel32, name)
        # Explicit types: without them a 64-bit HANDLE goes through ctypes'
        # default C-int conversion and values >= 2**31 raise ArgumentError.
        fn.restype = restype
        fn.argtypes = argtypes
        return fn

    _LPOVERLAPPED = ctypes.POINTER(_OVERLAPPED)
    _CreateFileW = _bind(
        "CreateFileW",
        _wt.HANDLE,
        [_wt.LPCWSTR, _wt.DWORD, _wt.DWORD, ctypes.c_void_p, _wt.DWORD, _wt.DWORD, _wt.HANDLE],
    )
    _ReadFile = _bind(
        "ReadFile",
        _wt.BOOL,
        [_wt.HANDLE, ctypes.c_void_p, _wt.DWORD, ctypes.POINTER(_wt.DWORD), _LPOVERLAPPED],
    )
    _WriteFile = _bind(
        "WriteFile",
        _wt.BOOL,
        [_wt.HANDLE, ctypes.c_void_p, _wt.DWORD, ctypes.POINTER(_wt.DWORD), _LPOVERLAPPED],
    )
    _GetOverlappedResult = _bind(
        "GetOverlappedResult",
        _wt.BOOL,
        [_wt.HANDLE, _LPOVERLAPPED, ctypes.POINTER(_wt.DWORD), _wt.BOOL],
    )
    _CancelIoEx = _bind("CancelIoEx", _wt.BOOL, [_wt.HANDLE, _LPOVERLAPPED])
    _CreateEventW = _bind(
        "CreateEventW", _wt.HANDLE, [ctypes.c_void_p, _wt.BOOL, _wt.BOOL, _wt.LPCWSTR]
    )
    _SetEvent = _bind("SetEvent", _wt.BOOL, [_wt.HANDLE])
    _ResetEvent = _bind("ResetEvent", _wt.BOOL, [_wt.HANDLE])
    _WaitForSingleObject = _bind("WaitForSingleObject", _wt.DWORD, [_wt.HANDLE, _wt.DWORD])
    _WaitForMultipleObjects = _bind(
        "WaitForMultipleObjects",
        _wt.DWORD,
        [_wt.DWORD, ctypes.POINTER(_wt.HANDLE), _wt.BOOL, _wt.DWORD],
    )
    _WaitNamedPipeW = _bind("WaitNamedPipeW", _wt.BOOL, [_wt.LPCWSTR, _wt.DWORD])
    _CloseHandle = _bind("CloseHandle", _wt.BOOL, [_wt.HANDLE])
    _INVALID_HANDLE = _wt.HANDLE(-1).value
else:
    # Non-Windows: keep the module importable so the pure framing/dispatch
    # logic stays testable on the Linux CI runner and the macOS dev machine.
    _kernel32 = None
    _CreateEventW = _SetEvent = _CloseHandle = None
    _INVALID_HANDLE = -1


def _is_valid_handle(h) -> bool:
    return h is not None and h != 0 and h != _INVALID_HANDLE


class _PipeBroken(Exception):
    """The Discord IPC connection is unusable; reconnect."""


class _Stopped(_PipeBroken):
    """The listener is stopping; abandon the connection."""


class _ListenerError(ConnectionError):
    """Discord answered the listener in a way it cannot work with."""


def _protocol_code(value) -> int | None:
    """A numeric code from a peer frame, or None: the only peer-provided
    value ever logged."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 1_000_000:
        return value
    return None


class _Pipe:
    """An overlapped Discord IPC pipe client.

    Every read and write waits on its own completion event and on the
    listener's stop event, with a deadline. On timeout or stop the operation
    is cancelled (CancelIoEx) and its completion awaited (GetOverlappedResult)
    before returning, so no I/O outlives the call that issued it. Used and
    closed only by the listener's worker thread.
    """

    def __init__(self, handle, stop_event):
        self._handle = handle
        self._stop_event = stop_event
        self._io_event = _CreateEventW(None, True, False, None)
        self._closed = False
        if not _is_valid_handle(self._io_event):
            _CloseHandle(handle)
            self._closed = True
            raise _PipeBroken("CreateEvent failed")

    def _stopping(self) -> bool:
        return _WaitForSingleObject(self._stop_event, 0) == _WAIT_OBJECT_0

    def _transfer(self, fn, buf, n: int, timeout: float) -> int | None:
        """Run one overlapped ReadFile/WriteFile; bytes moved, or None if the
        deadline passed with nothing moved."""
        if self._stopping():
            raise _Stopped("Listener stopping")
        ov = _OVERLAPPED()
        ov.hEvent = self._io_event
        _ResetEvent(self._io_event)
        done = _wt.DWORD(0)
        if fn(self._handle, buf, n, None, ctypes.byref(ov)):
            if not _GetOverlappedResult(self._handle, ctypes.byref(ov), ctypes.byref(done), False):
                raise _PipeBroken(f"Pipe I/O failed ({ctypes.get_last_error()})")
            return done.value
        err = ctypes.get_last_error()
        if err != _ERROR_IO_PENDING:
            raise _PipeBroken(f"Pipe I/O failed ({err})")

        waits = (_wt.HANDLE * 2)(self._io_event, self._stop_event)
        woke = _WaitForMultipleObjects(2, waits, False, max(0, int(timeout * 1000)))
        if woke != _WAIT_OBJECT_0:
            _CancelIoEx(self._handle, ctypes.byref(ov))
        # Always wait for the completion: the kernel owns ov and buf until then.
        if _GetOverlappedResult(self._handle, ctypes.byref(ov), ctypes.byref(done), True):
            if woke == _WAIT_OBJECT_0 or done.value:
                return done.value  # finished, possibly just before the cancel
        else:
            err = ctypes.get_last_error()
            if err != _ERROR_OPERATION_ABORTED:
                raise _PipeBroken(f"Pipe I/O failed ({err})")
        if woke == _WAIT_OBJECT_0 + 1:
            raise _Stopped("Listener stopping")
        if woke == _WAIT_TIMEOUT:
            return None
        raise _PipeBroken(f"Wait failed ({ctypes.get_last_error()})")

    def read_some(self, n: int, timeout: float) -> bytes:
        """Up to ``n`` bytes; b"" if none arrived within ``timeout``."""
        buf = ctypes.create_string_buffer(n)
        got = self._transfer(_ReadFile, buf, n, timeout)
        if got is None:
            return b""
        if got == 0:
            raise _PipeBroken("Pipe closed")
        return buf.raw[:got]

    def write_all(self, data: bytes, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        sent = 0
        while sent < len(data):
            chunk = data[sent:]
            buf = ctypes.create_string_buffer(chunk, len(chunk))
            got = self._transfer(_WriteFile, buf, len(chunk), deadline - time.monotonic())
            if not got:
                raise _PipeBroken("Write timed out (Discord is not reading)")
            sent += got

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        _CloseHandle(self._handle)
        _CloseHandle(self._io_event)


def _open_pipe(stop_event, stop: threading.Event) -> "_Pipe | None":
    """Connect to the first available Discord IPC pipe, or None.

    Bounded (at most one 0.5 s busy-wait per slot) and checks ``stop``
    between slots.
    """
    for i in range(_PIPE_SLOTS):
        if stop.is_set():
            return None
        path = _PIPE_PATH.format(i)
        handle = _CreateFileW(
            path, _GENERIC_RW, 0, None, _OPEN_EXISTING, _FILE_FLAG_OVERLAPPED, None
        )
        # Every instance busy: the canonical recovery is WaitNamedPipe + one
        # retry, instead of skipping the slot for a whole cycle.
        if (
            not _is_valid_handle(handle)
            and ctypes.get_last_error() == _ERROR_PIPE_BUSY
            and not stop.is_set()
            and _WaitNamedPipeW(path, 500)
        ):
            handle = _CreateFileW(
                path, _GENERIC_RW, 0, None, _OPEN_EXISTING, _FILE_FLAG_OVERLAPPED, None
            )
        if _is_valid_handle(handle):
            log.debug("Connected to Discord pipe %d", i)
            return _Pipe(handle, stop_event)
    return None


def _write(pipe, op: int, payload: dict) -> None:
    data = json.dumps(payload).encode("utf-8")
    pipe.write_all(struct.pack("<II", op, len(data)) + data, _WRITE_TIMEOUT)


def _read_exact(pipe, n: int, deadline: float) -> bytes:
    out = bytearray()
    while len(out) < n:
        remaining = deadline - time.monotonic()
        chunk = pipe.read_some(n - len(out), remaining) if remaining > 0 else b""
        if not chunk:
            raise _PipeBroken("Incomplete frame: the rest never arrived")
        out += chunk
    return bytes(out)


def _read(pipe, timeout_ms: int = 5000) -> dict | None:
    """Read one RPC frame, waiting up to ``timeout_ms`` for it to start.

    Returns the parsed JSON object, None if no frame started in time, or
    raises ``_PipeBroken`` (``_Stopped`` when stopping). A frame that starts
    must complete within ``_FRAME_TIMEOUT``. PING is answered with PONG and
    CLOSE ends the connection.
    """
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        remaining = deadline - time.monotonic()
        first = pipe.read_some(8, remaining) if remaining > 0 else b""
        if not first:
            return None
        frame_deadline = time.monotonic() + _FRAME_TIMEOUT
        header = first + _read_exact(pipe, 8 - len(first), frame_deadline)
        op, length = struct.unpack("<II", header)
        if length > _MAX_FRAME:
            raise _PipeBroken(f"Implausible frame length: {length}")

        payload: dict = {}
        if length:
            body = _read_exact(pipe, length, frame_deadline)
            try:
                payload = json.loads(body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                raise _PipeBroken("Invalid JSON in RPC frame") from e
            if not isinstance(payload, dict):
                raise _PipeBroken("RPC frame is not a JSON object")

        if op == _OP_PING:
            _write(pipe, _OP_PONG, payload)
            continue
        if op == _OP_CLOSE:
            raise _PipeBroken(
                f"Discord closed the connection (code {_protocol_code(payload.get('code'))})"
            )
        return payload


def _safe_reason(exc: Exception) -> str:
    """Our own exceptions carry fixed text; anything else only its type."""
    if isinstance(exc, (_PipeBroken, _ListenerError)):
        return str(exc)
    return type(exc).__name__


class DiscordEventListener:
    """Listens for ACTIVITY_JOIN events on a dedicated Discord IPC connection."""

    def __init__(self, client_id: str, on_join: Callable[[str], None], auto_accept: bool = True):
        self._client_id = client_id
        self._on_join = on_join
        self._auto_accept = auto_accept
        # Owned by the worker thread: only it opens, uses and closes the pipe.
        self._pipe = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        # Win32 twin of _stop, so pipe waits wake the moment stop() is called.
        self._stop_event = None

    def start(self):
        # Idempotent: a second start() must not clear the stop flag the
        # running worker is watching and leak a duplicate listener.
        if self._thread is not None and self._thread.is_alive():
            log.debug("Event listener already running")
            return
        self._stop.clear()
        if _CreateEventW is not None and self._stop_event is None:
            self._stop_event = _CreateEventW(None, True, False, None)
        elif self._stop_event is not None:
            # Kept (still set) by a stop() whose worker outlived its wait.
            _ResetEvent(self._stop_event)
        self._thread = threading.Thread(target=self._run, daemon=True, name="discord-events")
        self._thread.start()

    def stop(self):
        """Stop the worker and wait for it. Its pending read or write is
        cancelled at once and it closes its own pipe on the way out."""
        self._stop.set()
        if self._stop_event is not None:
            _SetEvent(self._stop_event)
        if self._thread is None:
            return
        self._thread.join(timeout=_STOP_TIMEOUT)
        if self._thread.is_alive():
            log.warning("Discord event listener did not stop in time")
            return  # it still needs the stop event
        if self._stop_event is not None:
            _CloseHandle(self._stop_event)
            self._stop_event = None

    def set_auto_accept(self, enabled: bool):
        """Live-apply the AUTO_ACCEPT_JOIN_REQUESTS privacy toggle."""
        self._auto_accept = bool(enabled)

    def _run(self):
        while not self._stop.is_set():
            pipe = None
            try:
                pipe = _open_pipe(self._stop_event, self._stop)
                if pipe is None:
                    log.debug("No Discord pipe found, retrying in 10s")
                    self._stop.wait(10)
                    continue
                self._pipe = pipe
                self._handshake()
                self._subscribe()
                self._event_loop()
            except _Stopped:
                pass
            except Exception as e:
                log.warning("Event listener error (will retry): %s", _safe_reason(e))
            finally:
                self._pipe = None
                if pipe is not None:
                    pipe.close()
            if not self._stop.is_set():
                self._stop.wait(5)

    def _handshake(self):
        _write(self._pipe, _OP_HANDSHAKE, {"v": 1, "client_id": self._client_id})
        resp = _read(self._pipe, timeout_ms=5000)
        if resp is None:
            raise _ListenerError("Handshake timeout")
        if resp.get("evt") != "READY":
            raise _ListenerError("Unexpected handshake response")
        log.debug("Event listener handshake OK")

    def _subscribe(self):
        for event_name in ("ACTIVITY_JOIN", "ACTIVITY_JOIN_REQUEST"):
            nonce = os.urandom(4).hex()
            _write(self._pipe, _OP_FRAME, {"cmd": "SUBSCRIBE", "evt": event_name, "nonce": nonce})
            # Discord may interleave DISPATCH frames (real events) before the
            # subscribe ack; treat them as events instead of a fatal mismatch.
            for _ in range(5):
                resp = _read(self._pipe, timeout_ms=3000)
                if resp is None:
                    raise _ListenerError(f"Timed out subscribing to {event_name}")
                if resp.get("evt") == "ERROR":
                    err = resp.get("data") if isinstance(resp.get("data"), dict) else {}
                    raise _ListenerError(
                        f"Discord rejected the {event_name} subscription "
                        f"(code {_protocol_code(err.get('code'))})"
                    )
                if resp.get("cmd") == "DISPATCH":
                    self._handle_event(resp)
                    continue
                if resp.get("nonce") == nonce:
                    break
                log.debug("Ignoring an unrelated frame during subscribe")
            else:
                raise _ListenerError(f"No subscribe ack for {event_name}")
        log.debug("Subscribed to join events")

    def _event_loop(self):
        while not self._stop.is_set():
            try:
                data = _read(self._pipe, timeout_ms=int(_IDLE_READ_TIMEOUT * 1000))
            except _Stopped:
                raise
            except _PipeBroken as e:
                log.debug("Event pipe broken, will reconnect: %s", safe_error(e))
                return
            if data is not None:
                self._handle_event(data)

    def _handle_event(self, data: dict):
        evt = data.get("evt")
        # Event bodies come from another process; never assume their shape,
        # and never log what they contain.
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
            if not self._auto_accept:
                log.info("Join request ignored (auto-accept disabled)")
                return
            if not _SNOWFLAKE.fullmatch(uid):
                log.info("Join request without a valid user id; ignored")
                return
            log.info("Auto-accepting a join request")
            try:
                _write(
                    self._pipe,
                    _OP_FRAME,
                    {
                        "cmd": "SEND_ACTIVITY_JOIN_INVITE",
                        "args": {"user_id": uid},
                        "nonce": os.urandom(4).hex(),
                    },
                )
            except _Stopped:
                raise
            except _PipeBroken as e:
                log.debug("SEND_ACTIVITY_JOIN_INVITE failed: %s", safe_error(e))
