# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Tests for DiscordPresence's pure decision logic (clamping, debounce, seek,
reconnect resend, cover-upload backoff) using a fake RPC client — no Discord,
no network, no Windows APIs."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import presence as presence_mod  # noqa: E402
from presence import DiscordConnectionError, DiscordPresence, _fit_field  # noqa: E402
from providers.base import TrackInfo  # noqa: E402

PAD = "⠀"  # U+2800, the pad char used for 1-char fields


@pytest.fixture(autouse=True)
def no_catalog_network(monkeypatch):
    """Tests never reach the iTunes Search API; default to "not in catalog"."""
    calls = []
    monkeypatch.setattr(
        presence_mod, "lookup_itunes_catalog", lambda *a, **_k: calls.append(a) or {}
    )
    return calls


class FakeRPC:
    def __init__(self, client_id):
        self.client_id = client_id
        self.updates = []
        self.clears = 0
        self.fail_update = False
        self.fail_clear = False

    def connect(self):
        pass

    def close(self):
        pass

    def clear(self, pid=None):
        if self.fail_clear:
            raise OSError("pipe broken")
        self.clears += 1

    def update(self, **kw):
        if self.fail_update:
            raise OSError("pipe broken")
        self.updates.append(kw)


class RPCFactory:
    def __init__(self):
        self.instances = []

    def __call__(self, client_id):
        rpc = FakeRPC(client_id)
        self.instances.append(rpc)
        return rpc

    @property
    def last(self):
        return self.instances[-1]


def INLINE(job):
    """Run artwork jobs synchronously so tests see their result at once."""
    job()


def make_dp(cover_upload=False, media_runner=INLINE):
    factory = RPCFactory()
    dp = DiscordPresence(
        "123", cover_upload=cover_upload, rpc_factory=factory, media_runner=media_runner
    )
    dp.connect()
    return dp, factory


def track(
    title="Song Title",
    artist="Artist",
    album="Album",
    pos=10,
    cover=None,
    duration=None,
    **urls,
):
    return TrackInfo(
        title=title,
        artist=artist,
        album=album,
        position_sec=pos,
        duration_sec=duration,
        cover_art=cover,
        **urls,
    )


def test_fit_field_bounds():
    assert _fit_field("T" * 300) == "T" * 128
    assert _fit_field("X") == "X" + PAD
    assert _fit_field("") == "Unknown"
    assert _fit_field("   ") == "Unknown"
    assert _fit_field("OK") == "OK"


def test_long_fields_clamped_to_discord_limit():
    dp, factory = make_dp()
    dp.update(track(title="T" * 300, artist="A" * 300, album="B" * 300))
    kw = factory.last.updates[-1]
    assert len(kw["details"]) == 128
    assert len(kw["state"]) == 128
    assert len(kw["large_text"]) == 128


def test_one_char_title_preserved_not_unknown():
    dp, factory = make_dp()
    dp.update(track(title="X", artist="V"))
    kw = factory.last.updates[-1]
    assert kw["details"] == "X" + PAD
    assert kw["state"] == "by V"
    # The join secret carries the raw title, not the padded display string.
    assert "track=X&" in kw["join"]


def test_same_track_debounced():
    dp, factory = make_dp()
    dp.update(track())
    dp.update(track())
    assert len(factory.last.updates) == 1


def test_seek_triggers_resend_with_new_start():
    dp, factory = make_dp()
    dp.update(track(pos=10))
    dp.update(track(pos=100))
    updates = factory.last.updates
    assert len(updates) == 2
    assert updates[1]["start"] != updates[0]["start"]


def test_stale_presence_refreshes():
    dp, factory = make_dp()
    dp.update(track())
    dp._last_update_time -= dp._REFRESH_INTERVAL + 1
    dp.update(track())
    assert len(factory.last.updates) == 2


def test_start_backfilled_when_position_appears():
    dp, factory = make_dp()
    dp.update(track(pos=None))
    assert factory.last.updates[-1]["start"] is None
    dp.update(track(pos=5))
    assert factory.last.updates[-1]["start"] is not None


def test_reconnect_resends_current_track():
    dp, factory = make_dp()
    dp.update(track())
    factory.last.fail_clear = True  # dead pipe: disconnect drops it silently
    dp.disconnect()
    dp.connect()
    dp.update(track())
    assert len(factory.last.updates) == 1  # fresh client got the resend


def test_failed_send_is_retried_not_suppressed():
    dp, factory = make_dp()
    factory.last.fail_update = True
    with pytest.raises(DiscordConnectionError):
        dp.update(track())
    assert not dp.is_connected
    dp.connect()
    dp.update(track())
    assert len(factory.last.updates) == 1


def test_clear_detects_dead_pipe():
    dp, factory = make_dp()
    dp.update(track())
    factory.last.fail_clear = True
    dp.clear()
    assert not dp.is_connected


def test_clear_skipped_when_nothing_shown():
    dp, factory = make_dp()
    dp.clear()
    assert factory.last.clears == 0


def test_update_after_clear_resends_same_track():
    dp, factory = make_dp()
    dp.update(track())
    dp.clear()
    dp.update(track())
    assert len(factory.last.updates) == 2


def test_connect_failure_leaves_disconnected():
    class BoomFactory:
        def __call__(self, client_id):
            rpc = FakeRPC(client_id)
            rpc.connect = self._boom
            return rpc

        @staticmethod
        def _boom():
            raise OSError("no discord")

    dp = DiscordPresence("123", cover_upload=False, rpc_factory=BoomFactory())
    with pytest.raises(OSError):
        dp.connect()
    assert not dp.is_connected
    with pytest.raises(DiscordConnectionError):
        dp.update(track())


def test_small_image_paired_with_cover(monkeypatch):
    monkeypatch.setattr(
        presence_mod, "upload_cover_art", lambda b, **_k: "https://litter.example/a.jpg"
    )
    factory = RPCFactory()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=factory, media_runner=INLINE)
    dp.connect()
    dp.update(track(cover=b"img-bytes"), "Spotify")
    kw = factory.last.updates[-1]
    assert kw["large_image"] == "https://litter.example/a.jpg"
    assert kw["small_image"] == "apple_music"
    assert kw["small_text"] == "Spotify"


def test_no_small_text_without_cover():
    dp, factory = make_dp()
    dp.update(track(), "Spotify")
    kw = factory.last.updates[-1]
    assert kw["large_image"] == "apple_music"
    assert "small_text" not in kw and "small_image" not in kw


