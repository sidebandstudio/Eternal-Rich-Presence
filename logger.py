# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

import logging
import os
import re
import sys
import tempfile
import traceback
import unicodedata
from logging.handlers import RotatingFileHandler

from app_info import APP_NAME, app_root


def _is_writable_dir(path: str) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
        # pid-unique: two instances probing at once (double-clicked Join
        # links) must not race on the same file and misjudge the directory.
        probe_path = os.path.join(path, f".erp_write_test.{os.getpid()}")
        with open(probe_path, "w", encoding="utf-8") as handle:
            handle.write("ok")
        os.remove(probe_path)
        return True
    except OSError:
        return False


def _log_dir() -> str:
    # Per-user and away from the exe: a portable exe often sits in a synced
    # Downloads or Desktop folder, and the log holds listening history.
    # app_root() is the fallback for source
    # runs off Windows. An unset LOCALAPPDATA must not become a relative
    # "EternalRichPresence" directory in the current working directory.
    local = os.environ.get("LOCALAPPDATA", "")
    preferred = [
        os.path.join(local, APP_NAME) if local else "",
        app_root(),
        os.path.join(tempfile.gettempdir(), APP_NAME),
    ]
    for path in preferred:
        if path and _is_writable_dir(path):
            return path
    return app_root()


LOG_DIR = _log_dir()
LOG_PATH = os.path.join(LOG_DIR, "eternalrp.log")

# Rotation, as the README's privacy section states it (tests/test_docs.py
# checks the two agree).
_LOG_MAX_BYTES = 2 * 1024 * 1024
_LOG_BACKUPS = 3  # in whichever of _log_dir()'s folders the log is in
_FALLBACK_LOG_BACKUPS = 1  # eternalrp.log directly in the temp folder

_fmt = logging.Formatter(
    "%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


_DEPENDENCY_LOGGERS = ("spotipy", "urllib3", "requests", "pypresence", "asyncio")


def _configure_base_logger() -> logging.Logger:
    base = logging.getLogger("erp")
    if base.handlers:
        return base

    base.setLevel(logging.DEBUG)

    try:
        fh = RotatingFileHandler(
            LOG_PATH,
            maxBytes=_LOG_MAX_BYTES,
            backupCount=_LOG_BACKUPS,
            encoding="utf-8",
        )
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(_fmt)
        base.addHandler(fh)
    except OSError:
        fallback_path = os.path.join(tempfile.gettempdir(), "eternalrp.log")
        try:
            fh = RotatingFileHandler(
                fallback_path,
                maxBytes=_LOG_MAX_BYTES,
                backupCount=_FALLBACK_LOG_BACKUPS,
                encoding="utf-8",
            )
            fh.setLevel(logging.DEBUG)
            fh.setFormatter(_fmt)
            base.addHandler(fh)
            globals()["LOG_PATH"] = fallback_path
        except OSError:
            # Nowhere writable: run without a log file rather than crash at
            # import, before any error could even be shown.
            pass

    stream = sys.stderr if sys.stderr is not None else open(os.devnull, "w")
    ch = logging.StreamHandler(stream)
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("%(message)s"))
    base.addHandler(ch)
    base.propagate = False
    # Dependencies log request URLs, parameters, bodies and server replies
    # (spotipy logs every failed request with its query). They never get a
    # handler, here or through the root logger, whatever level the app log
    # is set to; what the app needs from them it logs itself, sanitised.
    for name in _DEPENDENCY_LOGGERS:
        dep = logging.getLogger(name)
        dep.addHandler(logging.NullHandler())
        dep.propagate = False
    return base


def get_log_path() -> str:
    """The log file actually in use.

    Prefer this over ``from logger import LOG_PATH``: the by-value import goes
    stale if handler setup falls back to the temp-dir path at runtime.
    """
    return LOG_PATH


def get_logger(name: str = "erp") -> logging.Logger:
    _configure_base_logger()
    return logging.getLogger(name)


_ERROR_TEXT_MAX = 200
# Secret-looking words: a long run of letters and digits mixed (API secrets,
# tokens, join secrets). Pure digits (Discord ids) and plain words survive.
_LONG_TOKEN = re.compile(r"[A-Za-z0-9_+-]{20,}")
_SECRET_WORD = re.compile(
    r"(?i)\b(token|secret|password|passwd|authorization|bearer|api[_-]?key)\b(\s*[:=]?\s*)\S+"
)


# A key that names a credential, quoted or bare, with its value: JSON
# ("access_token": "..."), Python reprs ({'client_secret': '...'},
# Foo(client_secret='...')) and key=value text. The value may be quoted
# (spaces and escaped quotes included) or a bare run up to a delimiter.
_SECRET_PAIR = re.compile(
    # the key, optionally quoted
    r"""(?i)(?<![\w-])(?P<q>['"]?)(?P<key>[\w-]*(?:secret|token|password|passwd"""
    r"""|authorization|bearer|api[_-]?key|refresh|cookie)[\w-]*|code)(?P=q)"""
    # the separator, then the value: a scheme and its credential, a quoted
    # string (escapes included, closing quote optional), or a bare run
    r"""(?P<sep>\s*[:=]\s*)(?:(?:bearer|basic)\s+\S+|'(?:\\.|[^'\\])*'?"""
    r"""|"(?:\\.|[^"\\])*"?|[^\s,;}\])&]+)"""
)


def _redact_pairs(text: str) -> str:
    return _SECRET_PAIR.sub(lambda m: f"{m['q']}{m['key']}{m['q']}{m['sep']}<redacted>", text)


def _redact_word(word: str) -> str:
    if "://" in word or any(c in word for c in "?&="):
        return "<redacted>"  # a URL, query string or key=value pair
    return _LONG_TOKEN.sub(
        lambda m: (
            "<redacted>"
            if any(c.isdigit() for c in m[0]) and any(c.isalpha() for c in m[0])
            else m[0]
        ),
        word,
    )


def safe_error(exc: BaseException, trace: bool = False) -> str:
    """An exception as log text: its type and a single-line, length-capped
    message with anything that looks like a URL or a secret removed.

    Exception text comes from dependencies and the network: it can hold a
    join link, a request URL with a token in it, or a multi-line server
    diagnostic. ``trace`` adds the stack frames (code locations and source
    lines only, never the message)."""
    words = " ".join(_redact_word(w) for w in _redact_pairs(str(exc)).split())
    words = _SECRET_WORD.sub(lambda m: m[1] + m[2] + "<redacted>", words)
    message = "".join(
        c.encode("unicode_escape").decode("ascii") if unicodedata.category(c) == "Cc" else c
        for c in words
    )
    if len(message) > _ERROR_TEXT_MAX:
        message = message[: _ERROR_TEXT_MAX - 1] + "…"
    text = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
    if trace and exc.__traceback__ is not None:
        frames = "".join(traceback.format_tb(exc.__traceback__)).rstrip()
        text += "\nTraceback (most recent call last):\n" + frames
    return text
