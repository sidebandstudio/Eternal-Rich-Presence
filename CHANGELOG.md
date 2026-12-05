# Changelog

All notable changes to EternalRichPresence are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.0.0] - Unreleased

The first release since 1.0.0-beta. Discord shows a proper "Listening to"
card instead of "Playing EternalRichPresence", Spotify keeps working under
Spotify's 2026 rules, and album art is no longer uploaded to a permanent
public host.

### What you need to do

- **Spotify users: sign in again.** The sign-in token moved to
  `%LOCALAPPDATA%\EternalRichPresence`, and Spotify now ends every sign-in
  after six months. When your browser opens a Spotify page, approve it.
- **Spotify app settings.** Your Spotify app's redirect URI must be
  `http://127.0.0.1:8888/callback`; Spotify no longer accepts `localhost`.
  Spotify also now requires the app's owner to have Premium. See
  [Spotify setup](https://github.com/sidebandstudio/Eternal-Rich-Presence#spotify-setup).
- **Clean up next to the old exe.** 1.0 kept `eternalrp.log` and
  `.spotify_token_cache` beside the exe. Delete both; the token file is a
  credential. `Apple_Music_Icon.png` is no longer needed either.
- **New log location:** `%LOCALAPPDATA%\EternalRichPresence\eternalrp.log`,
  or tray > Dev > Open Log File.
- **Running from source:** Python 3.11 or newer is now required. Run
  `pip install -r requirements.txt` again.

Your existing `config.py` keeps working. If it holds your own Discord
application id, the app keeps using it.

### Added

- A built-in Discord application, so there is no Client ID to create or paste.
- A settings window (tray > Dev > Open Setup) for Spotify and privacy
  options, with every field checked before saving.
- Command-line options for support, such as `--print-paths` and `--clear`.
  In the exe they show their output in a message box. See the README.
- The card shows "Listening to" with a progress bar, your member-list status
  shows the song title, and the title and artist link to the song's catalog
  page when it's found.
- Album art from public catalog addresses: Spotify's own image, or Apple's
  iTunes Search for Apple Music and iTunes. Uploading the image is now only
  the last resort.
- A Settings menu in the tray with Start with Windows, Show Album Art and
  Auto-Accept Join Requests, plus the same privacy switches in the setup
  window and as `COVER_ART_UPLOAD` and `AUTO_ACCEPT_JOIN_REQUESTS` in
  `config.py`.
- Only one copy runs at a time; a second launch says the app is already
  running.
- A new app icon.
- The setup window and tray icon are sharp on high-DPI screens.
- Releases ship with `SHA256SUMS.txt` so you can check the download.

### Changed

- Album art that has to be uploaded goes only to Litterbox, which deletes it
  after 24 hours. The permanent catbox.moe fallback and the 0x0.st host are
  gone.
- The log moved to `%LOCALAPPDATA%\EternalRichPresence`, out of folders
  such as Downloads or Desktop that are often synced to the cloud. It holds
  your listening history. Only if that folder can't be used does it fall
  back to the folder of the exe, which may be synced.
- The Spotify sign-in token moved to the same per-user folder.
- Dev > Open Config File opens `config.py` in Notepad.
- The app checks for music less often after two minutes with nothing
  playing, to keep idle CPU use down.
- Album art is looked up in the background, so the card appears at once
  and its artwork follows a moment later.

### Fixed

- Discord showed "Playing EternalRichPresence", like a game
  ([#8](https://github.com/sidebandstudio/Eternal-Rich-Presence/issues/8)). Newer
  versions of the pypresence library rejected the activity type the app
  sent, so every update failed and the connection was rebuilt every poll.
- When Discord refused one update, the app reconnected every five seconds
  instead of waiting for the next song.
- A Spotify rate limit could freeze the app for minutes to hours, taking
  Apple Music down with it. The app now pauses only Spotify.
- Signing in to Spotify never holds up playback detection. The sign-in
  runs on its own, so Apple Music and the Discord card keep updating while
  the browser page is open.
- A Discord that accepted the connection but never answered could freeze
  the tray menu.
- Spotify went silent for good once its six-month sign-in expired. The app
  now opens the sign-in page again.
- The app no longer starts iTunes just because it is installed; it only
  reads iTunes when it is already running.
- Starting the app offline opened a Spotify sign-in page for a sign-in that
  was still valid.
- Apple Music showed "by Artist — Album" and missed the album artwork.
- The Apple Music app could hand over empty or garbled artwork.
- Progress bars could show as finished or negative.
- Saving settings from the tray could leave no copy of the app running.
- If the tray icon failed to start, the exe kept running invisibly and
  blocked the next launch.
- Opening the setup window twice opened two windows.
- Song titles with emoji or "&" broke the tray tooltip and menu.
- Start with Windows kept pointing at the old place after the exe moved.
- A persistent error wrote a full traceback every five seconds, about 35 MB
  of log a day.
- Every failed connection attempt while Discord was closed leaked Windows
  handles.
- A malformed message from Discord dropped the Join listener.
- A damaged `config.py`, for example after a hand edit lost a quote, no
  longer resets every setting and then overwrites your Spotify keys. The
  app reads each setting it still can without running the file, treats a
  damaged privacy switch as off, and copies the damaged file to
  `config.py.bak` before it writes a new one.
- A `config.py` with a placeholder Client ID now opens the setup window
  instead of failing to connect.
- A quote or backslash in a setting no longer corrupts `config.py`.
- A Join event split across two pipe reads was dropped.
- Listen Along links for emoji and CJK titles collapsed to "Unknown".
- Spotify being idle or briefly unavailable no longer opens an Apple Music
  search on top of the "press Play in Spotify" message.

### Security

- A crafted Listen Along link could pass extra options to the app, for
  example to remove its link handlers. A link launch now acts only as a link.
- A broken `config.py` could put a line of it, possibly your Spotify Client
  Secret, into the log. The app no longer runs `config.py` to read it.
- Join links and join secrets, which carry a song and a playback position,
  are no longer written to the log.
- Switching Show Album Art off mid-song could still let a lookup or upload
  already under way send the song to Apple or the artwork to Litterbox, and
  put its artwork on Discord. Turning it off now stops both at once.
- Some Spotify and Discord errors wrote request addresses (holding the song
  you joined), server replies or quoted credentials to the log. Errors are
  now logged without them.
- The Discord application id from `config.py` became part of a registry key
  path without being checked. It must now be a numeric Discord id.
- Building from a checkout with a `config.py` in it froze that file, and
  its Spotify credentials, into the exe. The build now leaves it out.

## [1.0.0-beta] - 2026-02-25

First public beta.

- Apple Music (iTunes and the Apple Music app) and Spotify now playing on
  Discord, with album art uploaded to catbox.moe.
- Listen Along through the Join button.
- System tray app.
- Needed your own Discord application id in `config.py` and
  `Apple_Music_Icon.png` beside the exe.