def test_upload_failure_backs_off_then_retries(monkeypatch):
    calls = []
    result = {"url": None}
    monkeypatch.setattr(
        presence_mod, "upload_cover_art", lambda b, **_k: calls.append(1) or result["url"]
    )
    factory = RPCFactory()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=factory, media_runner=INLINE)
    dp.connect()

    dp.update(track(cover=b"img"))
    assert len(calls) == 1
    assert factory.last.updates[-1]["large_image"] == "apple_music"  # fallback

    # Within the backoff window: no re-upload attempt even though a poll fires.
    result["url"] = "https://litter.example/b.jpg"
    dp._last_update_time = 0  # force a stale resend
    dp.update(track(cover=b"img"))
    assert len(calls) == 1

    # After the backoff window: retried and the real URL goes out.
    dp._cover_fail_at.clear()
    dp._last_update_time = 0
    dp.update(track(cover=b"img"))
    assert len(calls) == 2
    assert factory.last.updates[-1]["large_image"] == "https://litter.example/b.jpg"


def test_cover_cache_holds_multiple_albums(monkeypatch):
    calls = []
    monkeypatch.setattr(
        presence_mod,
        "upload_cover_art",
        lambda b, **_k: calls.append(b) or f"https://litter.example/{len(calls)}.jpg",
    )
    factory = RPCFactory()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=factory, media_runner=INLINE)
    dp.connect()
    # Alternating between two albums used to re-upload on every switch
    # (the old cache remembered only the single last hash).
    dp.update(track(title="One", cover=b"art-A"))
    dp.update(track(title="Two", cover=b"art-B"))
    dp.update(track(title="Three", cover=b"art-A"))
    dp.update(track(title="Four", cover=b"art-B"))
    assert len(calls) == 2


def test_cover_url_expires_with_host_ttl(monkeypatch):
    calls = []
    monkeypatch.setattr(
        presence_mod,
        "upload_cover_art",
        lambda b, **_k: calls.append(1) or f"https://litter.example/{len(calls)}.jpg",
    )
    factory = RPCFactory()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=factory, media_runner=INLINE)
    dp.connect()
    dp.update(track(cover=b"img"))
    assert len(calls) == 1
    # Age the cached URL past the host's 24h lifetime: it must re-upload
    # instead of handing Discord a dead link.
    h, (url, _at) = next(iter(dp._cover_cache.items()))
    dp._cover_cache[h] = (url, 0.0)
    dp._last_update_time = 0
    dp.update(track(cover=b"img"))
    assert len(calls) == 2


def test_listening_activity_type_sent():
    dp, factory = make_dp()
    dp.update(track())
    assert factory.last.updates[-1]["activity_type"] == 2


def test_activity_type_falls_back_on_old_pypresence():
    dp, factory = make_dp()

    real_update = factory.last.update

    def picky_update(**kw):
        if "activity_type" in kw:
            raise TypeError("update() got an unexpected keyword argument 'activity_type'")
        real_update(**kw)

    factory.last.update = picky_update
    dp.update(track())
    assert "activity_type" not in factory.last.updates[-1]
    assert dp.is_connected
    # Permanently remembered: the next track doesn't retry the bad kwarg.
    dp.update(track(title="Next Song"))
    assert "activity_type" not in factory.last.updates[-1]


def test_end_timestamp_with_duration():
    dp, factory = make_dp()
    dp.update(track(pos=30))
    assert "end" not in factory.last.updates[-1]  # no duration -> no end
    dp.update(track(title="Timed", pos=30, duration=200))
    kw = factory.last.updates[-1]
    assert kw["end"] == kw["start"] + 200


def test_no_end_without_position():
    dp, factory = make_dp()
    dp.update(track(pos=None, duration=200))
    assert "end" not in factory.last.updates[-1]


def test_transient_missing_cover_keeps_cache(monkeypatch):
    calls = []
    monkeypatch.setattr(
        presence_mod,
        "upload_cover_art",
        lambda b, **_k: calls.append(1) or "https://litter.example/c.jpg",
    )
    factory = RPCFactory()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=factory, media_runner=INLINE)
    dp.connect()
    dp.update(track(cover=b"img"))
    dp._last_update_time = 0
    dp.update(track(cover=None))  # e.g. one failed SMTC thumbnail read
    dp._last_update_time = 0
    dp.update(track(cover=b"img"))  # identical bytes return
    assert len(calls) == 1  # no redundant re-upload


def test_listening_card_shows_track_title_in_member_list():
    dp, factory = make_dp()
    dp.update(track())
    kw = factory.last.updates[-1]
    # 2 = Listening ("Listening to ..."), not 3 = Watching (PR #9) or the
    # default 0 = Playing that issue #8 reported.
    assert kw["activity_type"] == 2
    # 2 = Details: the member list reads "Listening to <title>" instead of
    # "Listening to EternalRichPresence".
    assert kw["status_display_type"] == 2


def test_pypresence_enums_are_passed_not_bare_ints(monkeypatch):
    # pypresence >= 4.5 does ``activity_type.value``; a bare int raised
    # AttributeError on every update and dropped the connection each poll.
    import enum
    import types

    class ActivityType(enum.IntEnum):
        LISTENING = 2

    class StatusDisplayType(enum.IntEnum):
        DETAILS = 2

    fake_types = types.ModuleType("pypresence.types")
    fake_types.ActivityType = ActivityType
    fake_types.StatusDisplayType = StatusDisplayType
    monkeypatch.setitem(sys.modules, "pypresence", types.ModuleType("pypresence"))
    monkeypatch.setitem(sys.modules, "pypresence.types", fake_types)

    dp, factory = make_dp()
    dp.update(track())
    kw = factory.last.updates[-1]
    assert kw["activity_type"] is ActivityType.LISTENING
    assert kw["status_display_type"] is StatusDisplayType.DETAILS


def test_unrelated_type_error_still_surfaces_as_connection_error():
    dp, factory = make_dp()

    def broken_update(**kw):
        raise TypeError("something else entirely")

    factory.last.update = broken_update
    for key in ("activity_type", "status_display_type"):
        dp._unsupported_kw.add(key)
    with pytest.raises(DiscordConnectionError):
        dp.update(track())


