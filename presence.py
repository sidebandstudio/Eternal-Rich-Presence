# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

import asyncio
import hashlib
import inspect
import os
import re
import threading
import time
import uuid

from logger import get_logger, safe_error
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
            log.debug("Closing RPC event loop: %s", safe_error(e))


def _art_hash(cover_art) -> str | None:
    return hashlib.sha1(cover_art).hexdigest() if cover_art else None


def _public_links(track_url, artist_url) -> dict:
    return {
        "track_url": track_url if public_url_ok(track_url) else None,
        "artist_url": artist_url if public_url_ok(artist_url) else None,
    }


def _discard_rpc(rpc, *loops) -> None:
    """Tear down a client that will not be used: close its transport (while
    its loop can still process that) and its loops.

    pypresence's own close() closes the loop first and, off Windows, leaves
    the socket open, so its transport is closed directly; a client without
    one (a test fake) gets close().
    """
    writer = getattr(rpc, "sock_writer", None)
    loop = getattr(rpc, "loop", None)
    if writer is None:
        try:
            rpc.close()
        except Exception as e:
            log.debug("Closing discarded RPC client: %s", type(e).__name__)
    else:
        try:
            writer.close()
            if loop is not None and not loop.is_closed():
                loop.run_until_complete(asyncio.sleep(0))
        except Exception as e:
            log.debug("Closing RPC transport: %s", type(e).__name__)
    _close_loops(*loops, loop)


_DISCORD_CODE = re.compile(r"-?[0-9]{1,10}")


def _discord_error(exc: BaseException) -> str:
    """An error from talking to Discord as log text: its type and, when it
    has one that is an integer, Discord's error code. Never its message:
    pypresence puts the peer's own words there (ServerError, DiscordError)."""
    code = getattr(exc, "code", None)
    if isinstance(code, bool) or not _DISCORD_CODE.fullmatch(str(code)):
        return type(exc).__name__
    return f"{type(exc).__name__} (code {int(str(code))})"


class _ArtworkWithdrawn(Exception):
    """The cover-art setting changed before a payload carrying artwork was
    handed to Discord; it was not sent."""


class DiscordConnectionError(RuntimeError):
    """Raised when Discord RPC needs to be reconnected."""


