# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

import datetime
import email.utils
import math
import os
import re
import tempfile
import threading
import time

from app_info import APP_NAME, DEFAULT_SPOTIFY_REDIRECT_URI
from logger import get_logger, safe_error

from .base import BaseProvider, TrackInfo

log = get_logger("erp.spotify")


def _as_int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _image_url(album_info: dict) -> str | None:
    """Pick the ~300px album image (images[] is sorted largest first)."""
    images = [i for i in (album_info.get("images") or []) if isinstance(i, dict)]
    if not images:
        return None
    url = (images[1] if len(images) > 1 else images[0]).get("url")
    return url if isinstance(url, str) and url.startswith("https://") else None


def _api_error(exc: Exception) -> str:
    """A Spotify error as log text: its type and HTTP status only.

    spotipy's messages carry the request URL (a Listen Along search holds
    the host's track), the server's diagnostic and OAuth error bodies."""
    status = getattr(exc, "http_status", None)
    if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599:
        return f"{type(exc).__name__} (HTTP {status})"
    return type(exc).__name__


def _has_retry_after(headers) -> bool:
    try:
        return headers.get("Retry-After") is not None
    except AttributeError:
        return False


def _retry_after_seconds(headers, default: float = 30.0, cap: float = 3600.0) -> float:
    """Seconds to wait from a Retry-After header: a number of seconds or an
    HTTP date (bounded). A value that is missing, malformed, negative or not
    finite gets ``default``; a date already past, the minimum."""
    try:
        raw = str(headers.get("Retry-After")).strip()
    except AttributeError:
        return default
    try:
        value = float(raw)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(raw)
        except (TypeError, ValueError, IndexError):
            return default
        if when.tzinfo is None:  # RFC 9110 dates are GMT
            when = when.replace(tzinfo=datetime.UTC)
        value = max(0.0, (when - datetime.datetime.now(datetime.UTC)).total_seconds())
    if not math.isfinite(value) or value < 0:
        return default
    return min(max(value, 1.0), cap)


def _spotify_url(obj: dict) -> str | None:
    urls = obj.get("external_urls")
    url = urls.get("spotify") if isinstance(urls, dict) else None
    return url if isinstance(url, str) and url.startswith("https://") else None


class _SignInRequired(Exception):
    """No usable token is cached: the user has to sign in (again)."""


def _is_expired_grant(exc: Exception) -> bool:
    """True when only a new sign-in helps: spotipy's SpotifyOauthError for a
    refresh token Spotify no longer accepts (expired after six months, or
    revoked), or no usable token in the cache at all."""
    return isinstance(exc, _SignInRequired) or getattr(exc, "error", None) == "invalid_grant"


class _CachedTokenAuth:
    """auth_manager for API calls that never starts an interactive sign-in.

    spotipy's SpotifyOAuth.get_access_token() falls back to the browser flow
    when the cache has no usable token, and that flow waits for the callback
    on the calling thread: the poll thread (and Apple Music with it) or a
    Listen Along join. This returns the cached token, refreshing it when
    expired, or raises _SignInRequired; signing in is left to the worker.
    """

    def __init__(self, oauth):
        self.oauth = oauth

    def get_access_token(self, as_dict=False):
        token = self.oauth.validate_token(self.oauth.cache_handler.get_cached_token())
        if not token:
            raise _SignInRequired("Spotify sign-in required")
        return token if as_dict else token["access_token"]


# Network bounds for every Spotify request (seconds).
_REQUEST_TIMEOUT = 10


def _api_session():
    """requests session for API calls: one quick retry for 500/502/504 and
    never a sleep on Retry-After.

    urllib3 honours Retry-After for 413/429/503 regardless of the retried
    statuses, sleeping inside the request for as long as Spotify asks
    (minutes to hours) before ERP sees the error; get_now_playing applies
    the wait itself instead, without blocking the poll thread.
    """
    import requests
    from urllib3.util.retry import Retry

    retry = Retry(
        total=1,
        connect=None,
        read=False,
        status=1,
        status_forcelist=(500, 502, 504),
        allowed_methods=frozenset(["GET", "POST", "PUT", "DELETE"]),
        backoff_factor=0.3,
        respect_retry_after_header=False,
    )
    session = requests.Session()
    adapter = requests.adapters.HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