def test_discord_payload_rejection_keeps_connection():
    class ServerError(Exception):
        """Stand-in for pypresence.exceptions.ServerError."""

    dp, factory = make_dp()
    rpc = factory.last
    calls = []

    def rejecting_update(**kw):
        calls.append(kw)
        raise ServerError("Child 'activity' ... is invalid")

    rpc.update = rejecting_update
    dp.update(track())  # no DiscordConnectionError: the pipe is fine
    assert dp.is_connected
    assert len(factory.instances) == 1
    dp.update(track())  # debounced: not resent every poll
    assert len(calls) == 1


def test_newest_kwargs_dropped_first_on_older_pypresence():
    dp, factory = make_dp()
    real_update = factory.last.update
    seen = []

    def pypresence_4_5_update(**kw):
        seen.append(set(kw))
        if "details_url" in kw or "state_url" in kw:
            raise TypeError("update() got an unexpected keyword argument 'details_url'")
        real_update(**kw)

    factory.last.update = pypresence_4_5_update
    dp.update(track(track_url="https://open.spotify.com/track/x"))
    sent = factory.last.updates[-1]
    assert "activity_type" in sent and "status_display_type" in sent
    assert dp._unsupported_kw == {"details_url", "state_url"}


SPOTIFY_ART = "https://i.scdn.co/image/ab67616d00001e02aaaa"


def boom(*_a, **_k):
    raise AssertionError("must not be called")


def test_provider_cover_url_sent_without_upload_or_lookup(monkeypatch, no_catalog_network):
    monkeypatch.setattr(presence_mod, "upload_cover_art", boom)
    dp, factory = make_dp(cover_upload=True)
    dp.update(track(cover_url=SPOTIFY_ART), "Spotify")
    kw = factory.last.updates[-1]
    assert kw["large_image"] == SPOTIFY_ART
    assert kw["small_image"] == "apple_music" and kw["small_text"] == "Spotify"
    assert no_catalog_network == []


def test_cover_toggle_off_never_looks_up_or_uploads(monkeypatch, no_catalog_network):
    monkeypatch.setattr(presence_mod, "upload_cover_art", boom)
    dp, factory = make_dp(cover_upload=False)
    dp.update(
        track(
            cover=b"img",
            cover_url=SPOTIFY_ART,
            track_url="https://open.spotify.com/track/1",
        )
    )
    kw = factory.last.updates[-1]
    assert kw["large_image"] == "apple_music"
    assert no_catalog_network == []
    # Links the provider already had are not cover art and still go out.
    assert kw["details_url"] == "https://open.spotify.com/track/1"


def test_catalog_artwork_preferred_over_upload(monkeypatch):
    monkeypatch.setattr(presence_mod, "upload_cover_art", boom)
    hits = []
    found = {
        "cover_url": "https://is1-ssl.mzstatic.com/image/thumb/a/512x512bb.jpg",
        "track_url": "https://music.apple.com/us/album/x?i=1",
        "artist_url": "https://music.apple.com/us/artist/y/2",
    }
    monkeypatch.setattr(
        presence_mod, "lookup_itunes_catalog", lambda *a, **_k: hits.append(a) or found
    )
    dp, factory = make_dp(cover_upload=True)
    dp.update(track(cover=b"smtc-thumb"), "Apple Music")
    kw = factory.last.updates[-1]
    assert kw["large_image"] == found["cover_url"]
    assert kw["details_url"] == found["track_url"]
    assert kw["state_url"] == found["artist_url"]
    assert hits == [("Song Title", "Artist", "Album")]
    dp._last_update_time = 0
    dp.update(track(cover=b"smtc-thumb"), "Apple Music")
    assert len(hits) == 1  # cached per song


def test_catalog_miss_falls_back_to_upload(monkeypatch, no_catalog_network):
    monkeypatch.setattr(
        presence_mod, "upload_cover_art", lambda b, **_k: "https://litter.example/u.jpg"
    )
    dp, factory = make_dp(cover_upload=True)
    dp.update(track(cover=b"local-file-art"))
    assert factory.last.updates[-1]["large_image"] == "https://litter.example/u.jpg"
    dp._last_update_time = 0
    dp.update(track(cover=b"local-file-art"))
    assert len(no_catalog_network) == 1  # a miss is not re-asked every poll


def test_failed_catalog_lookup_is_retried_later(monkeypatch):
    calls = []
    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", lambda *a, **_k: calls.append(a))
    dp, factory = make_dp(cover_upload=True)
    dp.update(track())
    dp._last_update_time = 0
    dp.update(track())
    assert len(calls) == 1  # backed off, not hammered
    key = next(iter(dp._catalog_cache))
    dp._catalog_cache[key] = ({}, 0.0)  # retry window elapsed
    dp._last_update_time = 0
    dp.update(track())
    assert len(calls) == 2


def test_unusable_urls_are_dropped_not_truncated(monkeypatch):
    monkeypatch.setattr(presence_mod, "upload_cover_art", lambda b, **_k: None)
    dp, factory = make_dp(cover_upload=True)
    long_url = "https://i.scdn.co/" + "a" * 300
    dp.update(
        track(
            cover_url=long_url,
            track_url="http://insecure.example/track",
            artist_url="javascript:alert(1)",
        )
    )
    kw = factory.last.updates[-1]
    assert kw["large_image"] == "apple_music"
    assert "details_url" not in kw and "state_url" not in kw


def test_position_clamped_into_track_bounds():
    dp, factory = make_dp()
    dp.update(track(pos=-50, duration=200))
    kw = factory.last.updates[-1]
    assert kw["start"] <= presence_mod.time.time() + 1  # never in the future
    dp.update(track(title="Stale", pos=10_000, duration=200))
    kw = factory.last.updates[-1]
    assert kw["end"] - kw["start"] == 200
    assert kw["start"] >= presence_mod.time.time() - 201


class FakeLoop:
    def __init__(self):
        self.closed = False

    def is_running(self):
        return False

    def close(self):
        self.closed = True


def test_failed_connect_closes_pypresence_event_loops():
    made = []

    class LoopyRPC(FakeRPC):
        def __init__(self, client_id):
            super().__init__(client_id)
            self.loop = FakeLoop()  # Presence() makes one...
            made.append(self.loop)

        def connect(self):
            self.loop = FakeLoop()  # ...and connect() another
            made.append(self.loop)
            raise FileNotFoundError("Discord is not running")

    dp = DiscordPresence("123", cover_upload=False, rpc_factory=LoopyRPC)
    with pytest.raises(FileNotFoundError):
        dp.connect()
    assert len(made) == 2 and all(loop.closed for loop in made)


