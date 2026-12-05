# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

import ast
import contextlib
import http.client
import json
import os
import re
import shutil
import socket
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
from collections.abc import Callable

from app_info import (
    APP_NAME,
    DEFAULT_ASSET_KEY,
    DEFAULT_SPOTIFY_REDIRECT_URI,
    config_path,
)
from logger import get_logger, safe_error

log = get_logger("erp.utils")

# ---------------------------------------------------------------------------
# config.py rendering — the ONE place that knows the full key set.
# Three hand-maintained templates (config.example.py, main's default writer,
# the setup GUI's writer) previously drifted apart: the GUI silently dropped
# the privacy toggles on every save. Every writer now goes through here.
# ---------------------------------------------------------------------------

_CONFIG_DEFAULTS = {
    "CLIENT_ID": "",
    "ASSET_KEY": DEFAULT_ASSET_KEY,
    "SPOTIFY_CLIENT_ID": "",
    "SPOTIFY_CLIENT_SECRET": "",
    "SPOTIFY_REDIRECT_URI": DEFAULT_SPOTIFY_REDIRECT_URI,
    "AUTO_ACCEPT_JOIN_REQUESTS": True,
    "COVER_ART_UPLOAD": True,
}


def render_config(
    client_id: str,
    asset_key: str = DEFAULT_ASSET_KEY,
    spotify_client_id: str = "",
    spotify_client_secret: str = "",
    spotify_redirect_uri: str = DEFAULT_SPOTIFY_REDIRECT_URI,
    auto_accept_join_requests: bool = True,
    cover_art_upload: bool = True,
) -> str:
    """Render the canonical config.py contents.

    Values are emitted with ``repr()`` so a quote/backslash/newline in any
    user-facing field becomes a safe Python literal instead of corrupting the
    file (a project guardrail).
    """
    redirect = str(spotify_redirect_uri).strip() or DEFAULT_SPOTIFY_REDIRECT_URI
    return (
        "# Discord application Client ID (uses built-in if set).\n"
        f"CLIENT_ID = {str(client_id).strip()!r}\n"
        "\n"
        "# Rich Presence art asset key (Dev Portal > Rich Presence > Art Assets).\n"
        f"ASSET_KEY = {(str(asset_key).strip() or DEFAULT_ASSET_KEY)!r}\n"
        "\n"
        "# Spotify Web API credentials (leave empty to disable Spotify).\n"
        f"SPOTIFY_CLIENT_ID = {str(spotify_client_id).strip()!r}\n"
        f"SPOTIFY_CLIENT_SECRET = {str(spotify_client_secret).strip()!r}\n"
        f"SPOTIFY_REDIRECT_URI = {redirect!r}\n"
        "\n"
        '# Privacy: auto-accept Discord "Listen Along" join requests.\n'
        "# Set to False to ignore join requests from people who click Join.\n"
        f"AUTO_ACCEPT_JOIN_REQUESTS = {bool(auto_accept_join_requests)!r}\n"
        "\n"
        "# Privacy: show album art in Discord. Public artwork URLs are used when\n"
        "# they exist (Spotify's own; Apple Music titles are looked up by title and\n"
        "# artist on Apple's iTunes Search). Only otherwise is the art uploaded to\n"
        "# an expiring public image host. Set to False to use the static app icon\n"
        "# and never look up or upload artwork.\n"
        f"COVER_ART_UPLOAD = {bool(cover_art_upload)!r}\n"
    )


class ConfigValues(dict):
    """What read_config_values() returns: a plain dict of every setting, plus
    how reading config.py went.

    ``recovered`` is True when config.py exists but did not load cleanly (a
    syntax error, a value that is not a literal, or an undecodable file); the
    dict then holds every setting that could be read and defaults for the
    rest. ``unreadable`` names the settings present in the file whose values
    could not be read (all of them if the file itself could not be read).
    ``error`` is a short, secret-free reason (an exception type name).
    """

    recovered: bool = False
    unreadable: tuple = ()
    error: str = ""


