# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

import hashlib
import os
import threading
import time
import uuid

from logger import get_logger
from providers.base import TrackInfo
from utils import build_join_secret, lookup_itunes_catalog, public_url_ok, upload_cover_art

log = get_logger("erp.presence")

# Discord rejects activity strings outside 2..128 characters. Overlong fields
# used to bounce the whole payload, which looked like a dead connection and
# caused reconnect churn for the entire track.
_FIELD_MIN = 2
_FIELD_MAX = 128
# U+2800 (Braille blank): renders blank but is not whitespace, so Discord
# neither trims nor rejects a padded field. Lets a real 1-char title ("X")
# display as itself instead of being replaced with "Unknown".
_PAD_CHAR = "⠀"


def _fit_field(text: str) -> str:
    """Clamp ``text`` into Discord's 2..128 char window for activity strings."""
    text = (text or "").strip() or "Unknown"
    if len(text) < _FIELD_MIN:
        text += _PAD_CHAR * (_FIELD_MIN - len(text))
    return text[:_FIELD_MAX]


def _listening_kwargs() -> dict:
    """Activity kwargs for a "Listening to <title>" card.

    pypresence >= 4.5 calls ``.value`` on these arguments, so a bare ``2``
    raised AttributeError on every update and the presence never appeared.
    Its own enums are passed when it has them; ints otherwise (a pypresence
    without the enums also lacks the kwargs, which update() then drops).
    """
    try:
        from pypresence.types import ActivityType, StatusDisplayType
    except ImportError:
        return {"activity_type": 2, "status_display_type": 2}
    return {
        "activity_type": ActivityType.LISTENING,
        "status_display_type": StatusDisplayType.DETAILS,
    }


def _is_payload_rejection(exc: Exception) -> bool:
    """True for pypresence's ServerError: Discord answered with an ERROR
    event, so the pipe is alive and only this payload was refused."""
    return any(cls.__name__ == "ServerError" for cls in type(exc).__mro__)


def _close_loops(*loops) -> None:
    """Close pypresence's private event loops.

    pypresence makes a new asyncio loop in Presence() and another in
    connect() and closes only the last, in close(). Every failed connect
    (Discord not running: one per poll) left two loops, each holding an IOCP
    handle and a socket pair on Windows, for the cyclic GC to find.
    """
    for loop in loops:
        try:
            if loop is not None and not loop.is_running():
                loop.close()
        except Exception as e:
            log.debug("Closing RPC event loop: %s", e)


class DiscordConnectionError(RuntimeError):
    """Raised when Discord RPC needs to be reconnected."""