def test_successful_connect_closes_only_the_orphaned_loop():
    loops = {}

    class LoopyRPC(FakeRPC):
        def __init__(self, client_id):
            super().__init__(client_id)
            self.loop = loops.setdefault("init", FakeLoop())

        def connect(self):
            self.loop = loops.setdefault("live", FakeLoop())

        def close(self):
            raise OSError("pipe already gone")

    dp = DiscordPresence("123", cover_upload=False, rpc_factory=LoopyRPC)
    dp.connect()
    assert loops["init"].closed and not loops["live"].closed
    dp._drop_connection()  # close() failed, but the loop is still released
    assert loops["live"].closed


# --- live cover-art toggle vs. an in-flight poll (review finding 4) ----------

APPLE_FOUND = {
    "cover_url": "https://is1-ssl.mzstatic.com/image/thumb/a/512x512bb.jpg",
    "track_url": "https://music.apple.com/us/album/x?i=1",
    "artist_url": "https://music.apple.com/us/artist/y/2",
}


def test_toggle_off_during_lookup_discards_its_result(monkeypatch):
    dp, factory = make_dp(cover_upload=True)

    def lookup_while_user_opts_out(*key, **_k):
        dp.set_cover_upload(False)  # tray click lands while the request is out
        return APPLE_FOUND

    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", lookup_while_user_opts_out)
    monkeypatch.setattr(presence_mod, "upload_cover_art", boom)
    dp.update(track(cover=b"thumb"), "Apple Music")
    kw = factory.last.updates[-1]
    assert kw["large_image"] == "apple_music"
    assert "details_url" not in kw and "state_url" not in kw
    assert dp._catalog_cache == {}  # nothing from before the change is kept


class Deferred:
    """Media runner that holds jobs until the test runs them."""

    def __init__(self):
        self.jobs = []

    def __call__(self, job):
        self.jobs.append(job)

    def run_all(self):
        jobs, self.jobs = self.jobs, []
        for job in jobs:
            job()


def test_queued_lookup_is_not_admitted_after_opt_out(monkeypatch):
    calls = []
    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", lambda *a, **_k: calls.append(a))
    monkeypatch.setattr(presence_mod, "upload_cover_art", boom)
    runner = Deferred()
    dp, factory = make_dp(cover_upload=True, media_runner=runner)
    dp.update(track(cover=b"thumb"), "Apple Music")
    assert factory.last.updates[-1]["large_image"] == "apple_music"  # pending
    dp.set_cover_upload(False)
    runner.run_all()
    assert calls == []  # never sent to Apple
    dp._last_update_time = 0
    dp.update(track(cover=b"thumb"), "Apple Music")
    assert factory.last.updates[-1]["large_image"] == "apple_music"
    assert runner.jobs == []  # nothing new queued while off


def test_opt_out_between_resolution_and_send_sends_the_icon(monkeypatch):
    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", lambda *a, **_k: APPLE_FOUND)
    dp, factory = make_dp(cover_upload=True)
    real_resolve = dp._resolve_media

    def resolve_then_user_opts_out(t):
        result = real_resolve(t)
        dp.set_cover_upload(False)
        return result

    dp._resolve_media = resolve_then_user_opts_out
    dp.update(track(), "Apple Music")
    kw = factory.last.updates[-1]
    assert kw["large_image"] == "apple_music"
    assert "details_url" not in kw


def test_opt_out_keeps_provider_links_but_not_spotify_art():
    dp, factory = make_dp(cover_upload=True)
    t = track(cover_url=SPOTIFY_ART, track_url="https://open.spotify.com/track/1")
    dp.update(t, "Spotify")
    assert factory.last.updates[-1]["large_image"] == SPOTIFY_ART
    dp.set_cover_upload(False)
    dp.update(t, "Spotify")  # cover change forces an immediate resend
    kw = factory.last.updates[-1]
    assert kw["large_image"] == "apple_music"
    assert kw["details_url"] == "https://open.spotify.com/track/1"


def test_re_enabling_does_not_reuse_results_from_before(monkeypatch):
    calls = []
    monkeypatch.setattr(
        presence_mod, "lookup_itunes_catalog", lambda *a, **_k: calls.append(a) or APPLE_FOUND
    )
    dp, factory = make_dp(cover_upload=True)
    dp.update(track())
    dp.set_cover_upload(False)
    dp.set_cover_upload(True)
    dp._last_update_time = 0
    dp.update(track())
    assert len(calls) == 2
    assert factory.last.updates[-1]["large_image"] == APPLE_FOUND["cover_url"]


def test_one_job_per_song_while_pending(monkeypatch):
    runner = Deferred()
    dp, factory = make_dp(cover_upload=True, media_runner=runner)
    for _ in range(3):
        dp._last_update_time = 0
        dp.update(track())
    assert len(runner.jobs) == 1


def test_default_worker_resolves_off_the_poll_thread(monkeypatch):
    import threading

    release = threading.Event()
    seen_threads = []

    def slow_lookup(*key, **_k):
        seen_threads.append(threading.current_thread().name)
        release.wait(5)
        return APPLE_FOUND

    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", slow_lookup)
    factory = RPCFactory()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=factory)
    dp.connect()
    dp.update(track(), "Apple Music")  # returns while the lookup is pending
    assert factory.last.updates[-1]["large_image"] == "apple_music"
    release.set()
    for _ in range(100):
        with dp._media_lock:
            if not dp._media_pending:
                break
        presence_mod.time.sleep(0.01)
    dp.update(track(), "Apple Music")  # artwork changed: sent at once
    assert factory.last.updates[-1]["large_image"] == APPLE_FOUND["cover_url"]
    assert seen_threads == ["presence-media"]


def test_payload_never_carries_buttons_with_a_join_secret(monkeypatch):
    # Discord rejects an activity with both ("secrets cannot currently be
    # sent with buttons"); this app sends a join secret on every update.
    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", lambda *a, **_k: APPLE_FOUND)
    for cover_upload in (False, True):
        dp, factory = make_dp(cover_upload=cover_upload)
        dp.update(track(duration=200, cover=b"x", track_url="https://open.spotify.com/t"), "S")
        kw = factory.last.updates[-1]
        assert kw["join"]
        assert "buttons" not in kw