# A damaged privacy toggle must not silently turn the feature back on.
_PRIVACY_SAFE = {"AUTO_ACCEPT_JOIN_REQUESTS": False, "COVER_ART_UPLOAD": False}
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _split_statements(text: str) -> list:
    """Split config.py into top-level logical statements as Python's
    tokenizer would: a newline inside a string or bracket, or after a
    backslash, does not end one, and comments are skipped.

    Returns [(chunk, complete)]; ``complete`` is False only for the last
    chunk when a triple-quoted string or a bracket is still open at the
    end of the file (everything from there on is inside it).
    """
    chunks = []
    start = i = depth = 0
    quote = ""  # the open string's delimiter
    n = len(text)
    while i < n:
        c = text[i]
        if quote:
            if c == "\\":
                i += 2  # an escape, or a backslash-newline continuation
            elif text.startswith(quote, i):
                i += len(quote)
                quote = ""
            elif c == "\n" and len(quote) == 1:
                quote = ""  # unterminated: Python ends the string here too
            else:
                i += 1
            continue
        if c == "#":
            end = text.find("\n", i)
            i = n if end < 0 else end
            continue
        if c in "\"'":
            quote = text[i : i + 3] if text[i : i + 3] in ('"""', "'''") else c
            i += len(quote)
            continue
        if c == "\\" and text.startswith("\n", i + 1):
            i += 2
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth = max(0, depth - 1)
        elif c == "\n" and depth == 0:
            chunks.append((text[start:i], True))
            start = i + 1
        i += 1
    if text[start:].strip():
        chunks.append((text[start:], len(quote) != 3 and depth == 0))
    return chunks


def _config_statements(text: str) -> tuple[list, bool]:
    """Top-level statements of config.py, in order, and whether the file
    parsed as a whole.

    On a syntax error only unambiguous statements are recovered: each
    logical statement that parses on its own. A key named anywhere in one
    that does not (or in text an unterminated string or bracket swallowed)
    is reported as a bare name: its value is in doubt.
    """
    try:
        return _parse(text), True
    except _PARSE_ERRORS:
        pass
    statements: list = []
    for chunk, complete in _split_statements(text):
        if complete:
            try:
                statements.extend(_parse(chunk))
                continue
            except _PARSE_ERRORS:
                pass
        statements.extend(m[0] for m in _IDENTIFIER.finditer(chunk) if m[0] in _CONFIG_DEFAULTS)
    return statements, False


_PARSE_ERRORS = (SyntaxError, ValueError, MemoryError, RecursionError)


def _parse(text: str) -> list:
    # Quietly: a SyntaxWarning (e.g. an invalid escape) quotes the file.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ast.parse(text).body


def _bound_keys(node) -> set:
    """Settings that ``node``, at any depth, assigns, binds or deletes."""
    names = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and not isinstance(sub.ctx, ast.Load):
            names.add(sub.id)
        elif isinstance(sub, ast.alias):
            names.add((sub.asname or sub.name).split(".")[0])
        elif isinstance(sub, ast.MatchMapping):
            names.add(sub.rest)
        elif isinstance(
            sub,
            (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
                ast.ClassDef,
                ast.ExceptHandler,
                ast.MatchAs,
                ast.MatchStar,
            ),
        ):
            names.add(sub.name)
    return names & set(_CONFIG_DEFAULTS)


def _plain_assignment(node):
    """(target names, value) for ``A = literal``, ``A = B = literal`` and
    ``A: T = literal`` at the top level; None for any other statement."""
    if isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
        return [t.id for t in node.targets], node.value
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        # Without a value (``A: bool``) nothing is assigned at run time.
        return ([node.target.id], node.value) if node.value is not None else ([], None)
    return None


def _load_config(path: str) -> ConfigValues:
    """Read config.py by parsing it, never executing it, and never letting
    its text (which holds secrets) into an exception message or log.

    The last plain top-level assignment to a setting wins. Any other
    assignment to it (augmented, unpacking, a non-literal value, inside a
    compound statement, or in damaged text) makes it unreadable; an
    unreadable privacy setting reads as off, as does any privacy setting
    not read as a bool from a damaged file."""
    values = ConfigValues(_CONFIG_DEFAULTS)
    if not os.path.isfile(path):
        return values
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        values.update(_PRIVACY_SAFE)
        values.recovered = True
        values.unreadable = tuple(_CONFIG_DEFAULTS)
        values.error = type(e).__name__
        return values

    statements, parsed_whole = _config_statements(text)
    understood: dict = {}  # key -> value of its last plain assignment
    doubtful: set = set()
    reasons: set = set()
    for node in statements:
        if isinstance(node, str):  # named in text that did not parse
            doubtful.add(node)
            continue
        plain = _plain_assignment(node)
        if plain is None:
            keys = _bound_keys(node)
            doubtful |= keys
            if keys:
                reasons.add("unsupported assignment")
            continue
        targets, value_node = plain
        if value_node is not None:
            nested = _bound_keys(value_node)  # e.g. a walrus in the value
            doubtful |= nested
            if nested:
                reasons.add("unsupported assignment")
        keys = [t for t in targets if t in _CONFIG_DEFAULTS]
        if not keys:
            continue
        try:
            value = ast.literal_eval(value_node)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            doubtful.update(keys)
            reasons.add("non-literal value")
            continue
        for key in keys:
            if key in _PRIVACY_SAFE and not isinstance(value, bool):
                # "False", None, 0: not a real bool, so not a choice to honour.
                doubtful.add(key)
                reasons.add("invalid value")
            else:
                understood[key] = value

    for key, value in understood.items():
        if value is not None:
            default = _CONFIG_DEFAULTS[key]
            values[key] = value if isinstance(default, bool) else str(value)
    unreadable = tuple(k for k in _CONFIG_DEFAULTS if k in doubtful)
    if unreadable or not parsed_whole:
        # Damaged: a privacy setting is on only if every assignment to it
        # was understood and the last one is True.
        for key, safe in _PRIVACY_SAFE.items():
            if key in doubtful or key not in understood:
                values[key] = safe
        values.recovered = True
        values.unreadable = unreadable
        if not parsed_whole:
            values.error = "SyntaxError"
        else:
            values.error = ", ".join(sorted(reasons))
    return values


