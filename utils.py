# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from app_info import (
    APP_NAME,
    DEFAULT_ASSET_KEY,
    DEFAULT_SPOTIFY_REDIRECT_URI,
    config_path,
)
from logger import get_logger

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


def read_config_values(path: str | None = None) -> dict:
    """Tolerantly read config.py, returning defaults for anything missing or
    broken. Used to preserve settings (e.g. the privacy toggles) across
    rewrites and to prefill the setup GUI."""
    values = dict(_CONFIG_DEFAULTS)
    path = path or config_path()
    if not os.path.isfile(path):
        return values
    ns: dict = {}
    try:
        with open(path, encoding="utf-8") as f:
            exec(compile(f.read(), path, "exec"), ns)
    except Exception as e:
        log.warning("config.py could not be read (%s); using defaults", e)
        return values
    for key, default in _CONFIG_DEFAULTS.items():
        if key in ns and ns[key] is not None:
            values[key] = bool(ns[key]) if isinstance(default, bool) else str(ns[key])
    return values


def update_config_values(path: str | None = None, **changes) -> str:
    """Rewrite config.py with ``changes`` applied on top of current values.

    Backs the tray quick-toggles: everything not being changed round-trips
    through read_config_values, so no key is ever silently dropped."""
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


def write_config_file(content: str, path: str | None = None) -> str:
    """Atomically write config.py (temp file + rename), returning its path.

    A crash mid-write must never leave a truncated config.py behind."""
    path = path or config_path()
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp_path, path)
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


# catbox/litterbox reject some non-browser User-Agents, so uploads use a
# browser-like UA. 0x0 accepts anything; keeping it uniform avoids three copies.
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
    timeout: float = 10.0,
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
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        # The response should be one short URL; cap the read so a misbehaving
        # host can't balloon memory.
        result = resp.read(1024).decode(errors="replace").strip()
    if result and validate(result):
        return result
    return None


def _valid_url(url: str, must_contain: str = "") -> bool:
    return url.startswith(("http://", "https://")) and len(url) < 500 and (must_contain in url)


# Cover-art upload hosts, tried in order. Expiring hosts come first so that
# "now playing" artwork is not permanently published; permanent catbox.moe is
# only the last-resort fallback.
_UPLOAD_HOSTS = (
    {
        "name": "litterbox.catbox.moe",
        "url": "https://litterbox.catbox.moe/resources/internals/api.php",
        "fields": {"reqtype": "fileupload", "time": "24h"},
        "file_field": "fileToUpload",
        # Litterbox serves uploads from litter.catbox.moe (NOT "litterbox").
        "validate": lambda u: _valid_url(u, "litter."),
    },
    {
        "name": "0x0.st",
        "url": "https://0x0.st",
        "fields": {"expires": "24"},
        "file_field": "file",
        "validate": lambda u: _valid_url(u, "0x0.st"),
    },
    {
        "name": "catbox.moe",
        "url": "https://catbox.moe/user/api.php",
        "fields": {"reqtype": "fileupload"},
        "file_field": "fileToUpload",
        "validate": lambda u: _valid_url(u, "catbox.moe"),
    },
)


def upload_cover_art(thumbnail_bytes: bytes) -> str | None:
    """Upload image bytes to a public host and return the URL, or None.

    Tries expiring hosts first (litterbox 24h, then 0x0 24h) and falls back to
    the permanent catbox.moe only if both fail.
    """
    if not thumbnail_bytes or len(thumbnail_bytes) > 20 * 1024 * 1024:
        return None
    content_type, ext = _detect_image_format(thumbnail_bytes)
    filename = f"cover.{ext}"

    for host in _UPLOAD_HOSTS:
        try:
            # Short per-host timeout: this runs on the poll thread, and three
            # dead hosts at 10s each used to stall presence updates for ~30s.
            url = _multipart_post(
                host["url"],
                host["fields"],
                host["file_field"],
                thumbnail_bytes,
                content_type,
                filename,
                host["validate"],
                timeout=6.0,
            )
            if url:
                log.debug("Cover uploaded via %s: %s", host["name"], url)
                return url
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:200] if e.fp else ""
            log.debug("%s upload HTTP %d: %s", host["name"], e.code, body or str(e))
        except Exception as e:
            log.debug("%s upload failed: %s", host["name"], e)

    log.warning("Cover art upload failed (all hosts tried)")
    return None


# Discord rejects the whole activity when an asset image or a details/state
# link is longer than 256 characters, so longer URLs are dropped, never cut.
_DISCORD_URL_MAX = 256


def public_url_ok(url) -> bool:
    """True for an https URL short enough for a Discord activity field."""
    return isinstance(url, str) and url.startswith("https://") and len(url) <= _DISCORD_URL_MAX


_ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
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


def lookup_itunes_catalog(title: str, artist: str, album: str = "") -> dict | None:
    """Find public artwork and links for a song via Apple's keyless iTunes
    Search API.

    Returns a dict with ``cover_url``/``track_url``/``artist_url`` (any may be
    None) on a match, ``{}`` when the catalog has no such song, and None when
    the lookup itself failed (offline, throttled), so callers can retry later.
    Only the title and artist are sent, to Apple.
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
        with urllib.request.urlopen(req, timeout=4) as resp:
            # A search page is a few KB; cap the read against a broken proxy.
            payload = json.loads(resp.read(512 * 1024).decode("utf-8", errors="replace"))
    except Exception as e:
        log.debug("iTunes catalog lookup failed: %s", e)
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
        log.warning("%s:// registration failed: %s", protocol, e)
        if not silent:
            print(f"{protocol}:// registration failed: {e}", file=sys.stderr)
        return False


def register_uri_scheme(exe_path: str | None = None, silent: bool = False) -> bool:
    """Register the eternalrp:// protocol handler for the current Windows user."""
    return _register_protocol("eternalrp", exe_path, silent)


def register_discord_launch(
    client_id: str, exe_path: str | None = None, silent: bool = False
) -> bool:
    """Register discord-{client_id}:// protocol so Discord can launch the app on Join.

    This is the mechanism Discord uses when a user clicks "Join" on someone's
    Rich Presence.  Discord opens ``discord-{client_id}://join/{secret}`` and
    the OS launches the registered command with the URL as an argument.
    """
    return _register_protocol(f"discord-{client_id}", exe_path, silent)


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
    if client_id:
        protocols.append(f"discord-{client_id}")
    for protocol in protocols:
        try:
            _delete_key_tree(winreg.HKEY_CURRENT_USER, rf"SOFTWARE\Classes\{protocol}")
        except OSError as e:
            log.warning("Unregistering %s:// failed: %s", protocol, e)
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
        log.warning("Autostart update failed: %s", e)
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