class DiscordPresence:
    """Manages the Discord Rich Presence connection and per-track updates.

    Public methods are safe to call from both the poll thread and the tray
    callback thread: a re-entrant lock serializes all RPC access, so e.g. a
    Pause click cannot interleave with an in-flight update.
    """

    _REFRESH_INTERVAL = 30
    # pypresence bounds opening the pipe and each reply, but not the wait
    # for READY: a pipe that never answers held connect() (and the lock
    # every tray action needs) forever.
    _HANDSHAKE_TIMEOUT = 10.0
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
    # An artwork job that waited longer than this for the worker is dropped.
    _MEDIA_JOB_TTL = 15
    # Artwork worker threads alive at once, across any number of reconnects:
    # the current one and one still finishing a request from before.
    _MEDIA_WORKERS_MAX = 2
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
        media_runner=None,
    ):
        self._client_id = client_id
        self._asset_key = asset_key
        self._cover_upload = bool(cover_upload)
        # Test seam: builds the underlying RPC client (defaults to pypresence).
        self._rpc_factory = rpc_factory
        # Artwork lookups and uploads run off the poll thread. Test seam:
        # ``media_runner(job)`` runs a job (defaults to a worker thread).
        self._media_runner = media_runner
        # Guards the cover-art toggle, its generation, every media cache and
        # the worker's single job slot, so a lookup is admitted, and its
        # result kept, only under the setting that was in force when it was
        # decided.
        self._media_lock = threading.Lock()
        self._media_cond = threading.Condition(self._media_lock)
        self._media_next: tuple | None = None  # (job_key, job, queued_at)
        self._media_worker: object | None = None  # the live worker's token
        self._media_workers = 0  # worker threads alive
        # cancel() of every artwork request currently admitted to the network
        self._media_requests: set = set()
        self._media_generation = 0
        self._media_pending: set = set()
        self._rpc = None
        self._lock = threading.RLock()
        # Bumped by disconnect(): a connect that started earlier and finishes
        # later must close what it opened instead of publishing it.
        self._connect_epoch = 0
        self._connecting: threading.Thread | None = None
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
        """Live-apply the COVER_ART_UPLOAD privacy toggle from the tray.

        Once this returns, no lookup or upload starts, any that is running
        has had its connection aborted, and no payload carrying artwork is
        handed to Discord; results from before the change are discarded.
        It never waits on the network.
        """
        with self._media_lock:
            enabled = bool(enabled)
            if enabled == self._cover_upload:
                return
            self._cover_upload = enabled
            self._void_media()
            self._catalog_cache.clear()
            self._cover_cache.clear()
            self._cover_fail_at.clear()

    def _void_media(self) -> None:
        """Invalidate artwork work: bump the generation, forget pending jobs
        and abort every request on the network. Call with _media_lock held;
        cancel() never blocks."""
        self._media_generation += 1
        self._media_pending.clear()
        for cancel in self._media_requests:
            cancel()
        self._media_requests.clear()

    @property
    def is_connected(self) -> bool:
        return self._rpc is not None

    def _make_rpc(self):
        if self._rpc_factory is not None:
            return self._rpc_factory(self._client_id)
        from pypresence import Presence

        return Presence(self._client_id)

    def connect(self):
        """Connect to Discord within ``_HANDSHAKE_TIMEOUT``, all of it: pipe
        discovery (synchronous inside pypresence) as well as the handshake.

        The attempt runs on a helper thread, outside the lock, so Pause and
        Clear from the tray never wait on it. The client is published only
        if the attempt finishes in time and no disconnect() happened
        meanwhile; otherwise whatever it opened is closed when it ends.
        """
        with self._lock:
            if self._rpc is not None:
                return
            if self._connecting is not None and self._connecting.is_alive():
                raise DiscordConnectionError("An earlier connect attempt is still pending")
            epoch = self._connect_epoch
            attempt = {"error": None, "abandoned": False, "published": False}
            worker = threading.Thread(
                target=self._connect_attempt,
                args=(attempt, epoch),
                daemon=True,
                name="discord-connect",
            )
            self._connecting = worker
            worker.start()
        worker.join(self._HANDSHAKE_TIMEOUT)
        with self._lock:
            # Decided under the lock the attempt publishes under: either it
            # has published (success) or it never will.
            if not attempt["published"] and worker.is_alive():
                attempt["abandoned"] = True
                raise TimeoutError("Discord did not complete the handshake in time")
        if attempt["published"]:
            return
        error = attempt["error"]
        if isinstance(error, (OSError, DiscordConnectionError)):
            # Local failures (no pipe, a timeout) and our own text.
            raise error
        if error is not None:
            # pypresence's handshake errors carry Discord's message.
            raise DiscordConnectionError(
                f"Discord connection failed ({_discord_error(error)})"
            ) from error
        raise DiscordConnectionError("Disconnected while connecting")

    def _connect_attempt(self, attempt: dict, epoch: int) -> None:
        try:
            rpc = self._make_rpc()
            init_loop = getattr(rpc, "loop", None)
            try:
                self._handshake(rpc)
            except BaseException:
                _discard_rpc(rpc, init_loop)
                raise
            if getattr(rpc, "loop", None) is not init_loop:
                _close_loops(init_loop)
        except Exception as e:
            attempt["error"] = e
            return
        with self._lock:
            publish = (
                not attempt["abandoned"] and epoch == self._connect_epoch and self._rpc is None
            )
            if publish:
                self._rpc = rpc
                self._cleared = True
                # Discord dropped the activity along with the old connection,
                # so the debounce caches no longer reflect its state.
                self._reset_send_state()
                attempt["published"] = True
                log.debug("RPC handshake complete")
        if not publish:
            _discard_rpc(rpc)

    def _handshake(self, rpc) -> None:
        """pypresence's Presence.connect(), with the whole handshake (open,
        send, wait for READY) under one deadline."""
        handshake = getattr(rpc, "handshake", None)
        if not inspect.iscoroutinefunction(handshake) or not hasattr(rpc, "update_event_loop"):
            rpc.connect()  # not pypresence (test fakes): its own connect()
            return
        rpc.update_event_loop(asyncio.new_event_loop())
        rpc.loop.run_until_complete(asyncio.wait_for(handshake(), self._HANDSHAKE_TIMEOUT))

    def _reset_send_state(self):
        self._last_track_key = None
        self._last_cover_url_sent = None
        self._last_update_time = 0.0
        self._locked_start = None

    def disconnect(self):
        with self._lock:
            self._connect_epoch += 1  # a pending connect must not publish
            self._stop_media()
            rpc, self._rpc = self._rpc, None
            if rpc is None:
                return
            try:
                rpc.clear(pid=os.getpid())
                time.sleep(0.5)
            except Exception as e:
                log.debug("RPC disconnect clear: %s", _discord_error(e))
            try:
                rpc.close()
            except Exception as e:
                log.debug("RPC disconnect close: %s", _discord_error(e))
            _close_loops(getattr(rpc, "loop", None))
            self._reset_send_state()
            log.debug("RPC disconnected")

    def _drop_connection(self):
        """Discard a connection whose pipe is already dead (no clear attempt)."""
        with self._lock:
            self._stop_media()
            rpc, self._rpc = self._rpc, None
            if rpc is None:
                return
            try:
                rpc.close()
            except Exception as e:
                log.debug("RPC close after drop: %s", _discord_error(e))
            _close_loops(getattr(rpc, "loop", None))
            self._reset_send_state()

    def update(self, track: TrackInfo, provider_name: str = ""):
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
            # Never blocks: artwork not resolved yet is looked up (or
            # uploaded) on the media worker, and the static icon shows until
            # it is. Only while connected: disconnect() drains that work.
            cover_url, links, media_gen = self._resolve_media(track)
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

            provider_links = _public_links(track.track_url, track.artist_url)
            with self._media_lock:
                if media_gen != self._media_generation:
                    # The cover-art setting changed since the artwork was
                    # resolved: send the icon and only the provider's links.
                    cover_url = None
                    links = provider_links
                art_gen = self._media_generation
            cover_changed = cover_url != self._last_cover_url_sent
            stale = (now - self._last_update_time) >= self._REFRESH_INTERVAL
            if not (track_changed or seeked or cover_changed or stale):
                return

            # The join secret carries the raw title/artist (not the padded
            # display strings) so the listener's search matches the real track.
            join_secret = build_join_secret(title_raw, artist_raw, pos)

            def activity(cover_url, links) -> dict:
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
                # Type 2 (Listening) shows "Listening to ..." with a progress
                # bar instead of "Playing <app name>"; status_display_type 2
                # puts the track title, not the app name, in the member list.
                update_kw.update(_listening_kwargs())
                if locked_start is not None and track.duration_sec:
                    # With an end timestamp Discord shows a real progress bar.
                    update_kw["end"] = locked_start + int(track.duration_sec)
                # Discord only renders small_text when a small_image accompanies it.
                if provider_name and cover_url:
                    update_kw["small_image"] = self._asset_key
                    update_kw["small_text"] = provider_name
                return update_kw

            error = None
            try:
                try:
                    # Handed to Discord only if the cover setting is still
                    # art_gen's (see _send); the reply is awaited unlocked.
                    carries_art = cover_url is not None or links != provider_links
                    self._send(activity(cover_url, links), art_gen if carries_art else None)
                except _ArtworkWithdrawn:
                    # The opt-out landed while this was being built.
                    cover_url = None
                    self._send(activity(None, provider_links))
            except Exception as e:
                error = e
            if error is not None:
                if not _is_payload_rejection(error):
                    reason = _discord_error(error)
                    log.error("Discord RPC update failed: %s (track=%s)", reason, details)
                    self._drop_connection()
                    raise DiscordConnectionError(f"Discord RPC update failed ({reason})") from error
                # Discord refused this payload but the pipe is fine: keep the
                # connection and hold off until the next track or refresh,
                # instead of reconnecting every poll.
                log.warning(
                    "Discord rejected the presence update: %s (track=%s)",
                    _discord_error(error),
                    details,
                )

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

    def _send(self, update_kw: dict, art_gen: int | None = None) -> None:
        """rpc.update(), dropping kwarg tiers the installed pypresence lacks.

        With ``art_gen`` (the payload carries artwork or catalog links) the
        payload is handed to Discord only if the cover setting has not
        changed since: the check and pypresence's write (send_data, which
        only queues the frame on the pipe) happen under the lock
        set_cover_upload() takes, and the wait for Discord's reply happens
        outside it. Raises _ArtworkWithdrawn if the setting changed. A
        client without send_data (a test fake) is checked just before its
        update().
        """
        for key in self._unsupported_kw:
            update_kw.pop(key, None)
        while True:
            try:
                self._update(update_kw, art_gen)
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

    def _update(self, update_kw: dict, art_gen: int | None) -> None:
        rpc = self._rpc
        if art_gen is None:
            rpc.update(**update_kw)
            return
        write = getattr(rpc, "send_data", None)
        if write is None:
            with self._media_lock:
                if art_gen != self._media_generation:
                    raise _ArtworkWithdrawn
            rpc.update(**update_kw)
            return

        def gated_write(*args, **kwargs):
            with self._media_lock:
                if art_gen != self._media_generation:
                    raise _ArtworkWithdrawn
                return write(*args, **kwargs)

        rpc.send_data = gated_write  # this call only; callers hold _lock
        try:
            rpc.update(**update_kw)
        finally:
            del rpc.send_data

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
                log.debug("RPC clear failed, dropping connection: %s", _discord_error(e))
                self._drop_connection()

    def _resolve_media(self, track: TrackInfo) -> tuple[str | None, dict, int]:
        """Return (cover_url, {"track_url", "artist_url"}, generation).

        Cover art prefers a public URL Discord can fetch itself: the
        provider's own (Spotify), then Apple's catalog. Only when neither
        exists are the artwork bytes uploaded. Lookups and uploads happen on
        the media worker; until they finish this returns no cover. With the
        cover-art toggle off nothing is looked up or uploaded.
        """
        with self._media_lock:
            gen = self._media_generation
            if not self._cover_upload or public_url_ok(track.cover_url):
                cover = track.cover_url if self._cover_upload else None
                return cover, _public_links(track.track_url, track.artist_url), gen
            ready, cover_url, catalog = self._cached_media(track)
            job_key = (self._catalog_key(track), _art_hash(track.cover_art))
            submit = not ready and job_key not in self._media_pending
            if submit:
                self._media_pending.add(job_key)
        if submit:
            self._run_media_job(job_key, lambda: self._media_job(track, gen, job_key))
            with self._media_lock:
                if gen != self._media_generation:
                    return None, _public_links(track.track_url, track.artist_url), gen
                # An inline runner (tests) has already filled the caches.
                ready, cover_url, catalog = self._cached_media(track)
        links = _public_links(
            track.track_url or catalog.get("track_url"),
            track.artist_url or catalog.get("artist_url"),
        )
        return cover_url, links, gen

    @staticmethod
    def _catalog_key(track: TrackInfo):
        title = (track.title or "").strip()
        if not title or title == "Unknown":
            return None
        return (title, (track.artist or "").strip(), (track.album or "").strip())

    def _cached_media(self, track: TrackInfo) -> tuple[bool, str | None, dict]:
        """(ready, cover_url, catalog links) from the caches alone.

        ``ready`` is False while a lookup or upload is still worth doing.
        Call with ``_media_lock`` held.
        """
        now = time.time()
        catalog: dict = {}
        key = self._catalog_key(track)
        if key is not None:
            entry = self._catalog_cache.get(key)
            if entry is None or now >= entry[1]:
                return False, None, {}
            catalog = entry[0]
        if catalog.get("cover_url"):
            return True, catalog["cover_url"], catalog
        art_hash = _art_hash(track.cover_art)
        if art_hash is None:
            # Transient missing bytes (e.g. an SMTC thumbnail read timeout):
            # the upload cache is kept so identical art isn't re-uploaded.
            return True, None, catalog
        cached = self._cover_cache.get(art_hash)
        if cached is not None and (now - cached[1]) < self._COVER_URL_TTL:
            return True, cached[0], catalog
        if now < self._cover_fail_at.get(art_hash, 0.0):
            return True, None, catalog
        return False, None, catalog

    def _admitted(self, gen: int) -> bool:
        """Call with ``_media_lock`` held."""
        return self._cover_upload and gen == self._media_generation

    def _gate(self, gen: int, admitted: list):
        """The ``gate`` for a utils network call: lets the request out only
        if the cover setting is still the one in force at ``gen``, and
        registers its cancel() under the lock set_cover_upload() takes, so
        an opt-out either refuses the request or aborts it. Sending happens
        after the gate returns, outside the lock."""

        def gate(cancel) -> bool:
            with self._media_lock:
                if not self._admitted(gen):
                    return False
                self._media_requests.add(cancel)
                admitted.append(cancel)
                return True

        return gate

    def _media_job(self, track: TrackInfo, gen: int, job_key) -> None:
        """Look up, then if needed upload, the artwork for ``track``.

        Each network request is sent only through ``_gate(gen)``, and its
        result is dropped if the setting changed (or the presence
        disconnected) while it was in flight.
        """
        admitted: list = []  # cancel() of this job's requests
        try:
            key = self._catalog_key(track)
            with self._media_lock:
                if not self._admitted(gen):
                    return
                entry = self._catalog_cache.get(key) if key is not None else None
                need_lookup = key is not None and (entry is None or time.time() >= entry[1])
            if need_lookup:
                result = lookup_itunes_catalog(*key, gate=self._gate(gen, admitted))
                with self._media_lock:
                    if not self._admitted(gen):
                        return
                    self._store_catalog(key, result)

            with self._media_lock:
                if not self._admitted(gen):
                    return
                ready = self._cached_media(track)[0]
            if ready:
                return
            url = upload_cover_art(track.cover_art, gate=self._gate(gen, admitted))
            with self._media_lock:
                if self._admitted(gen):
                    self._store_upload(_art_hash(track.cover_art), url)
        finally:
            with self._media_lock:
                self._media_pending.discard(job_key)
                self._media_requests.difference_update(admitted)

    def _store_catalog(self, key, result) -> None:
        """Call with ``_media_lock`` held."""
        now = time.time()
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

    def _store_upload(self, art_hash: str, url: str | None) -> None:
        """Call with ``_media_lock`` held."""
        now = time.time()
        if url:
            self._cover_cache[art_hash] = (url, now)
            self._cover_fail_at.pop(art_hash, None)
            if len(self._cover_cache) > self._COVER_CACHE_MAX:
                oldest = min(self._cover_cache, key=lambda h: self._cover_cache[h][1])
                del self._cover_cache[oldest]
            log.debug("Cover art uploaded: %s", url)
            return
        # Don't hammer dead hosts every poll, but do retry eventually instead
        # of losing art for the whole album.
        self._cover_fail_at[art_hash] = now + self._UPLOAD_RETRY_INTERVAL
        log.warning(
            "Cover art upload failed (hash %s); retrying in %ds",
            art_hash[:8],
            self._UPLOAD_RETRY_INTERVAL,
        )

    def _run_media_job(self, job_key, job) -> None:
        """Hand ``job`` to the media worker.

        Only the newest job waits: one not yet started is replaced (its
        track and artwork bytes released), so a run of skipped tracks never
        builds a backlog.
        """
        if self._media_runner is not None:
            self._media_runner(job)
            return
        with self._media_cond:
            if self._media_next is not None:
                self._media_pending.discard(self._media_next[0])
            self._media_next = (job_key, job, time.monotonic())
            if self._media_worker is None and self._media_workers < self._MEDIA_WORKERS_MAX:
                token = object()
                self._media_worker = token
                self._media_workers += 1
                threading.Thread(
                    target=self._media_loop, args=(token,), daemon=True, name="presence-media"
                ).start()
            # Otherwise a worker from before a reconnect takes the job over
            # when its own request ends.
            self._media_cond.notify_all()

    def _stop_media(self) -> None:
        """Drop waiting artwork work, abort requests in flight and stop the
        worker (disconnect). The worker exits once its aborted request has
        returned; its result is discarded.
        """
        with self._media_cond:
            self._void_media()
            self._media_next = None
            self._media_worker = None
            self._media_cond.notify_all()

    def _media_loop(self, token) -> None:
        # Blocks on the condition when idle: no wakeups without work.
        try:
            while True:
                with self._media_cond:
                    while self._media_worker is token and self._media_next is None:
                        self._media_cond.wait()
                    if self._media_worker is None and self._media_next is not None:
                        # Reconnected while this (stopped) worker was busy
                        # and no new one could start: carry on as the worker.
                        self._media_worker = token
                    if self._media_worker is not token:
                        return
                    job_key, job, queued_at = self._media_next
                    self._media_next = None
                    if time.monotonic() - queued_at > self._MEDIA_JOB_TTL:
                        # Waited out a slow request; the next poll asks again.
                        self._media_pending.discard(job_key)
                        continue
                try:
                    job()
                except Exception as e:
                    log.debug("Artwork job failed: %s", type(e).__name__)
        finally:
            with self._media_cond:
                self._media_workers -= 1
                if self._media_worker is token:
                    self._media_worker = None