# --- handshake deadline (review finding 2), against the real pypresence -------


def _fake_discord(monkeypatch, answer):
    """Serve a Discord IPC Unix socket; ``answer(conn, frames)`` handles each
    connection (``frames`` collects what the client sent)."""
    import socket
    import tempfile
    import threading

    if sys.platform == "win32":
        pytest.skip("uses a Unix socket; Windows pipes need a live Discord")
    pytest.importorskip("pypresence")
    tmp = tempfile.mkdtemp(prefix="erp", dir="/tmp")  # short: AF_UNIX path limit
    path = os.path.join(tmp, "discord-ipc-0")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(8)
    held, frames = [], []

    def accept_forever():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            held.append(conn)
            threading.Thread(target=answer, args=(conn, frames), daemon=True).start()

    threading.Thread(target=accept_forever, daemon=True).start()
    monkeypatch.setenv("XDG_RUNTIME_DIR", tmp)
    return server, held, path, tmp, frames


@pytest.fixture
def silent_discord(monkeypatch):
    """A Discord IPC socket that accepts connections and never answers."""
    server, held, path, tmp, _ = _fake_discord(monkeypatch, lambda conn, frames: None)
    yield
    server.close()
    for conn in held:
        conn.close()
    try:
        os.remove(path)
        os.rmdir(tmp)
    except OSError:
        pass


def test_handshake_without_ready_gives_up_and_never_holds_the_lock(silent_discord, monkeypatch):
    import threading

    monkeypatch.setattr(DiscordPresence, "_HANDSHAKE_TIMEOUT", 1.0, raising=False)
    dp = DiscordPresence("123", cover_upload=False)
    outcome = []

    def connect():
        try:
            dp.connect()
            outcome.append("connected")
        except Exception as e:
            outcome.append(type(e).__name__)

    t = threading.Thread(target=connect, daemon=True)
    t.start()
    presence_mod.time.sleep(0.3)
    # A tray action during the handshake must not wait for it.
    cleared = threading.Thread(target=dp.clear, daemon=True)
    cleared.start()
    cleared.join(0.5)
    assert not cleared.is_alive()
    t.join(5)
    # Before the fix pypresence waited for READY forever, holding the lock.
    assert not t.is_alive()
    assert outcome and outcome[0] != "connected"
    assert not dp.is_connected


READY_DELAY = [0.0]
# Replaces the fake peer's handshake reply and its reply to commands.
PEER = {"ready": None, "reply": None}


@pytest.fixture
def answering_discord(monkeypatch):
    """A Discord IPC socket that completes the handshake and acks commands."""
    import json
    import struct

    def recv_frame(conn):
        header = b""
        while len(header) < 8:
            chunk = conn.recv(8 - len(header))
            if not chunk:
                return None
            header += chunk
        op, length = struct.unpack("<II", header)
        body = b""
        while len(body) < length:
            body += conn.recv(length - len(body))
        return op, json.loads(body)

    def send_frame(conn, payload):
        body = json.dumps(payload).encode()
        conn.sendall(struct.pack("<II", 1, len(body)) + body)

    def answer(conn, frames):
        try:
            if recv_frame(conn) is None:
                return
            presence_mod.time.sleep(READY_DELAY[0])
            ready = PEER["ready"] or {"cmd": "DISPATCH", "evt": "READY", "data": {"v": 1}}
            send_frame(conn, ready)
            while (frame := recv_frame(conn)) is not None:
                frames.append(frame)
                if frame[0] == 1:
                    ack = {"cmd": frame[1].get("cmd"), "evt": None, "data": {}}
                    send_frame(conn, PEER["reply"] or ack)
            frames.append(("eof", None))  # the client closed the connection
        except OSError:
            pass

    server, held, path, tmp, frames = _fake_discord(monkeypatch, answer)
    yield frames
    server.close()
    for conn in held:
        conn.close()
    try:
        os.remove(path)
        os.rmdir(tmp)
    except OSError:
        pass


def test_real_pypresence_connects_and_sends_a_listening_activity(answering_discord):
    dp = DiscordPresence("123", cover_upload=False)
    dp.connect()
    assert dp.is_connected
    dp.update(track(duration=200), "Spotify")
    activity = answering_discord[-1][1]["args"]["activity"]
    assert activity["type"] == 2 and activity["status_display_type"] == 2
    assert activity["secrets"]["join"].startswith("eternalrp://")
    assert "buttons" not in activity
    dp.disconnect()
    assert not dp.is_connected


# --- pending connects vs. disconnect, bounded discovery (review finding B) ---


class SlowConnectRPC(FakeRPC):
    """connect() blocks until released, like a pipe whose READY is late."""

    release = None

    def connect(self):
        SlowConnectRPC.release.wait(5)

    def close(self):
        self.closed = True


def test_connect_finishing_after_disconnect_publishes_nothing():
    import threading

    SlowConnectRPC.release = threading.Event()
    made = []

    def factory(cid):
        rpc = SlowConnectRPC(cid)
        made.append(rpc)
        return rpc

    dp = DiscordPresence("123", cover_upload=False, rpc_factory=factory)
    outcome = []

    def connect():
        try:
            dp.connect()
            outcome.append("returned")
        except Exception as e:
            outcome.append(type(e).__name__)

    t = threading.Thread(target=connect, daemon=True)
    t.start()
    presence_mod.time.sleep(0.2)
    dp.disconnect()  # the user quits/reconnects while READY is pending
    SlowConnectRPC.release.set()
    t.join(5)
    assert outcome == ["DiscordConnectionError"]
    assert not dp.is_connected
    assert getattr(made[0], "closed", False)