class SpotifyProvider(BaseProvider):
    """
    Reads now-playing from the Spotify Web API via spotipy + OAuth2.
    Requires SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET in config.
    """

    SCOPES = "user-read-currently-playing user-read-playback-state user-modify-playback-state"
    LATENCY_OFFSET_MS = 1500

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        redirect_uri: str = DEFAULT_SPOTIFY_REDIRECT_URI,
        interactive: bool = True,
    ):
        """``interactive=False`` never opens a browser sign-in: use it in a
        short-lived process (a Listen Along link) that would exit and leave
        a dead sign-in tab. Without a cached token it reports
        ``last_error == "init_failed"``."""
        self._interactive = interactive
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._sp = None
        self._auth = None
        self._auth_thread: threading.Thread | None = None
        self._auth_lock = threading.Lock()
        self._rate_limited_until = 0.0
        self.last_error: str | None = None
        self._init_client()

    def _new_client(self):
        import spotipy

        return spotipy.Spotify(
            auth_manager=_CachedTokenAuth(self._auth),
            requests_session=_api_session(),
            requests_timeout=_REQUEST_TIMEOUT,
        )

    @property
    def name(self) -> str:
        return "Spotify"

    def _token_cache_path(self) -> str:
        # Prefer a per-user location (not synced by OneDrive, not next to a
        # possibly shared exe). The token is a secret, so never fall back to
        # the app dir — use the per-user temp dir if LOCALAPPDATA is unusable.
        base = os.environ.get("LOCALAPPDATA", "")
        if base:
            cache_dir = os.path.join(base, APP_NAME)
            try:
                os.makedirs(cache_dir, exist_ok=True)
                return os.path.join(cache_dir, ".spotify_token_cache")
            except OSError as e:
                log.debug("LOCALAPPDATA cache dir unavailable: %s", safe_error(e))
        fallback_dir = os.path.join(tempfile.gettempdir(), APP_NAME)
        os.makedirs(fallback_dir, exist_ok=True)
        return os.path.join(fallback_dir, ".spotify_token_cache")

    def _init_client(self):
        if not self._client_id or not self._client_secret:
            self.last_error = "not_configured"
            return
        try:
            from spotipy.cache_handler import CacheFileHandler
            from spotipy.oauth2 import SpotifyOAuth

            auth = SpotifyOAuth(
                client_id=self._client_id,
                client_secret=self._client_secret,
                redirect_uri=self._redirect_uri,
                scope=self.SCOPES,
                cache_handler=CacheFileHandler(cache_path=self._token_cache_path()),
                open_browser=True,
                # Token refreshes otherwise wait on the network forever.
                requests_timeout=_REQUEST_TIMEOUT,
            )
            self._auth = auth
            usable = offline = False
            try:
                usable = bool(auth.validate_token(auth.cache_handler.get_cached_token()))
            except Exception as e:
                log.debug("Spotify cached-token validation failed: %s", _api_error(e))
                if _is_expired_grant(e):
                    self._discard_token()
                else:
                    # The refresh failed for a network reason (offline at
                    # boot). The token still works once the network is back;
                    # spotipy refreshes it on the next call, so don't open a
                    # sign-in page for it.
                    offline = True
            if usable or offline:
                self._sp = self._new_client()
                self.last_error = None
                log.debug("Spotify client initialized from cached token")
                return
            self._start_interactive_auth()
        except Exception as e:
            self._sp = None
            self.last_error = "init_failed"
            log.warning("Spotify init failed: %s", _api_error(e))

    def _start_interactive_auth(self):
        """Run the browser sign-in once, on a daemon worker.

        The flow blocks until the user finishes it, so it must never run on
        the caller's thread (the poll loop would freeze and take Apple Music
        down with it); the provider comes online when it completes.
        """
        if not self._interactive:
            self.last_error = "init_failed"
            log.info("Spotify is not signed in; sign in from the tray app")
            return
        with self._auth_lock:
            self.last_error = "auth_pending"
            if self._auth_thread is not None and self._auth_thread.is_alive():
                return
            self._auth_thread = threading.Thread(
                target=self._interactive_auth,
                args=(self._auth,),
                daemon=True,
                name="spotify-oauth",
            )
            self._auth_thread.start()

    def _discard_token(self):
        try:
            os.remove(self._auth.cache_handler.cache_path)
        except (AttributeError, OSError) as e:
            log.debug("Spotify token cache not removed: %s", safe_error(e))

    def _handle_api_error(self, e: Exception) -> bool:
        """Handle the Spotify errors that need more than a log line.

        Returns True when ``e`` was a rate limit or a 503 that says when to
        come back (Spotify polling pauses for Retry-After), or an expired
        sign-in (the token is discarded and the browser sign-in starts
        again); False for anything else.
        """
        status = getattr(e, "http_status", None)
        headers = getattr(e, "headers", None)
        if status == 429 or (status == 503 and _has_retry_after(headers)):
            wait = _retry_after_seconds(headers)
            self._rate_limited_until = time.monotonic() + wait
            log.warning("Spotify asked to wait (HTTP %d); pausing Spotify for %d s", status, wait)
            return True
        if _is_expired_grant(e):
            # Spotify refresh tokens expire six months after sign-in; retrying
            # the refresh never succeeds, so sign in again.
            log.warning("Spotify needs a new sign-in (%s)", type(e).__name__)
            self._sp = None
            self._discard_token()
            self._start_interactive_auth()
            return True
        return False

    def _interactive_auth(self, auth):
        try:
            log.info("Spotify authorization required — complete the sign-in in your browser")
            token = auth.get_access_token(as_dict=False)
            if token:
                self._sp = self._new_client()
                self.last_error = None
                log.info("Spotify authorized")
            else:
                self.last_error = "init_failed"
        except Exception as e:
            self.last_error = "init_failed"
            log.warning("Spotify interactive authorization failed: %s", _api_error(e))

    def get_now_playing(self) -> TrackInfo | None:
        if self._sp is None or time.monotonic() < self._rate_limited_until:
            return None
        try:
            return self._track_from_playback(self._sp.current_playback())
        except Exception as e:
            if not self._handle_api_error(e):
                log.debug("Spotify get_now_playing: %s", _api_error(e))
            return None

    @staticmethod
    def _track_from_playback(current) -> TrackInfo | None:
        """Map a GET /me/player response to TrackInfo, tolerating missing or
        mistyped fields (None for anything that is not a playable track)."""
        if not isinstance(current, dict):
            return None
        item = current.get("item")
        if not isinstance(item, dict):
            return None

        artists = [a for a in (item.get("artists") or []) if isinstance(a, dict)]
        first_artist = artists[0] if artists else {}
        album_info = item.get("album")
        if not isinstance(album_info, dict):
            album_info = {}

        progress_ms = _as_int(current.get("progress_ms"))
        duration_ms = _as_int(item.get("duration_ms"))
        return TrackInfo(
            title=str(item.get("name") or "Unknown"),
            artist=str(first_artist.get("name") or "Unknown Artist"),
            album=str(album_info.get("name") or ""),
            position_sec=progress_ms // 1000,
            duration_sec=(duration_ms // 1000) or None,
            is_playing=bool(current.get("is_playing")),
            # Spotify's CDN URLs are public: Discord fetches the art itself,
            # so the image is never downloaded or re-uploaded here.
            cover_url=_image_url(album_info),
            track_url=_spotify_url(item),
            artist_url=_spotify_url(first_artist),
        )

    def search_and_play(self, track: str, artist: str = "", position_ms: int = 0) -> bool:
        """Search for a track on Spotify and start playback on the active device.

        Args:
            track: Track title to search for.
            artist: Artist name for a more precise search.
            position_ms: Playback offset so the listener starts at the same
                         second as the host.
        """
        if self._sp is None:
            log.debug("search_and_play: Spotify client not initialised")
            self.last_error = "init_failed"
            return False
        if not (track or "").strip():
            self.last_error = "invalid_track"
            return False
        try:
            self.last_error = None
            matched = self._search_track(track, artist)
            if matched is None:
                log.debug("search_and_play: no match found for %r by %r", track, artist)
                self.last_error = "no_match"
                return False

            playback_kw = {"uris": [matched["uri"]]}
            adjusted_ms = max(0, position_ms + self.LATENCY_OFFSET_MS)
            duration_ms = matched.get("duration_ms") or 0
            if duration_ms and adjusted_ms >= duration_ms:
                # The host is at/past the end by the time the join lands;
                # start at the top instead of seeking beyond the track.
                adjusted_ms = 0
            if adjusted_ms:
                playback_kw["position_ms"] = adjusted_ms

            try:
                self._sp.start_playback(**playback_kw)
            except Exception as e:
                if self._handle_api_error(e):
                    self.last_error = "init_failed" if self._sp is None else "server_error"
                    return False
                code = getattr(e, "http_status", None)
                if code == 404:
                    log.debug("search_and_play: HTTP 404 — no active device")
                    self.last_error = "no_active_device"
                elif code == 403:
                    log.debug("search_and_play: HTTP 403 — Premium required")
                    self.last_error = "premium_required"
                elif code in (500, 502, 503, 504):
                    log.debug("search_and_play: Spotify server error: %s", _api_error(e))
                    self.last_error = "server_error"
                else:
                    err = str(e).lower()
                    if "no active device" in err or "player command failed" in err:
                        self.last_error = "no_active_device"
                    else:
                        self.last_error = f"playback_error_{code or 'unknown'}"
                    log.debug("search_and_play: playback failed: %s", _api_error(e))
                return False

            self.last_error = None
            log.info(
                "Spotify playback started: %s (offset %d ms)",
                matched.get("name", track),
                adjusted_ms,
            )
            return True
        except Exception as e:
            if self._handle_api_error(e):
                self.last_error = "init_failed" if self._sp is None else "server_error"
                return False
            log.warning("search_and_play failed: %s", _api_error(e))
            self.last_error = "unexpected_error"
            return False

    def _search_track(self, track: str, artist: str) -> dict | None:
        """Search Spotify with structured query first, then plain-text fallback."""
        norm_track = self._normalize(track) or track.lower().strip()
        norm_artist = self._normalize(artist) if artist else ""

        structured = f"track:{track}"
        if artist:
            structured += f" artist:{artist}"
        results = self._sp.search(q=structured, type="track", limit=5)
        items = results.get("tracks", {}).get("items", [])
        if items:
            matched = self._fuzzy_pick(items, track, artist)
            if matched:
                return matched
            log.debug("Structured search had %d results but no fuzzy match", len(items))

        plain = f"{norm_track} {norm_artist}".strip()
        log.debug("Falling back to plain search: %r", plain)
        results = self._sp.search(q=plain, type="track", limit=10)
        items = results.get("tracks", {}).get("items", [])
        if items:
            matched = self._fuzzy_pick(items, track, artist)
            if matched:
                return matched
        return None

    # The \b after each alternation stops prefix hits on ordinary words:
    # without it "… - Liverpool Sessions" stripped at "Live(rpool)" and
    # "… - Versions of Me" stripped at "Version(s)".
    _STRIP_SUFFIXES = re.compile(
        r"\s*[\-–—]\s*(single|deluxe|remaster(ed)?(\s*\d{4})?|bonus\s*track|"
        r"expanded|anniversary|live|remix|version|edition|"
        r"explicit|clean|mono|stereo|radio\s*edit|acoustic|"
        r"original\s*mix|extended|instrumental|interlude|skit)\b"
        r".*$",
        re.IGNORECASE,
    )
    _PAREN_NOISE = re.compile(
        r"\s*[\(\[](?:remaster(ed)?(\s*\d{4})?|deluxe(\s*edition)?|"
        r"single|bonus|expanded|anniversary(\s*edition)?|"
        r"live|remix|feat\.?[^)\]]*|ft\.?[^)\]]*|with\s+[^)\]]*|"
        r"version|edition|explicit|clean|mono|stereo|"
        r"radio\s*edit|acoustic|original\s*mix|extended|"
        r"instrumental|from\s+[^)\]]*|prod\.?\s*[^)\]]*)\b[^)\]]*[\)\]]",
        re.IGNORECASE,
    )

    @classmethod
    def _normalize(cls, text: str) -> str:
        """Strip common suffixes/parenthetical noise for fuzzy comparison."""
        text = cls._PAREN_NOISE.sub("", text)
        text = cls._STRIP_SUFFIXES.sub("", text)
        return text.strip().lower()

    @classmethod
    def _fuzzy_pick(cls, items: list, track: str, artist: str) -> dict | None:
        """Return the first search result whose title or artist partially
        matches the input, or ``None`` if nothing is close enough."""
        # A noise-only title ("(Live)") normalizes to "", and "" is a substring
        # of everything — which used to match an arbitrary track. Fall back to
        # the raw title, and refuse to match on nothing at all.
        track_norm = cls._normalize(track) or track.lower().strip()
        if not track_norm:
            return None
        artist_low = artist.lower().strip() if artist else ""
        for item in items:
            name_norm = cls._normalize(item.get("name", ""))
            item_artists = " ".join(a.get("name", "") for a in item.get("artists", [])).lower()
            title_ok = track_norm in name_norm or name_norm in track_norm
            artist_ok = not artist_low or artist_low in item_artists or item_artists in artist_low
            if title_ok and artist_ok:
                return item
        return None
