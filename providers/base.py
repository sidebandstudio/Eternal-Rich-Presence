# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class TrackInfo:
    """Normalized track metadata returned by any music provider."""

    title: str = "Unknown"
    artist: str = "Unknown Artist"
    album: str = ""
    position_sec: int | None = None
    duration_sec: int | None = None
    cover_art: bytes | None = None
    is_playing: bool = True
    # Public catalog URLs when the provider knows them (Spotify does). Discord
    # fetches an https cover URL itself, so nothing has to be uploaded.
    cover_url: str | None = None
    track_url: str | None = None
    artist_url: str | None = None


class BaseProvider(ABC):
    """Interface that every music provider must implement.

    ProviderManager drives provider selection entirely off get_now_playing();
    a provider signals "nothing to show" with None and may raise for a real
    fault (the manager grace-handles one hiccup, then surfaces the error).
    """

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def get_now_playing(self) -> TrackInfo | None: ...