def test_synchronous_discovery_cannot_overrun_the_deadline(monkeypatch):
    """Pipe discovery that never ends on its own (it blocks until the test
    releases it, which happens only after connect() has returned): connect()
    must give up at its deadline instead of waiting for it.

    Nothing here is decided by a wall-clock margin, because a hosted CI
    runner once paused this test for over 4 s while the rest of its run was
    normal. The deadline is checked through the timeout connect() passes to
    the attempt thread's join(): it must be the configured one. That
    connect() gave up mid-discovery is decided by events: it raised
    TimeoutError while discovery was still blocked."""
    import faulthandler
    import threading
    import types

    deadline = 0.3
    entered, release = threading.Event(), threading.Event()
    joined, join_timeouts = threading.Event(), []

    class RecordingThread(threading.Thread):
        def join(self, timeout=None):
            join_timeouts.append(timeout)
            joined.set()
            super().join(timeout)

    # Only presence's threads record: the module sees a threading namespace
    # whose Thread is the recording subclass.
    monkeypatch.setattr(
        presence_mod,
        "threading",
        types.SimpleNamespace(**{**vars(threading), "Thread": RecordingThread}),
    )

    class BlockingDiscoveryRPC(FakeRPC):
        loop = None

        def update_event_loop(self, loop):
            self.loop = loop

        async def handshake(self):
            entered.set()
            release.wait(60)  # synchronous pipe discovery inside the coroutine

        def close(self):
            self.closed = True

    monkeypatch.setattr(DiscordPresence, "_HANDSHAKE_TIMEOUT", deadline)
    made = []
    dp = DiscordPresence(
        "123",
        cover_upload=False,
        rpc_factory=lambda cid: made.append(BlockingDiscoveryRPC(cid)) or made[-1],
    )
    outcome = []

    def connect():
        try:
            dp.connect()
            outcome.append("connected")
        except Exception as e:
            outcome.append(type(e))

    caller = threading.Thread(target=connect, daemon=True, name="test-connect")
    try:
        caller.start()
        assert joined.wait(30), "connect() never waited on its attempt thread"
        # The caller waits for the attempt for exactly the configured deadline.
        assert join_timeouts[0] == deadline
        # A watchdog only, not the check: generous, so a paused runner passes.
        caller.join(30)
        if caller.is_alive():
            faulthandler.dump_traceback(all_threads=True)  # where it is stuck
            pytest.fail("connect() is still waiting on a discovery that hasn't ended")
        assert outcome == [TimeoutError]
        # connect() gave up mid-discovery: discovery is reached (the attempt
        # thread may get there after the caller's deadline) and still blocked.
        assert entered.wait(30), "the attempt never reached discovery"
        assert not release.is_set() and dp._connecting.is_alive()
        # Only one attempt at a time: no pile-up of stuck discovery threads.
        with pytest.raises(DiscordConnectionError, match="still pending"):
            dp.connect()
    finally:
        release.set()
    dp._connecting.join(5)  # the late attempt finishes...
    assert not dp._connecting.is_alive()
    assert not dp.is_connected  # ...and publishes nothing
    assert made[0].closed
    assert len(made) == 1


def test_attempt_that_published_at_the_deadline_counts_as_connected(monkeypatch):
    # The attempt publishes, then is still finishing when the deadline
    # passes: connect() must report success, not a timeout while connected.
    monkeypatch.setattr(DiscordPresence, "_HANDSHAKE_TIMEOUT", 0.2)
    real_debug = presence_mod.log.debug

    def slow_after_publishing(msg, *args):
        if msg == "RPC handshake complete":
            presence_mod.time.sleep(0.5)
        real_debug(msg, *args)

    monkeypatch.setattr(presence_mod.log, "debug", slow_after_publishing)
    dp = DiscordPresence("123", cover_upload=False, rpc_factory=RPCFactory())
    dp.connect()
    assert dp.is_connected


def test_real_pypresence_late_ready_after_disconnect_is_not_published(answering_discord):
    import threading

    READY_DELAY[0] = 0.5
    try:
        dp = DiscordPresence("123", cover_upload=False)
        errors = []
        t = threading.Thread(target=lambda: errors.append(_attempt(dp.connect)), daemon=True)
        t.start()
        presence_mod.time.sleep(0.2)
        dp.disconnect()  # while READY is still on its way
        t.join(5)
        assert errors == ["DiscordConnectionError"]
        assert not dp.is_connected
        # The late connection was closed, never used: no activity was sent.
        for _ in range(100):
            if answering_discord:
                break
            presence_mod.time.sleep(0.02)
        assert [op for op, _ in answering_discord] == ["eof"]
    finally:
        READY_DELAY[0] = 0.0


def _attempt(fn):
    try:
        fn()
    except Exception as e:
        return type(e).__name__
    return None


# --- opt-out vs. the hand-off itself (review finding D) ------------------------


def test_opt_out_after_the_last_check_sends_no_lookup_or_upload(monkeypatch):
    """The toggle flips once the job has passed every earlier check and the
    connection is open: the real request must still not go out."""
    import socket
    import threading

    import utils

    received, conns = [], []
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            conns.append(conn)
            conn.settimeout(1)
            try:
                received.append(conn.recv(4096))
            except OSError:
                pass

    threading.Thread(target=serve, daemon=True).start()
    base = f"http://127.0.0.1:{srv.getsockname()[1]}"
    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", utils.lookup_itunes_catalog)
    monkeypatch.setattr(presence_mod, "upload_cover_art", utils.upload_cover_art)
    monkeypatch.setattr(utils, "_ITUNES_SEARCH_URL", base + "/search")
    monkeypatch.setattr(utils, "_UPLOAD_HOSTS", (dict(utils._UPLOAD_HOSTS[0], url=base + "/up"),))

    dp, factory = make_dp(cover_upload=True)
    real_connect = utils._GuardedHTTP.connect

    def connect_then_user_opts_out(self):
        real_connect(self)
        dp.set_cover_upload(False)  # tray click lands just before dispatch

    monkeypatch.setattr(utils._GuardedHTTP, "connect", connect_then_user_opts_out)
    dp.update(track(cover=b"\x89PNG\r\n\x1a\nart"), "Apple Music")
    presence_mod.time.sleep(0.3)
    srv.close()
    for conn in conns:
        conn.close()
    assert len(conns) == 1  # the lookup connected...
    assert all(not data for data in received)  # ...and sent nothing
    assert factory.last.updates[-1]["large_image"] == "apple_music"


# --- bounded artwork work (review finding E) ----------------------------------


def _held_lookup(monkeypatch):
    import threading

    release = threading.Event()
    calls = []

    def lookup(*key, **_k):
        calls.append(key)
        release.wait(5)
        return {}

    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", lookup)
    monkeypatch.setattr(presence_mod, "upload_cover_art", lambda b, **_k: None)
    return release, calls


def _wait(predicate, timeout=5.0):
    deadline = presence_mod.time.monotonic() + timeout
    while presence_mod.time.monotonic() < deadline:
        if predicate():
            return True
        presence_mod.time.sleep(0.01)
    return False


