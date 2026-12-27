<div align="center">

<img src="assets/icon.png" width="128" height="128" alt="EternalRichPresence icon">

# EternalRichPresence

Shows the song you're playing in Apple Music or Spotify on your Discord profile, with album art, a progress bar and a Join button.

[![CI](https://github.com/sidebandstudio/Eternal-Rich-Presence/actions/workflows/ci.yml/badge.svg)](https://github.com/sidebandstudio/Eternal-Rich-Presence/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/sidebandstudio/Eternal-Rich-Presence?include_prereleases&sort=semver)](https://github.com/sidebandstudio/Eternal-Rich-Presence/releases)
[![License: GPL-3.0-or-later](https://img.shields.io/github/license/sidebandstudio/Eternal-Rich-Presence)](LICENSE)

[Download](https://github.com/sidebandstudio/Eternal-Rich-Presence/releases) · [Website](https://eternalrichpresence.dev) · [Changelog](CHANGELOG.md)

</div>

## What it does

EternalRichPresence is a small Windows tray app. It reads what is playing in the Apple Music app, iTunes or Spotify and sends it to the Discord desktop app as a "Listening to" activity. Friends who also run it can click Join on your profile. Their app starts the same song in their Spotify, close to where you are in it, or opens a search for it on Apple Music.

It is a single portable `.exe`. There is no installer, it needs no administrator rights, and Discord comes preconfigured.

## Download and first run

These instructions are for EternalRichPresence 2.0 and later. Earlier builds, such as v1.0.0-beta, are set up differently (your own Discord application, an icon file beside the exe); their setup notes are on [their release page](https://github.com/sidebandstudio/Eternal-Rich-Presence/releases/tag/v1.0.0-beta).

You need Windows 10 or 11 and the Discord desktop app. The browser version of Discord can't show Rich Presence.

1. On the [Releases page](https://github.com/sidebandstudio/Eternal-Rich-Presence/releases), download `EternalRichPresence.exe` from the newest release numbered 2.0 or higher. If there isn't one yet, [build it from source](#running-from-source).
2. Put it in a folder of its own. It writes its settings file, `config.py`, next to itself.
3. Run it. Windows may show a SmartScreen warning the first time; see [Troubleshooting](#troubleshooting).
4. Play something in Apple Music, iTunes or Spotify.

The app starts in the system tray (check the overflow arrow next to the clock). Apple Music and iTunes work with no setup. Spotify needs a one-time setup, described [below](#spotify-setup).

On launch the app registers two link handlers for your Windows account, `eternalrp://` and `discord-<application id>://`, so Join buttons and shared links open it. They live under `HKEY_CURRENT_USER`, which is why no UAC prompt appears. To start it when you sign in, tick **Settings > Start with Windows** in the tray menu.

### The tray menu

| Item | What it does |
|---|---|
| About EternalRichPresence | Version, author and contact address |
| Status, now playing, source | Read-only lines showing the Discord connection and the current track |
| Copy Listen Along Link | Copies an `eternalrp://` link for the current song |
| Repair Listen Along | Registers the link handlers again |
| Pause / Resume | Stops or restarts sending your activity to Discord |
| Reconnect to Discord | Drops and reopens the Discord connection |
| Settings | Start with Windows, Show Album Art, Auto-Accept Join Requests |
| Help | Opens this page |
| Dev | Open Setup, Open Config File, Open App Folder, Open Log File, Copy Log Path, Remove Listen Along Links and other support tools |
| Exit | Clears your activity and quits |

## What shows on Discord

Your member-list status reads "Listening to" and the song title. The activity card shows:

- the song title, and "by" the artist on the line below
- the album art, with the album name when you hover it. When it has to be looked up, it appears a moment after the song does.
- a progress bar with elapsed and total time, when the player reports the song's length
- a small badge next to the album art; hovering it names the source, Apple Music or Spotify
- a Join button for [Listen Along](#listen-along)

When the song is found in Apple's or Spotify's public catalog, the title and artist are links to its catalog page. When nothing is playing, or playback is paused, the activity is cleared.

## Privacy

This is everything the app sends, to whom, when, and how to turn it off. There is no telemetry, analytics or update check.

**Your activity, to Discord.**
- What: song title, artist, album, playback position, the album art address and catalog links, and a join secret. The join secret is an `eternalrp://` link holding the title, artist and your position in the song.
- To whom: the Discord app on your PC, which passes it to Discord's servers. Discord shows the card to people who can see your activity, and keeps the join secret to hand to anyone whose join you accept.
- When: whenever something is playing. The app sends an update when the song changes, when you skip within it, when its artwork arrives, and at least every 30 seconds.
- Turn off: **Pause** or **Exit** in the tray menu. Discord's **User Settings > Activity Privacy** hides the card from others.

**Song title and artist, to Apple (artwork lookup).**
- What: the title and artist, sent to Apple's public iTunes Search service (`itunes.apple.com`) to find the official artwork and the song's catalog page. No account or key is involved.
- When: with **Settings > Show Album Art** on (the default), for songs whose player gave no usable artwork address. That is every Apple Music and iTunes song, and a Spotify song only when Spotify's own image address is missing or unusable. Each song is looked up once; the app asks again after an hour if Apple had no match, or after a minute if the lookup failed.
- Turn off: **Settings > Show Album Art**. With it off the app does no lookup and no upload, and Discord shows the app's own icon. Turning it off also stops a lookup or upload that is already under way.

**Album art image, to Litterbox (upload).**
- What: the artwork image, uploaded to [Litterbox](https://litterbox.catbox.moe), a public file host. Anyone with the link can open it, and Litterbox deletes it after 24 hours. Like any web host, Litterbox sees your IP address.
- When: with Show Album Art on, only if neither the player nor Apple's catalog gave an artwork address and the player supplied the image itself. Only the Apple Music app supplies images. Each image is uploaded once and reused; one still in use after about 23 hours is uploaded again before Litterbox deletes it.
- Turn off: **Settings > Show Album Art**.

**Your Spotify account, to Spotify.**
- What: your Spotify app's Client ID and Client Secret and your sign-in token; requests for what is playing; and, when you join someone, a search for their song's title and artist and a request to play the match on your active Spotify device.
- When: only if you have set up Spotify. What is playing is checked every few seconds while the app runs.
- Where it's stored: the Client ID and Client Secret in plain text in `config.py` next to the exe, the token in `%LOCALAPPDATA%\EternalRichPresence\.spotify_token_cache`.
- Turn off: clear both Spotify fields in **Dev > Open Setup**.

**Join requests, through Discord.**
- What: when someone clicks Ask to Join on your activity and **Settings > Auto-Accept Join Requests** is on (the default), the app tells Discord to accept. Discord then gives them your join secret: the title, artist and position already on your card.
- Turn off: **Settings > Auto-Accept Join Requests**. Requests are then ignored.

**Songs you join, to Spotify or Apple.**
- What: when you click Join on a friend's activity or open an `eternalrp://` link, the app searches for that song's title and artist on Spotify and plays it, if you have Spotify set up and signed in. Otherwise, or if that fails, it opens a search for the title and artist on `music.apple.com` in your browser.
- When: only when you join or open a link. This happens whatever Show Album Art is set to.
- Turn off: don't click Join or open the link.

**The log, kept on your PC.**
- Where: `%LOCALAPPDATA%\EternalRichPresence\eternalrp.log`. Only if that folder can't be used, the log goes next to the exe instead, and if that fails, to `%TEMP%\EternalRichPresence\eternalrp.log`. If the log file can't be opened in the chosen folder, it goes to `%TEMP%\eternalrp.log` as a last resort. Next to the exe it is in whatever folder you keep the exe in, so if that folder syncs to OneDrive or another cloud service, the log syncs too.
- What: the songs you played, the titles of songs you joined, and file paths that include your Windows user name. Join links, join secrets and anything about the people who ask to join you are deliberately left out, as are your Spotify credentials and sign-in token, and the request addresses and error text of the services the app talks to.
- Size: the log rotates at 2 MB. Old copies kept: 3 in `%LOCALAPPDATA%\EternalRichPresence`, 3 next to the exe, 3 in `%TEMP%\EternalRichPresence`, and 1 as `%TEMP%\eternalrp.log`.
- The app never sends it anywhere. If it ended up next to the exe in a folder that syncs to the cloud, your sync service uploads it like any other file there.

<a id="quick-start-prebuilt"></a>

## Spotify setup

Spotify doesn't allow apps to share one set of credentials, so each person creates their own Spotify app. It takes about five minutes.

1. Sign in to the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and click **Create app**.
2. Give it any name and description. Under **Redirect URIs** add exactly `http://127.0.0.1:8888/callback`. Spotify no longer accepts `localhost`; it has to be the `127.0.0.1` address. Tick **Web API** and save.
3. Open the app's **Settings** and copy the **Client ID** and **Client Secret**.
4. In the tray menu choose **Dev > Open Setup**, paste both values under Spotify, and click the **Save & Launch** button. The app restarts.
5. Your browser opens a Spotify sign-in page. Approve it. Spotify now shows on Discord when it's playing.

Spotify's current rules for apps like this one, which run in Spotify's Development Mode:

- The Spotify account that owns the app needs Premium.
- An app can have at most five users. Use your own app rather than sharing a friend's.
- A sign-in lasts six months. When it expires the app opens the Spotify sign-in page again. Approve it and Spotify comes back.
- The redirect address must use `127.0.0.1`, as above. If you changed the port in setup, use the same address in the dashboard.

When both are configured, the app checks Spotify first and then Apple Music.

## Apple Music notes

- **Apple Music app.** The app reads it through Windows' media controls, the same source as the volume flyout. It only reads Apple's players, so a video playing in your browser won't show up on Discord.
- **iTunes.** If iTunes is running, the app reads it directly. It never starts iTunes for you.
- The Apple Music app reports the artist as "Artist — Album". The app splits that back into artist and album for the card.
- Artwork comes from Apple's catalog search, which uses the US store. Songs that aren't in the US catalog fall back to the upload described under [Privacy](#privacy).

## Listen Along

Your activity card has a Join button. When a friend who also runs EternalRichPresence clicks it, your app accepts the request (unless you turned that off, see [Privacy](#privacy)) and Discord hands their app a link with the song's title and artist and your position in it. Their app then:

1. searches Spotify for the song and starts it on their active Spotify device at about your position, if they have set up Spotify, have Premium, and have Spotify open on some device; or
2. opens a search for the song on `music.apple.com` in their browser, where they pick it and press play themselves.

It is a one-time jump, not a shared session. The position is the one in your last activity update, which can be up to 30 seconds old, so the two of you start close together but not in lockstep, and nothing keeps you in sync afterwards. If Spotify is open but idle, the app asks them to press play on any song first and try again.

You can also share a link by hand. The **Copy Listen Along Link** menu item puts an `eternalrp://sync?...` link on your clipboard. Anyone with the app can paste it into Win+R to open it. If links stop opening the app, use the **Repair Listen Along** menu item.

## Troubleshooting

Still stuck? Ask on the [Sideband Discord](https://discord.gg/zq3qqSdwgG).

**Discord says "Playing EternalRichPresence" instead of "Listening to".** Fixed in 2.0. Older versions sent the activity in a form that current versions of the pypresence library reject, so Discord fell back to showing the app like a game. Use 2.0 or later. If you run from source, run `pip install -r requirements.txt` again.

**"Windows protected your PC" (SmartScreen).** The exe isn't code-signed, so Windows warns about it until enough people have run it. Click **More info**, then **Run anyway**. Releases from 2.0 on include a `SHA256SUMS.txt`; to check your copy is the one GitHub built, compare its hash with that file from the same release:

```powershell
Get-FileHash .\EternalRichPresence.exe -Algorithm SHA256
```

**Nothing appears on Discord.** Use the Discord desktop app, and check under **User Settings > Activity Privacy** that sharing your activity is on. Then look at the tray menu's status lines, and try **Reconnect to Discord** in the tray menu. The app also reconnects by itself after Discord restarts.

**Join links don't open the app.** Use the **Repair Listen Along** menu item. If you moved the exe, run it once from its new place; it updates the links on every launch.

**Spotify stopped showing.** The six-month sign-in has probably expired. The app opens the Spotify sign-in page when that happens. If you closed it, quit and start the app again.

**"EternalRichPresence is already running".** Only one copy runs at a time. Look for the icon in the tray overflow.

**Where is the log?** `%LOCALAPPDATA%\EternalRichPresence\eternalrp.log`, or **Dev > Open Log File** in the tray menu. Before you attach it to an issue, read [what it contains](#privacy) and remove anything private.

## Command-line options

```text
EternalRichPresence [option | eternalrp:// link]

--setup            Open the settings window
--open-config      Open config.py in Notepad
--open-log         Open the log file
--print-paths      Print app/config/log paths
--clear            Force-clear any stuck Discord presence
--register-uri     Register the Listen Along link handlers
--unregister-uri   Remove the Listen Along link handlers
--version          Print the app version
--help             Show this help
```

With no option the tray app starts. The release exe has no console window, so it shows the output of `--version`, `--help` and `--print-paths` in a message box.

## Running from source

The app itself runs on Windows. The tests run anywhere.

You need Python 3.11 or newer.

```powershell
git clone https://github.com/sidebandstudio/Eternal-Rich-Presence.git
cd Eternal-Rich-Presence
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

`python main.py` with no options opens in its own console window. Pass an option, for example `python main.py --print-paths`, to stay in the current terminal. The first run writes `config.py` in the repository folder; it is in `.gitignore`.

To use your own Discord application instead of the built-in one, put its Application ID in `CLIENT_ID` in `config.py`, and upload an image under the Rich Presence art asset key `apple_music` (or change `ASSET_KEY` to match yours). `config.example.py` lists every setting.

### Building the exe

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

This installs the requirements and a pinned PyInstaller, then builds `EternalRichPresence.exe` in the repository folder. `-SkipInstall` skips the install step. `-ReleasePackage` also writes a zip, a checksums file and a draft release description under `release\`.

Releases are built by GitHub Actions from a `v*` tag, from the same script.

## Contributing

Bug reports and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first; pull requests go to the `dev` branch. Report security problems privately as described in [SECURITY.md](SECURITY.md). Everyone taking part is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## License and trademarks

EternalRichPresence is free software under the [GNU General Public License, version 3 or later](LICENSE). You may use, study, share and change it. If you distribute a modified version, it has to stay under the GPL with its source available.

The EternalRichPresence and Sideband names and the EternalRichPresence logo are not covered by the GPL. Forks need their own name and logo. See [TRADEMARK.md](TRADEMARK.md).

Apple Music and iTunes are trademarks of Apple Inc. Spotify is a trademark of Spotify AB. Discord is a trademark of Discord Inc. EternalRichPresence is an independent project. It is not affiliated with, endorsed by or sponsored by Apple, Spotify or Discord.

Copyright (C) 2026 Ali Younes ([@whoisaldo](https://github.com/whoisaldo)). Contact: hello@sideband.studio
