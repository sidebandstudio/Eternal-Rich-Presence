# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Central application metadata and small shared helpers.

This module imports nothing from the rest of the project, so every other module
(logger, utils, providers, setup_gui, main) can import it without circular-import
risk. Keep it dependency-light.
"""

import os
import sys

APP_NAME = "EternalRichPresence"
APP_VERSION = "2.0.0"
APP_VERSION_FILE = "2.0.0.0"
APP_VERSION_DISPLAY = "2.0"

APP_AUTHOR = "Ali Younes (@whoisaldo)"
APP_REPO_URL = "https://github.com/sidebandstudio/Eternal-Rich-Presence"
APP_SUPPORT_EMAIL = "hello@sideband.studio"

DEFAULT_ASSET_KEY = "apple_music"

# Default Spotify OAuth redirect. Single source of truth for the literal that
# used to be repeated across main.py / setup_gui.py / config templates.
# Spotify's 2025 policy rejects "localhost" for new apps: redirect URIs must
# use an explicit loopback IP (or HTTPS), so the default is 127.0.0.1.
DEFAULT_SPOTIFY_REDIRECT_URI = "http://127.0.0.1:8888/callback"

# Canonical placeholder Client ID, used wherever code asks "is this config still
# unconfigured?" — defined once so the literal cannot drift across modules.
PLACEHOLDER_CLIENT_ID = "YOUR_DISCORD_CLIENT_ID"

# Official EternalRichPresence Discord app Client ID (Developer Portal > your app > OAuth2).
# A Discord application Client ID is a PUBLIC identifier (it is transmitted in
# everyone's Rich Presence), so it is safe to commit and ship. Do NOT store a
# Discord *client secret* next to it — this app neither has nor needs one.
# Set this before release so users get Discord preconfigured and never have to look it up.
EMBEDDED_CLIENT_ID = "1475237860218241064"


def app_root() -> str:
    """Absolute path to the application root.

    When frozen by PyInstaller this is the directory containing the executable;
    otherwise it is the directory containing this file (the repo root, since
    app_info.py lives there). Centralizes the frozen-aware path resolution that
    was previously reimplemented — with a subtle divergence — in five modules.
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def config_path() -> str:
    """Canonical location of config.py (beside the exe / repo root)."""
    return os.path.join(app_root(), "config.py")


def is_valid_client_id(value: object) -> bool:
    """True for a plausible Discord application id: 17-20 ASCII digits.

    Snowflakes are 64-bit, so never more than 20 digits, and every id issued
    after Discord's first month has at least 17. ``str.isdigit`` alone also
    accepts Unicode digits such as Arabic-Indic numerals or superscripts,
    which passed the old check and then failed to connect.
    """
    text = str(value).strip() if value is not None else ""
    return 17 <= len(text) <= 20 and text.isascii() and text.isdigit()


def config_load_error(path: str | None = None) -> str | None:
    """Name of the exception that stops config.py loading, or None when it
    loads or doesn't exist.

    Only the type name is returned, never the message: Python's messages can
    quote the file, so a secret whose quotes were removed by hand would show
    up in full in a NameError.
    """
    path = path or config_path()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            exec(compile(f.read(), path, "exec"), {})
    except Exception as e:
        return type(e).__name__
    return None