def _media_threads():
    import threading

    return [t for t in threading.enumerate() if t.name == "presence-media" and t.is_alive()]


def test_skipped_tracks_never_build_a_backlog(monkeypatch):
    release, calls = _held_lookup(monkeypatch)
    factory = RPCFactory()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=factory)
    dp.connect()
    dp.update(track(title="Song 0", cover=b"thumb0"), "Apple Music")
    assert _wait(lambda: len(calls) == 1)  # held open
    for i in range(1, 200):
        dp.update(track(title=f"Song {i}", cover=b"thumb%d" % i), "Apple Music")
    with dp._media_lock:
        assert dp._media_next[0][0][0] == "Song 199"  # only the newest waits
        assert len(dp._media_pending) == 2  # the running job and the newest
    release.set()
    assert _wait(lambda: len(calls) == 2)
    assert [key[0] for key in calls] == ["Song 0", "Song 199"]
    dp.disconnect()


def test_disconnect_stops_and_drains_the_worker(monkeypatch):
    release, calls = _held_lookup(monkeypatch)
    before = set(_media_threads())
    factory = RPCFactory()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=factory)
    dp.connect()
    dp.update(track(title="A", cover=b"a"), "Apple Music")
    assert _wait(lambda: len(calls) == 1)  # held open
    (worker,) = set(_media_threads()) - before
    dp.update(track(title="B", cover=b"b"), "Apple Music")
    dp.disconnect()
    with dp._media_lock:
        assert dp._media_next is None and not dp._media_pending
    release.set()
    worker.join(5)
    assert not worker.is_alive()  # the worker exits
    assert [key[0] for key in calls] == ["A"]  # B never started
    assert dp._catalog_cache == {}  # the in-flight result was discarded


def test_a_job_that_waited_too_long_is_dropped(monkeypatch):
    release, calls = _held_lookup(monkeypatch)
    monkeypatch.setattr(DiscordPresence, "_MEDIA_JOB_TTL", 0.1)
    factory = RPCFactory()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=factory)
    dp.connect()
    dp.update(track(title="A", cover=b"a"), "Apple Music")
    assert _wait(lambda: len(calls) == 1)  # held open
    dp.update(track(title="B", cover=b"b"), "Apple Music")
    presence_mod.time.sleep(0.3)
    release.set()
    assert _wait(lambda: not dp._media_pending)
    assert [key[0] for key in calls] == ["A"]
    dp.disconnect()


def test_update_while_disconnected_resolves_nothing(monkeypatch):
    runner = Deferred()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=RPCFactory(), media_runner=runner)
    with pytest.raises(DiscordConnectionError):
        dp.update(track(cover=b"thumb"), "Apple Music")
    assert runner.jobs == [] and not dp._media_pending


# --- final review, item 3: opt-out cancels uploads; no network wait under
# --- the toggle's lock --------------------------------------------------------


def test_opt_out_aborts_an_upload_whose_body_is_still_being_sent(monkeypatch):
    """The upload host reads the POST headers, then stops reading, so the
    sender blocks on a 12 MiB body. set_cover_upload(False) must abort it
    at once: the host never receives the rest of the body."""
    import socket
    import threading

    import utils

    body_len = 12 * 1024 * 1024
    got = {"headers": threading.Event(), "bytes": 0, "ended": threading.Event()}
    resume = threading.Event()
    srv = socket.socket()
    # A small receive window, as a distant host's would be: Windows'
    # loopback otherwise lets the paused host absorb the whole body.
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 64 * 1024)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def serve():
        conn, _ = srv.accept()
        with conn:
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(4096)
            got["headers"].set()
            resume.wait(10)  # paused: the client's send blocks
            conn.settimeout(5)
            try:
                while chunk := conn.recv(1 << 20):
                    got["bytes"] += len(chunk)
            except OSError:
                pass  # reset by the aborted client
            got["ended"].set()

    threading.Thread(target=serve, daemon=True).start()
    host = dict(utils._UPLOAD_HOSTS[0], url=f"http://127.0.0.1:{srv.getsockname()[1]}/up")
    monkeypatch.setattr(utils, "_UPLOAD_HOSTS", (host,))
    monkeypatch.setattr(presence_mod, "upload_cover_art", utils.upload_cover_art)
    factory = RPCFactory()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=factory)  # real worker
    dp.connect()
    dp.update(track(cover=b"\x89PNG\r\n\x1a\n" + b"x" * body_len), "Apple Music")
    assert got["headers"].wait(5)
    presence_mod.time.sleep(0.5)  # the body fills the socket buffers and blocks
    started = presence_mod.time.monotonic()
    dp.set_cover_upload(False)
    assert presence_mod.time.monotonic() - started < 0.2  # never waits on the network
    assert _wait(lambda: not dp._media_pending, timeout=3)  # the upload gave up
    resume.set()
    assert got["ended"].wait(10)
    srv.close()
    assert got["bytes"] < body_len - 1024 * 1024  # most of the body never left
    dp.disconnect()


class ReplyingRPC(FakeRPC):
    """Models pypresence: update() writes the frame with send_data(), then
    waits for Discord's reply (held until ``reply`` is set)."""

    def __init__(self, client_id):
        super().__init__(client_id)
        self.written = []
        self.reply = None

    def send_data(self, op, payload):
        self.written.append(payload)

    def update(self, **kw):
        self.send_data(1, kw)
        if self.reply is not None:
            self.reply.wait(5)
        self.updates.append(kw)


def test_opt_out_never_waits_for_a_slow_discord_reply(monkeypatch):
    import threading

    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", lambda *a, **_k: APPLE_FOUND)
    rpcs = []
    dp = DiscordPresence(
        "123",
        cover_upload=True,
        rpc_factory=lambda cid: rpcs.append(ReplyingRPC(cid)) or rpcs[-1],
        media_runner=INLINE,
    )
    dp.connect()
    rpc = rpcs[-1]
    dp.update(track(), "Apple Music")
    assert rpc.written[-1]["large_image"] == APPLE_FOUND["cover_url"]
    rpc.reply = threading.Event()  # Discord stops answering
    dp._last_update_time = 0
    sender = threading.Thread(target=dp.update, args=(track(), "Apple Music"), daemon=True)
    sender.start()
    assert _wait(lambda: len(rpc.written) == 2)
    started = presence_mod.time.monotonic()
    dp.set_cover_upload(False)
    assert presence_mod.time.monotonic() - started < 0.2
    rpc.reply.set()
    sender.join(5)
    dp.update(track(), "Apple Music")
    assert rpc.written[-1]["large_image"] == "apple_music"