def read_config_values(path: str | None = None) -> dict:
    """Tolerantly read config.py, returning defaults for anything missing.

    Used to preserve settings (e.g. the privacy toggles) across rewrites and
    to prefill the setup GUI. Returns a ConfigValues dict; check its
    ``recovered``/``unreadable`` attributes to tell a damaged file from a
    clean one. A damaged privacy toggle reads as off.
    """
    values = _load_config(path or config_path())
    if values.recovered:
        log.warning(
            "config.py did not load cleanly (%s); recovered the readable settings. Unreadable: %s",
            values.error,
            ", ".join(values.unreadable) or "none",
        )
    return values


def update_config_values(path: str | None = None, **changes) -> str:
    """Rewrite config.py with ``changes`` applied on top of current values.

    Backs the tray quick-toggles: everything not being changed round-trips
    through read_config_values, so no key is ever silently dropped; on a
    damaged file the recovered values carry over and the original is backed
    up first (see write_config_file)."""
    values = read_config_values(path)
    for key, val in changes.items():
        if key not in _CONFIG_DEFAULTS:
            raise KeyError(f"Unknown config key: {key}")
        values[key] = val
    content = render_config(
        client_id=values["CLIENT_ID"],
        asset_key=values["ASSET_KEY"],
        spotify_client_id=values["SPOTIFY_CLIENT_ID"],
        spotify_client_secret=values["SPOTIFY_CLIENT_SECRET"],
        spotify_redirect_uri=values["SPOTIFY_REDIRECT_URI"],
        auto_accept_join_requests=values["AUTO_ACCEPT_JOIN_REQUESTS"],
        cover_art_upload=values["COVER_ART_UPLOAD"],
    )
    return write_config_file(content, path)


def _backup_config(path: str) -> str:
    """Copy config.py to the first free name of config.py.bak,
    config.py.1.bak, config.py.2.bak, ... (``*.bak`` is gitignored). The
    name is claimed with an exclusive create, so an existing backup is never
    overwritten, and there is no fixed number of slots."""
    n = 0
    while True:
        target = f"{path}.bak" if n == 0 else f"{path}.{n}.bak"
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0))
        except FileExistsError:
            n += 1
            continue
        try:
            with os.fdopen(fd, "wb") as dst, open(path, "rb") as src:
                shutil.copyfileobj(src, dst)
        except BaseException:
            with contextlib.suppress(OSError):
                os.remove(target)
            raise
        with contextlib.suppress(OSError):
            shutil.copystat(path, target)
        return target


def write_config_file(content: str, path: str | None = None) -> str:
    """Atomically write config.py (temp file + rename), returning its path.

    A crash mid-write must never leave a truncated config.py behind, and a
    config.py that does not load cleanly is never replaced silently: it is
    copied to config.py.bak (or config.py.N.bak) first."""
    path = path or config_path()
    if os.path.isfile(path) and _load_config(path).recovered:
        backup = _backup_config(path)
        log.warning(
            "config.py did not load cleanly; kept the original as %s before rewriting it",
            os.path.basename(backup),
        )
    tmp_path = path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, path)
    except BaseException:
        # The temp file holds secrets too; don't leave it behind.
        with contextlib.suppress(OSError):
            os.remove(tmp_path)
        raise
    return path


def resource_path(name: str) -> str | None:
    """Locate a bundled resource: PyInstaller _MEIPASS first, then beside the
    exe, then the source tree. Returns None if the file doesn't exist."""
    if getattr(sys, "frozen", False):
        meipass = os.path.join(getattr(sys, "_MEIPASS", ""), name)
        if os.path.isfile(meipass):
            return meipass
        beside = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), name)
        if os.path.isfile(beside):
            return beside
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    return src if os.path.isfile(src) else None


# ---------------------------------------------------------------------------
# Artwork requests: a total deadline, an optional send gate, cancellation.
# Socket timeouts bound each read, not the request: a host that drips one
# byte at a time kept the artwork worker busy indefinitely, and a stalled
# resolver or connect was outside every timeout.
# ---------------------------------------------------------------------------

