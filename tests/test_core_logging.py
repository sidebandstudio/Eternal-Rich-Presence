# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""The core modules log exceptions only through logger.safe_error() (or
the listener's _safe_reason(), Spotify's _api_error(), or the exception's
type), and dependency loggers never reach the app log."""

import ast
import glob
import logging
import os

import pytest

import logger

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE_FILES = sorted(
    ["presence.py", "manager.py", "discord_events.py", "utils.py"]
    + [os.path.relpath(p, _REPO) for p in glob.glob(os.path.join(_REPO, "providers", "*.py"))]
)
_SANITISERS = ("safe_error", "_safe_reason", "_api_error", "_discord_error", "type")


def _bare_uses(node, name):
    """Uses of ``name`` in ``node`` outside a sanitiser call."""
    if isinstance(node, ast.Call) and getattr(node.func, "id", None) in _SANITISERS:
        return 0
    if isinstance(node, ast.Name) and node.id == name:
        return 1
    return sum(_bare_uses(child, name) for child in ast.iter_child_nodes(node))


def _log_calls(tree):
    for node in ast.walk(tree):
        func = getattr(node, "func", None)
        if isinstance(func, ast.Attribute) and getattr(func.value, "id", "") == "log":
            yield node


@pytest.mark.parametrize("file", CORE_FILES)
def test_core_logs_exceptions_only_through_safe_error(file):
    with open(os.path.join(_REPO, file), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for call in _log_calls(tree):
        where = f"{file}:{call.lineno}"
        assert call.func.attr != "exception", where
        assert not any(k.arg == "exc_info" for k in call.keywords), where
    # Every name an exception is caught as, and every name it is copied
    # into inside its handler (``error = e``), must not reach a log call bare.
    caught = set()
    for handler in ast.walk(tree):
        if isinstance(handler, ast.ExceptHandler) and handler.name:
            caught.add(handler.name)
            for node in ast.walk(handler):
                if isinstance(node, ast.Assign) and _bare_uses(node.value, handler.name):
                    caught.update(t.id for t in node.targets if isinstance(t, ast.Name))
    for call in _log_calls(tree):
        for name in caught:
            assert _bare_uses(call, name) == 0, f"{file}:{call.lineno} logs {name!r}"


@pytest.mark.parametrize("name", ["spotipy", "urllib3", "requests", "pypresence", "asyncio"])
@pytest.mark.parametrize("level", [logging.DEBUG, logging.INFO])
def test_dependency_loggers_never_reach_the_app_log(name, level, monkeypatch):
    records = []

    class Collect(logging.Handler):
        def emit(self, record):
            records.append(record)

    base = logger.get_logger()
    monkeypatch.setattr(base, "level", level)
    root = logging.getLogger()
    collector = Collect()
    for target in (base, root):
        target.addHandler(collector)
        monkeypatch.setattr(target, "level", level)
    try:
        dep = logging.getLogger(f"{name}.client")
        dep.error("GET https://api.example/v1/search?q=secret-title 503 body")
        dep.warning("Retrying (Retry(total=0)) after connection broken: secret-title")
        dep.debug("Starting new HTTPS connection: secret-title")
    finally:
        base.removeHandler(collector)
        root.removeHandler(collector)
    assert records == []


def test_discord_modules_never_log_discord_text_through_safe_error():
    """safe_error keeps plain words, and pypresence's ServerError and
    DiscordError messages are the peer's words: presence.py and
    discord_events.py log errors from Discord as their type and code only
    (presence.py's one safe_error is for its own asyncio loops)."""
    for file, allowed in (("presence.py", {"_close_loops"}), ("discord_events.py", set())):
        with open(os.path.join(_REPO, file), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef) or func.name in allowed:
                continue
            for call in ast.walk(func):
                name = getattr(getattr(call, "func", None), "id", None)
                assert name != "safe_error", f"{file}:{call.lineno} in {func.name}"