class DiscordPresence:
    """Manages the Discord Rich Presence connection and per-track updates.

    Public methods are safe to call from both the poll thread and the tray
    callback thread: a re-entrant lock serializes all RPC access, so e.g. a
    Pause click cannot interleave with an in-flight update.
    """

    _REFRESH_INTERVAL = 30
    _SEEK_THRESHOLD = 5
    _UPLOAD_RETRY_INTERVAL = 60
    # litterbox uploads expire after 24h; refresh comfortably before that
    # so long sessions never hand Discord a dead image URL.
    _COVER_URL_TTL = 23 * 3600
    _COVER_CACHE_MAX = 32
    # iTunes Search allows ~20 calls/min: look each song up once, re-ask about
    # a catalog miss hourly and about a failed (offline) lookup after a minute.
    _CATALOG_MISS_TTL = 3600
    _CATALOG_RETRY_INTERVAL = 60
    _CATALOG_CACHE_MAX = 128
    # Optional update() kwargs, newest first: an older pypresence that rejects
    # a tier with TypeError gets it dropped for the rest of the session.
    _OPTIONAL_KW_TIERS = (
        ("details_url", "state_url"),
        ("activity_type", "status_display_type"),
    )

    def __init__(
        self,
        client_id: str,
        asset_key: str = "apple_music",
        cover_upload: bool = True,
        rpc_factory=None,
    ):
        self._client_id = client_id
        self._asset_key = asset_key
        self._cover_upload = cover_upload
        # Test seam: builds the underlying RPC client (defaults to pypresence).
        self._rpc_factory = rpc_factory
        self._rpc = None
        self._lock = threading.RLock()
        self._cleared = True
        # Unique per process: a shared literal party id would make every
        # installation of the app look like the same Discord party.
        self._party_id = f"eternal-{uuid.uuid4().hex[:12]}"
        self._last_track_key: str | None = None
        self._last_cover_url_sent: str | None = None
        # sha1 -> (url, uploaded_at): alternating albums no longer re-upload
        # identical art, and entries expire with the host's 24h URL lifetime.
        self._cover_cache: dict = {}
        self._cover_fail_at: dict = {}
        # (title, artist, album) -> (catalog links, valid_until)
        self._catalog_cache: dict = {}
        self._last_update_time: float = 0.0
        self._locked_start: int | None = None
        self._unsupported_kw: set = set()
        self.current_track: TrackInfo | None = None

    def set_cover_upload(self, enabled: bool) -> None:
        """Live-apply the COVER_ART_UPLOAD privacy toggle from the tray."""
        self._cover_upload = bool(enabled)

    @property
    def is_connected(self) -> bool:
        return self._rpc is not None

    def _make_rpc(self):
        if self._rpc_factory is not None:
            return self._rpc_factory(self._client_id)
        from pypresence import Presence

        return Presence(self._client_id)

    def connect(self):
        with self._lock:
            if self._rpc is not None:
                return
            # Publish the handle only after the handshake succeeds, so a failed
            # connect never leaves a half-initialized client behind.
            rpc = self._make_rpc()
            init_loop = getattr(rpc, "loop", None)
            try:
                rpc.connect()
            except Exception:
                _close_loops(init_loop, getattr(rpc, "loop", None))
                raise
            if getattr(rpc, "loop", None) is not init_loop:
                _close_loops(init_loop)
            self._rpc = rpc
            self._cleared = True
            # Discord dropped the activity along with the old connection, so
            # the debounce caches no longer reflect its state: force a resend.
            self._reset_send_state()
            log.debug("RPC handshake complete")

    def _reset_send_state(self):
        self._last_track_key = None
        self._last_cover_url_sent = None
        self._last_update_time = 0.0
        self._locked_start = None

    def disconnect(self):
        with self._lock:
            rpc, self._rpc = self._rpc, None
            if rpc is None:
                return
            try:
                rpc.clear(pid=os.getpid())
                time.sleep(0.5)
            except Exception as e:
                log.debug("RPC disconnect clear: %s", e)
            try:
                rpc.close()
            except Exception as e:
                log.debug("RPC disconnect close: %s", e)
            _close_loops(getattr(rpc, "loop", None))
            self._reset_send_state()
            log.debug("RPC disconnected")

    def _drop_connection(self):
        """Discard a connection whose pipe is already dead (no clear attempt)."""
        with self._lock:
            rpc, self._rpc = self._rpc, None
            if rpc is None:
                return
            try:
                rpc.close()
            except Exception as e:
                log.debug("RPC close after drop: %s", e)
            _close_loops(getattr(rpc, "loop", None))
            self._reset_send_state()

    def update(self, track: TrackInfo, provider_name: str = ""):
        # Resolve cover art and links (catalog lookup, maybe an upload) before
        # taking the lock, so slow network calls can't stall tray actions
        # like Pause or Reconnect.
        cover_url, links = self._resolve_media(track)

        title_raw = (track.title or "").strip() or "Unknown"
        artist_raw = (track.artist or "").strip() or "Unknown Artist"
        details = _fit_field(title_raw)
        state = _fit_field(f"by {artist_raw}")
        large_text = _fit_field(track.album or title_raw)
        # Album included: a same-titled track from a different album must
        # refresh large_text instead of riding the debounce.
        track_key = f"{details}|{state}|{large_text}"

        now = time.time()
        pos = max(0, int(track.position_sec)) if track.position_sec is not None else 0
        if track.duration_sec:
            # A stale provider timeline can run past the end; a start time
            # before (now - duration) would show a finished progress bar.
            pos = min(pos, int(track.duration_sec))
        computed_start = int(now - pos) if track.position_sec is not None else None

        with self._lock:
            if self._rpc is None:
                raise DiscordConnectionError("Discord RPC is not connected")
            self.current_track = track

            track_changed = track_key != self._last_track_key
            seeked = False
            if not track_changed and computed_start is not None:
                if self._locked_start is None:
                    # First poll with a usable position: adopt it so the
                    # elapsed timer isn't missing for the rest of the track.
                    seeked = True
                elif abs(computed_start - self._locked_start) > self._SEEK_THRESHOLD:
                    seeked = True
            locked_start = computed_start if (track_changed or seeked) else self._locked_start

            cover_changed = cover_url != self._last_cover_url_sent
            stale = (now - self._last_update_time) >= self._REFRESH_INTERVAL
            if not (track_changed or seeked or cover_changed or stale):
                return

            # The join secret carries the raw title/artist (not the padded
            # display strings) so the listener's search matches the real track.
            join_secret = build_join_secret(title_raw, artist_raw, pos)

            update_kw = dict(
                state=state,
                details=details,
                party_id=self._party_id,
                # One open slot is required for Discord to render the Join
                # button; the "1 of 2" count itself is cosmetic.
                party_size=[1, 2],
                join=join_secret,
                start=locked_start,
                large_image=cover_url if cover_url else self._asset_key,
                large_text=large_text,
            )
            # Clicking the title or artist opens its public catalog page.
            if links["track_url"]:
                update_kw["details_url"] = links["track_url"]
            if links["artist_url"]:
                update_kw["state_url"] = links["artist_url"]
            # Type 2 (Listening) shows "Listening to ..." with a progress bar
            # instead of "Playing <app name>"; status_display_type 2 puts the
            # track title, not the app name, in the member list (issue #8).
            update_kw.update(_listening_kwargs())
            if locked_start is not None and track.duration_sec:
                # With an end timestamp Discord shows a real progress bar.
                update_kw["end"] = locked_start + int(track.duration_sec)
            # Discord only renders small_text when a small_image accompanies it.
            if provider_name and cover_url:
                update_kw["small_image"] = self._asset_key
                update_kw["small_text"] = provider_name

            try:
                self._send(update_kw)
            except Exception as e:
                if not _is_payload_rejection(e):
                    log.error("Discord RPC update failed: %s (track=%s)", e, details, exc_info=True)
                    self._drop_connection()
                    raise DiscordConnectionError(str(e)) from e
                # Discord refused this payload but the pipe is fine: keep the
                # connection and hold off until the next track or refresh,
                # instead of reconnecting every poll.
                log.warning("Discord rejected the presence update: %s (track=%s)", e, details)

            # Commit debounce state only once Discord answered (accepted or
            # refused), so a dead-pipe send is retried next poll instead of
            # suppressed for 30s.
            if track_changed:
                log.info("Now playing: %s — %s", details, artist_raw)
            self._last_track_key = track_key
            self._locked_start = locked_start
            self._last_cover_url_sent = cover_url
            self._last_update_time = now
            self._cleared = False

    def _send(self, update_kw: dict) -> None:
        """rpc.update(), dropping kwarg tiers the installed pypresence lacks."""
        for key in self._unsupported_kw:
            update_kw.pop(key, None)
        while True:
            try:
                self._rpc.update(**update_kw)
                return
            except TypeError:
                tier = next(
                    (t for t in self._OPTIONAL_KW_TIERS if any(k in update_kw for k in t)),
                    None,
                )
                if tier is None:
                    raise
                for key in tier:
                    update_kw.pop(key, None)
                self._unsupported_kw.update(tier)
                log.info("Installed pypresence lacks %s; sending without them", ", ".join(tier))

    def clear(self):
        with self._lock:
            # Nulling _last_track_key is what guarantees the next update() for
            # the same track re-fires; the cover caches are intentionally left
            # so a resume of identical art doesn't trigger a redundant upload.
            self.current_track = None
            self._last_track_key = None
            self._locked_start = None
            if self._rpc is None or self._cleared:
                return
            try:
                self._rpc.clear(pid=os.getpid())
                self._cleared = True
            except Exception as e:
                # A failed clear means the pipe is gone. Drop the handle so the
                # poll loop reconnects instead of showing Connected forever.
                log.debug("RPC clear failed, dropping connection: %s", e)
                self._drop_connection()

    def _resolve_media(self, track: TrackInfo) -> tuple[str | None, dict]:
        """Return (cover_url, {"track_url", "artist_url"}) for ``track``.

        Cover art prefers a public URL Discord can fetch itself: the
        provider's own (Spotify), then Apple's catalog. Only when neither
        exists are the artwork bytes uploaded. With the cover-art toggle off
        nothing is looked up or uploaded, and the static app icon is shown.
        """
        links = {"track_url": track.track_url, "artist_url": track.artist_url}
        cover_url = None
        if self._cover_upload:
            if public_url_ok(track.cover_url):
                cover_url = track.cover_url
            else:
                catalog = self._lookup_catalog(track)
                for key in links:
                    links[key] = links[key] or catalog.get(key)
                cover_url = catalog.get("cover_url") or self._resolve_cover(track.cover_art)
        return cover_url, {k: (v if public_url_ok(v) else None) for k, v in links.items()}

    def _lookup_catalog(self, track: TrackInfo) -> dict:
        title = (track.title or "").strip()
        if not title or title == "Unknown":
            return {}
        key = (title, (track.artist or "").strip(), (track.album or "").strip())
        now = time.time()
        cached = self._catalog_cache.get(key)
        if cached is not None and now < cached[1]:
            return cached[0]

        result = lookup_itunes_catalog(*key)
        if result is None:
            result, valid_until = {}, now + self._CATALOG_RETRY_INTERVAL
        elif not result:
            valid_until = now + self._CATALOG_MISS_TTL
        else:
            valid_until = float("inf")
        self._catalog_cache.pop(key, None)
        self._catalog_cache[key] = (result, valid_until)
        if len(self._catalog_cache) > self._CATALOG_CACHE_MAX:
            del self._catalog_cache[next(iter(self._catalog_cache))]
        return result

    def _resolve_cover(self, cover_art: bytes | None) -> str | None:
        """Upload path: last resort when no public artwork URL exists."""
        if not self._cover_upload:
            return None
        if not cover_art:
            # Transient missing bytes (e.g. an SMTC thumbnail read timeout):
            # keep the cache so identical art isn't re-uploaded when it returns.
            return None
        thumb_hash = hashlib.sha1(cover_art).hexdigest()
        now = time.time()

        cached = self._cover_cache.get(thumb_hash)
        if cached is not None and (now - cached[1]) < self._COVER_URL_TTL:
            return cached[0]
        if now < self._cover_fail_at.get(thumb_hash, 0.0):
            return None

        url = upload_cover_art(cover_art)
        if url:
            self._cover_cache[thumb_hash] = (url, now)
            self._cover_fail_at.pop(thumb_hash, None)
            if len(self._cover_cache) > self._COVER_CACHE_MAX:
                oldest = min(self._cover_cache, key=lambda h: self._cover_cache[h][1])
                del self._cover_cache[oldest]
            log.debug("Cover art uploaded: %s", url)
            return url
        # Don't hammer dead hosts every poll, but do retry eventually instead
        # of losing art for the whole album.
        self._cover_fail_at[thumb_hash] = now + self._UPLOAD_RETRY_INTERVAL
        log.warning(
            "Cover art upload failed (hash %s); retrying in %ds",
            thumb_hash[:8],
            self._UPLOAD_RETRY_INTERVAL,
        )
        return None