# Per socket operation; the total deadline is passed per request.
_SOCKET_TIMEOUT = 5.0
# Largest piece of a request body handed to the socket at once.
_SEND_CHUNK = 64 * 1024
# getaddrinfo() cannot be interrupted, so it runs on a helper thread the
# request stops waiting for at its deadline. During a resolver outage each
# stuck helper holds a slot; with none free a request fails at once instead
# of adding another thread.
_RESOLVER_SLOTS = threading.BoundedSemaphore(2)


class _NotAdmitted(Exception):
    """The caller's gate declined the request, or cancelled it."""


def _abort_socket(sock) -> None:
    """Stop all traffic on ``sock`` and wake whatever is waiting on it.

    SO_LINGER 0 makes the close a reset that discards unsent data;
    socket.socket's own shutdown (SSLSocket.shutdown() would also drop its
    TLS state under a thread that may be using it) wakes a blocked read or
    write on POSIX at once."""
    linger = struct.pack("HH" if os.name == "nt" else "ii", 1, 0)
    with contextlib.suppress(OSError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
    with contextlib.suppress(OSError):
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    if os.name == "nt":
        # On Windows a shutdown does not wake a call waiting on the socket
        # (CPython waits in select() until its timeout); closing it does.
        # _real_close: close() defers while http.client's response reader
        # still holds the socket.
        with contextlib.suppress(OSError):
            getattr(sock, "_real_close", sock.close)()


class _Guard:
    """One request's total deadline, send gate and cancellation.

    When the deadline passes or cancel() is called, every socket the request
    opened (or opens later) is aborted, which ends whatever read or write is
    blocked on it.
    """

    def __init__(self, deadline: float, gate):
        self.gate = gate
        self.expired = False
        self.cancelled = False
        self._ends_at = time.monotonic() + deadline
        self._lock = threading.Lock()
        self._socks: list = []
        self._timer = threading.Timer(deadline, self._stop, args=("expired",))
        self._timer.daemon = True

    def remaining(self) -> float:
        if self.expired or self.cancelled:
            return 0.0
        return max(0.0, self._ends_at - time.monotonic())

    def watch(self, sock) -> None:
        with self._lock:
            self._socks.append(sock)
            stopped = self.expired or self.cancelled
        if stopped:
            _abort_socket(sock)

    def cancel(self) -> None:
        """Abort the request now (never blocks: safe under a caller's lock)."""
        self._stop("cancelled")

    def _stop(self, why: str) -> None:
        with self._lock:
            setattr(self, why, True)
            socks = list(self._socks)
        for sock in socks:
            _abort_socket(sock)

    def __enter__(self):
        self._timer.start()
        return self

    def __exit__(self, *exc):
        self._timer.cancel()
        with self._lock:
            self._socks.clear()


def _resolve(host: str, port: int, timeout: float) -> list:
    if timeout <= 0:
        raise TimeoutError("Request deadline passed")
    if not _RESOLVER_SLOTS.acquire(blocking=False):
        raise TimeoutError("Name resolution is stalled")
    done = threading.Event()
    box: dict = {}

    def run():
        try:
            box["infos"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except Exception as e:
            box["error"] = e
        finally:
            _RESOLVER_SLOTS.release()
            done.set()

    threading.Thread(target=run, daemon=True, name="erp-resolve").start()
    if not done.wait(timeout):
        raise TimeoutError("Name resolution timed out")
    if "error" in box:
        raise box["error"]
    return box["infos"]


def _connect(guard: _Guard, address, timeout, source_address=None) -> socket.socket:
    """socket.create_connection() with name resolution and connecting inside
    the guard's deadline, and every socket under the guard."""
    host, port = address
    per_op = timeout if isinstance(timeout, (int, float)) else _SOCKET_TIMEOUT
    infos = _resolve(host, port, guard.remaining())
    last_error: OSError = TimeoutError("Request deadline passed")
    for family, kind, proto, _name, addr in infos:
        remaining = guard.remaining()
        if remaining <= 0:
            break
        sock = socket.socket(family, kind, proto)
        guard.watch(sock)
        try:
            sock.settimeout(min(per_op, remaining))
            if source_address:
                sock.bind(source_address)
            sock.connect(addr)
            sock.settimeout(per_op)
            return sock
        except OSError as e:
            last_error = e
            sock.close()
    raise last_error


class _WatchedTLS:
    """SSLContext stand-in that puts the TLS socket under the guard before
    its handshake, so the handshake is bounded too."""

    def __init__(self, context, guard):
        self._context = context
        self._guard = guard

    def __getattr__(self, name):
        return getattr(self._context, name)

    def wrap_socket(self, sock, server_hostname=None, **kw):
        tls = self._context.wrap_socket(
            sock, server_hostname=server_hostname, do_handshake_on_connect=False, **kw
        )
        self._guard.watch(tls)
        tls.do_handshake()
        return tls


class _GuardedConnection:
    """http.client connection mixin: connecting runs under the guard, and the
    request (its first send after connecting) leaves only if the gate admits
    it. The gate is asked before, never during, the send: no network wait
    happens under a lock the gate takes."""

    def __init__(self, *args, guard: _Guard, **kw):
        super().__init__(*args, **kw)
        self._guard = guard
        self._gate_passed = guard.gate is None
        self._connecting = False
        self._create_connection = lambda address, timeout=None, source_address=None: _connect(
            guard, address, timeout, source_address
        )
        if hasattr(self, "_context"):
            self._context = _WatchedTLS(self._context, guard)

    def connect(self):
        self._connecting = True  # a proxy CONNECT is not the request
        try:
            super().connect()
        finally:
            self._connecting = False

    def send(self, data):
        if self._connecting:
            return super().send(data)
        if not self._gate_passed:
            if self.sock is None:
                self.connect()  # outside the gate: connecting sends nothing
            self._gate_passed = True
            if not self._guard.gate(self._guard.cancel):
                raise _NotAdmitted("Request not admitted")
        if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) <= _SEND_CHUNK:
            return super().send(data)
        # A large body goes in chunks: Windows completes one big send at
        # once, buffering all of it in the kernel, where an abort can no
        # longer stop it. In chunks at most a socket buffer's worth is
        # queued, and nothing more is handed over once cancelled.
        view = memoryview(data)
        for start in range(0, len(view), _SEND_CHUNK):
            if self._guard.remaining() <= 0:
                raise OSError("Request aborted")
            super().send(view[start : start + _SEND_CHUNK])
        return None


class _GuardedHTTP(_GuardedConnection, http.client.HTTPConnection):
    pass


class _GuardedHTTPS(_GuardedConnection, http.client.HTTPSConnection):
    pass


class _GuardedHandler(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    def __init__(self, guard: _Guard):
        urllib.request.HTTPSHandler.__init__(self)
        self._guard = guard

    def _connection(self, cls):
        return lambda host, **kw: cls(host, guard=self._guard, **kw)

    def http_open(self, req):
        return self.do_open(self._connection(_GuardedHTTP), req)

    def https_open(self, req):
        return self.do_open(self._connection(_GuardedHTTPS), req, context=self._context)


def _fetch(req, deadline: float, read_cap: int, gate=None) -> bytes:
    """Run ``req`` (urllib: system proxies apply) and return up to
    ``read_cap`` bytes of the response body, all of it (name resolution and
    connecting included) within ``deadline`` seconds.

    ``gate(cancel)``, if given, is called once connected, before anything
    is sent: returning True lets the request go out, False abandons it.
    ``cancel()`` aborts the request at any later point, from any thread,
    without blocking. Raises on any failure: _NotAdmitted when refused or
    cancelled, TimeoutError when the deadline passed."""
    with _Guard(deadline, gate) as guard:
        opener = urllib.request.build_opener(_GuardedHandler(guard))
        try:
            with opener.open(req, timeout=min(deadline, _SOCKET_TIMEOUT)) as resp:
                body = resp.read(read_cap)
        except Exception as e:
            if guard.cancelled:
                raise _NotAdmitted("Request cancelled") from None
            if guard.remaining() <= 0:
                raise TimeoutError("Request deadline passed") from None
            if isinstance(getattr(e, "reason", None), TimeoutError):
                raise e.reason from None  # urllib's wrapper around ours
            raise
        if guard.cancelled:
            raise _NotAdmitted("Request cancelled")
        if guard.expired:
            raise TimeoutError("Request deadline passed")
    return body


# litterbox rejects some non-browser User-Agents, so uploads use a
# browser-like UA.
_UPLOAD_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def _detect_image_format(data: bytes) -> tuple[str, str]:
    """Return (content_type, filename_ext) from image magic bytes."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg", "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png", "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return "image/jpeg", "jpg"  # fallback


def _multipart_post(
    url: str,
    fields: dict,
    file_field: str,
    file_bytes: bytes,
    content_type: str,
    filename: str,
    validate: Callable[[str], bool],
    deadline: float = 15.0,
    gate=None,
) -> str | None:
    """POST a multipart/form-data request with one file part.

    Returns the response body (a URL) if it is non-empty and passes ``validate``,
    otherwise None. ``fields`` are extra text form fields sent before the file.
    """
    boundary = b"----EternalRP" + os.urandom(8).hex().encode()
    parts = []
    for name, value in fields.items():
        parts.append(
            b"--" + boundary + b"\r\n"
            b'Content-Disposition: form-data; name="'
            + name.encode()
            + b'"\r\n\r\n'
            + value.encode()
            + b"\r\n"
        )
    parts.append(
        b"--" + boundary + b"\r\n"
        b'Content-Disposition: form-data; name="'
        + file_field.encode()
        + b'"; filename="'
        + filename.encode()
        + b'"\r\n'
        b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + file_bytes + b"\r\n"
    )
    parts.append(b"--" + boundary + b"--\r\n")

    req = urllib.request.Request(url, data=b"".join(parts), method="POST")
    req.add_header("Content-Type", "multipart/form-data; boundary=" + boundary.decode())
    req.add_header("User-Agent", _UPLOAD_USER_AGENT)
    # The response should be one short URL; cap the read so a misbehaving
    # host can't balloon memory.
    result = _fetch(req, deadline, 1024, gate).decode(errors="replace").strip()
    if result and validate(result):
        return result
    return None


# Cover-art upload host: the last resort when no public artwork URL exists.
# Only an expiring host is used, so "now playing" artwork is never published
# permanently. 0x0.st (its rules forbid automated mass uploads) and the
# permanent catbox.moe fallback were dropped.
_UPLOAD_HOSTS = (
    {
        "name": "litterbox.catbox.moe",
        "url": "https://litterbox.catbox.moe/resources/internals/api.php",
        "fields": {"reqtype": "fileupload", "time": "24h"},
        "file_field": "fileToUpload",
        # Litterbox serves uploads from litter.catbox.moe (NOT "litterbox").
        "validate": lambda u: u.startswith("https://litter.catbox.moe/") and public_url_ok(u),
    },
)


def upload_cover_art(thumbnail_bytes: bytes, gate=None) -> str | None:
    """Upload image bytes to an expiring public host (litterbox, 24h) and
    return the URL, or None if the host is down or refuses the upload.

    The upload has a total deadline; ``gate`` (see _fetch) can veto it at
    the moment it would be sent and cancel it while it runs."""
    if not thumbnail_bytes or len(thumbnail_bytes) > 20 * 1024 * 1024:
        return None
    content_type, ext = _detect_image_format(thumbnail_bytes)
    filename = f"cover.{ext}"

    for host in _UPLOAD_HOSTS:
        try:
            url = _multipart_post(
                host["url"],
                host["fields"],
                host["file_field"],
                thumbnail_bytes,
                content_type,
                filename,
                host["validate"],
                gate=gate,
            )
            if url:
                log.debug("Cover uploaded via %s: %s", host["name"], url)
                return url
        except _NotAdmitted:
            return None
        except urllib.error.HTTPError as e:
            # The body is not read: it would be outside the deadline.
            log.debug("%s upload refused: %s", host["name"], safe_error(e))
        except Exception as e:
            log.debug("%s upload failed: %s", host["name"], type(e).__name__)

    log.warning("Cover art upload failed")
    return None


# Discord rejects the whole activity when an asset image or a details/state
# link is longer than 256 characters, so longer URLs are dropped, never cut.
_DISCORD_URL_MAX = 256


def public_url_ok(url) -> bool:
    """True for an https URL short enough for a Discord activity field."""
    return isinstance(url, str) and url.startswith("https://") and len(url) <= _DISCORD_URL_MAX


_ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
_LOOKUP_DEADLINE = 8.0
_ITUNES_ART_SIZE = re.compile(r"/\d+x\d+bb\.")


def _catalog_norm(text) -> str:
    return " ".join(str(text or "").casefold().split())


def _pick_itunes_result(results, title: str, artist: str, album: str = "") -> dict | None:
    """Return the search result for this exact song, or None.

    The title must match exactly (case/space-insensitive) and the artist must
    overlap, so an unrelated song's artwork is never shown. A result from the
    same album wins over the same song on another release.
    """
    want_title = _catalog_norm(title)
    want_artist = _catalog_norm(artist)
    want_album = _catalog_norm(album)
    if not want_title or not isinstance(results, list):
        return None
    fallback = None
    for r in results:
        if not isinstance(r, dict) or _catalog_norm(r.get("trackName")) != want_title:
            continue
        got_artist = _catalog_norm(r.get("artistName"))
        if want_artist and not (
            got_artist and (want_artist in got_artist or got_artist in want_artist)
        ):
            continue
        if want_album and _catalog_norm(r.get("collectionName")) == want_album:
            return r
        if fallback is None:
            fallback = r
    return fallback


def _catalog_links(result: dict) -> dict:
    """Extract Discord-safe public URLs from an iTunes Search result."""
    art = result.get("artworkUrl100")
    if isinstance(art, str):
        # mzstatic serves any size from the same path; 100px looks blurry.
        art = _ITUNES_ART_SIZE.sub("/512x512bb.", art, count=1)
    links = {
        "cover_url": art,
        "track_url": result.get("trackViewUrl"),
        "artist_url": result.get("artistViewUrl"),
    }
    return {k: (v if public_url_ok(v) else None) for k, v in links.items()}


def lookup_itunes_catalog(title: str, artist: str, album: str = "", gate=None) -> dict | None:
    """Find public artwork and links for a song via Apple's keyless iTunes
    Search API.

    Returns a dict with ``cover_url``/``track_url``/``artist_url`` (any may be
    None) on a match, ``{}`` when the catalog has no such song, and None when
    the lookup itself failed (offline, throttled, past its deadline, or
    vetoed by ``gate``; see _fetch), so callers can retry later. Only the
    title and artist are sent, to Apple.
    """
    title = (title or "").strip()
    if not title:
        return {}
    term = f"{title} {(artist or '').strip()}".strip()
    query = urllib.parse.urlencode(
        {"term": term[:200], "media": "music", "entity": "song", "limit": 10}
    )
    req = urllib.request.Request(f"{_ITUNES_SEARCH_URL}?{query}")
    req.add_header("User-Agent", f"{APP_NAME}/1.0")
    try:
        # A search page is a few KB; cap the read against a broken proxy.
        body = _fetch(req, _LOOKUP_DEADLINE, 512 * 1024, gate)
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except Exception as e:
        log.debug("iTunes catalog lookup failed: %s", type(e).__name__)
        return None
    results = payload.get("results") if isinstance(payload, dict) else None
    match = _pick_itunes_result(results, title, artist, album)
    return _catalog_links(match) if match else {}


def _encode_within(text: str, max_encoded_len: int) -> str:
    """Return the longest urllib.parse.quote() prefix of ``text`` whose *encoded*
    length does not exceed ``max_encoded_len`` (so multibyte chars never overflow)."""
    if max_encoded_len <= 0 or not text:
        return ""
    encoded = ""
    for ch in text:
        # errors="replace": a lone UTF-16 surrogate in provider metadata must
        # degrade to "?" instead of raising UnicodeEncodeError and killing the
        # presence update for the whole track.
        piece = urllib.parse.quote(ch, safe="", errors="replace")
        if len(encoded) + len(piece) > max_encoded_len:
            break
        encoded += piece
    return encoded


_JOIN_FALLBACK = "eternalrp://sync?track=Unknown&artist=&pos=0"


def build_join_secret(track: str, artist: str = "", position_sec: int = 0) -> str:
    """Build a Discord join secret that fits the 128-char limit safely.

    Budgets by URL-*encoded* length (not character count) so multibyte titles —
    emoji, CJK — don't silently collapse to "Unknown". The artist is trimmed
    before the title, since the title matters more for matching.
    """
    safe_track = (track or "Unknown Track").strip() or "Unknown Track"
    safe_artist = (artist or "").strip()
    safe_pos = max(0, int(position_sec or 0))

    # Fixed overhead of the URI frame around the two encoded values.
    frame_len = len("eternalrp://sync?track=&artist=&pos=") + len(str(safe_pos))
    budget = 128 - frame_len
    if budget <= 0:
        return _JOIN_FALLBACK

    # Reserve up to a third of the budget for the artist; the title keeps the rest.
    encoded_artist = _encode_within(safe_artist, budget // 3)
    encoded_track = _encode_within(safe_track, budget - len(encoded_artist))
    if not encoded_track:
        return _JOIN_FALLBACK

    return f"eternalrp://sync?track={encoded_track}&artist={encoded_artist}&pos={safe_pos}"


def parse_join_secret(uri: str) -> tuple[dict | None, str | None]:
    """Parse an eternalrp:// URI into track details."""
    if not uri or not uri.startswith("eternalrp://"):
        return None, "invalid_scheme"

    payload = uri[len("eternalrp://") :]
    if "?" not in payload:
        legacy_track = urllib.parse.unquote(payload.replace("/", "").strip())
        if legacy_track:
            return {
                "track": legacy_track,
                "artist": "",
                "position_sec": 0,
            }, None
        return None, "missing_track"

    _, query = payload.split("?", 1)
    # parse_qs already percent-decodes values; decoding a second time corrupted
    # titles containing literal %XX sequences ("100%25 off" became "100% off").
    params = urllib.parse.parse_qs(query, keep_blank_values=True)

    track = ((params.get("track") or [""])[0]).strip()
    artist = ((params.get("artist") or [""])[0]).strip()
    raw_pos = (params.get("pos") or ["0"])[0]

    try:
        position_sec = max(0, int(raw_pos))
    except (TypeError, ValueError):
        return None, "invalid_position"

    if not track:
        return None, "missing_track"

    return {
        "track": track,
        "artist": artist,
        "position_sec": position_sec,
    }, None


def _protocol_command(exe_path: str | None = None) -> str:
    """Build the shell command a protocol handler should invoke.

    When running from source, the interpreter alone would swallow the URI
    (python.exe would try to execute it as a script), so the entry script is
    included — mirroring how _restart_self relaunches the app."""
    if exe_path:
        return f'"{os.path.abspath(exe_path)}" "%1"'
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}" "%1"'
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
    return f'"{os.path.abspath(sys.executable)}" "{script}" "%1"'


def _register_protocol(protocol: str, exe_path: str | None, silent: bool) -> bool:
    """Register a URL protocol handler under HKCU (no admin required)."""
    try:
        import winreg
    except ImportError:
        if not silent:
            print("Registry access requires Windows.", file=sys.stderr)
        return False

    command = _protocol_command(exe_path)
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"SOFTWARE\Classes\{protocol}") as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, f"URL:{APP_NAME}")
            winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(
            winreg.HKEY_CURRENT_USER, rf"SOFTWARE\Classes\{protocol}\shell\open\command"
        ) as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, command)
        return True
    except OSError as e:
        log.warning("%s:// registration failed: %s", protocol, safe_error(e))
        if not silent:
            print(f"{protocol}:// registration failed: {e}", file=sys.stderr)
        return False