def test_artwork_payload_withdrawn_when_opt_out_lands_before_the_write(monkeypatch):
    """The toggle flips after the payload was built from artwork but before
    it is written: the artwork version is never written; the same update
    goes out with the icon instead."""
    import threading

    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", lambda *a, **_k: APPLE_FOUND)
    rpcs = []
    dp = DiscordPresence(
        "123",
        cover_upload=True,
        rpc_factory=lambda cid: rpcs.append(ReplyingRPC(cid)) or rpcs[-1],
        media_runner=INLINE,
    )
    dp.connect()
    real_build = presence_mod.build_join_secret

    def build_then_user_opts_out(*args):
        # On another thread, bounded: a toggle that had to wait for this
        # update would fail the test instead of hanging it.
        toggle = threading.Thread(target=dp.set_cover_upload, args=(False,), daemon=True)
        toggle.start()
        toggle.join(2)
        return real_build(*args)

    monkeypatch.setattr(presence_mod, "build_join_secret", build_then_user_opts_out)
    dp.update(track(), "Apple Music")
    written = rpcs[-1].written
    assert [p["large_image"] for p in written] == ["apple_music"]
    assert "details_url" not in written[0]
    assert dp._last_cover_url_sent is None


def test_real_pypresence_withdraws_an_artwork_payload(answering_discord, monkeypatch):
    import threading

    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", lambda *a, **_k: APPLE_FOUND)
    dp = DiscordPresence("123", cover_upload=True, media_runner=INLINE)
    dp.connect()
    real_build = presence_mod.build_join_secret

    def build_then_user_opts_out(*args):
        # On another thread, bounded: a toggle that had to wait for this
        # update would fail the test instead of hanging it.
        toggle = threading.Thread(target=dp.set_cover_upload, args=(False,), daemon=True)
        toggle.start()
        toggle.join(2)
        return real_build(*args)

    monkeypatch.setattr(presence_mod, "build_join_secret", build_then_user_opts_out)
    dp.update(track(duration=200), "Apple Music")
    sent = [frame[1]["args"]["activity"] for frame in answering_discord if frame[0] == 1]
    assert [a["assets"]["large_image"] for a in sent] == ["apple_music"]
    assert "send_data" not in vars(dp._rpc)  # the per-call gate was removed
    dp.disconnect()


# --- final review, item 4: deadline covers resolving and connecting; bounded
# --- workers across reconnects ------------------------------------------------


def test_workers_stay_bounded_across_reconnects_while_requests_hang(monkeypatch):
    import threading

    release = threading.Event()
    calls = []

    def hung_lookup(*key, **_k):
        calls.append(key)
        release.wait(10)  # a request that ignores cancellation
        return {}

    monkeypatch.setattr(presence_mod, "lookup_itunes_catalog", hung_lookup)
    monkeypatch.setattr(presence_mod, "upload_cover_art", lambda b, **_k: None)
    before = set(_media_threads())
    factory = RPCFactory()
    dp = DiscordPresence("123", cover_upload=True, rpc_factory=factory)
    peak = 0
    try:
        for i in range(30):
            dp.connect()
            dp.update(track(title=f"Song {i}", cover=b"%d" % i), "Apple Music")
            presence_mod.time.sleep(0.01)
            peak = max(peak, len(set(_media_threads()) - before))
            dp._drop_connection()  # Discord flapping: no clear, no wait
        assert peak <= DiscordPresence._MEDIA_WORKERS_MAX
        assert dp._media_workers <= DiscordPresence._MEDIA_WORKERS_MAX
        # After the stall, a reconnect still gets its artwork resolved.
        release.set()
        dp.connect()
        dp.update(track(title="After", cover=b"after"), "Apple Music")
        assert _wait(lambda: any(key[0] == "After" for key in calls))
    finally:
        release.set()
        dp.disconnect()


# --- confirming review: Discord's own words never reach the log -------------

PEER_MARKER = "xyzzy-peer-marker"


@pytest.fixture
def erp_log():
    import logging

    lines = []

    class Collect(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    collector = Collect()
    watched = [logging.getLogger("erp"), logging.getLogger()]
    for target in watched:
        target.addHandler(collector)
    yield lines
    for target in watched:
        target.removeHandler(collector)


def _peer_text_in(text):
    return PEER_MARKER in text.lower()


def test_real_pypresence_rejection_message_stays_out_of_the_log(answering_discord, erp_log):
    rejection = {"code": 4000, "message": f"[{PEER_MARKER}] child activity invalid"}
    PEER["reply"] = {"cmd": "SET_ACTIVITY", "evt": "ERROR", "data": rejection}
    try:
        dp = DiscordPresence("123", cover_upload=False)
        dp.connect()
        dp.update(track(duration=200), "Spotify")  # Discord refuses it
        assert dp.is_connected  # a rejection keeps the connection
    finally:
        PEER["reply"] = None
    dp.disconnect()
    text = "\n".join(erp_log)
    assert "Discord rejected the presence update: ServerError" in text
    assert not _peer_text_in(text)


def test_real_pypresence_handshake_error_stays_out_of_log_and_exception(answering_discord, erp_log):
    PEER["ready"] = {"code": 4000, "message": f"{PEER_MARKER} invalid origin"}
    try:
        dp = DiscordPresence("123", cover_upload=False)
        with pytest.raises(DiscordConnectionError) as raised:
            dp.connect()
    finally:
        PEER["ready"] = None
    assert str(raised.value) == "Discord connection failed (DiscordError (code 4000))"
    assert not _peer_text_in(str(raised.value))
    assert not _peer_text_in("\n".join(erp_log))


def test_failed_update_keeps_the_peer_text_out_of_log_and_exception(erp_log):
    class PeerError(Exception):
        code = "4002"

    dp, factory = make_dp()

    def fail(**_kw):
        raise PeerError(f"Discord said {PEER_MARKER}")

    factory.last.update = fail
    with pytest.raises(DiscordConnectionError) as raised:
        dp.update(track(), "Spotify")
    assert str(raised.value) == "Discord RPC update failed (PeerError (code 4002))"
    assert not _peer_text_in("\n".join(erp_log))
    assert not _peer_text_in(str(raised.value))