def register_uri_scheme(exe_path: str | None = None, silent: bool = False) -> bool:
    """Register the eternalrp:// protocol handler for the current Windows user."""
    return _register_protocol("eternalrp", exe_path, silent)


def _valid_client_id(client_id) -> bool:
    """A Discord application id is a numeric snowflake. Anything else (the
    placeholder, a typo, a stray backslash) must never become part of a
    registry key path under HKCU\\Software\\Classes."""
    return re.fullmatch(r"[0-9]{15,25}", str(client_id or "").strip()) is not None


def register_discord_launch(
    client_id: str, exe_path: str | None = None, silent: bool = False
) -> bool:
    """Register discord-{client_id}:// protocol so Discord can launch the app on Join.

    This is the mechanism Discord uses when a user clicks "Join" on someone's
    Rich Presence.  Discord opens ``discord-{client_id}://join/{secret}`` and
    the OS launches the registered command with the URL as an argument.
    """
    if not _valid_client_id(client_id):
        log.warning("Not registering discord-<id>://: %r is not a Discord client id", client_id)
        if not silent:
            print(f"Not a Discord client id: {client_id!r}", file=sys.stderr)
        return False
    return _register_protocol(f"discord-{str(client_id).strip()}", exe_path, silent)


def _delete_key_tree(root, subkey: str) -> None:
    """Delete a registry key and all of its subkeys (winreg has no recursive
    delete). Missing keys are fine."""
    import winreg

    try:
        with winreg.OpenKey(root, subkey) as key:
            while True:
                try:
                    child = winreg.EnumKey(key, 0)
                except OSError:
                    break
                _delete_key_tree(root, rf"{subkey}\{child}")
    except FileNotFoundError:
        return
    try:
        winreg.DeleteKey(root, subkey)
    except FileNotFoundError:
        pass


def unregister_protocols(client_id: str = "") -> bool:
    """Remove the HKCU protocol handlers — the only uninstall story a portable
    exe has. Otherwise a deleted exe leaves dead eternalrp:// / discord-<id>://
    handlers that break every Listen Along link the user clicks."""
    try:
        import winreg
    except ImportError:
        return False

    ok = True
    protocols = ["eternalrp"]
    if _valid_client_id(client_id):
        protocols.append(f"discord-{str(client_id).strip()}")
    for protocol in protocols:
        try:
            _delete_key_tree(winreg.HKEY_CURRENT_USER, rf"SOFTWARE\Classes\{protocol}")
        except OSError as e:
            log.warning("Unregistering %s:// failed: %s", protocol, safe_error(e))
            ok = False
    return ok


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}"'
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
    return f'"{os.path.abspath(sys.executable)}" "{script}"'


def set_autostart(enabled: bool) -> bool:
    """Enable/disable launch at Windows sign-in via the HKCU Run key.

    HKCU keeps the no-elevation guardrail intact — no UAC prompt, ever."""
    try:
        import winreg
    except ImportError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, _autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError as e:
        log.warning("Autostart update failed: %s", safe_error(e))
        return False


def is_autostart_enabled() -> bool:
    try:
        import winreg
    except ImportError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            winreg.QueryValueEx(key, APP_NAME)
        return True
    except OSError:
        return False
