# Contributing to EternalRichPresence

Thanks for helping. Bug fixes, tests and small focused features are the easiest to review. For anything larger, open an issue first so we can agree on the approach before you write it.

Contributions are accepted under the project's license, GPL-3.0-or-later (inbound = outbound): by opening a pull request you agree your contribution is licensed under the same terms.

## Branches

- `main` holds released code only. Don't open pull requests against it.
- `dev` is where work lands. Branch from `dev` and open your pull request against `dev`.

## Set up

You need Python 3.11 or newer. The lint and the tests run on any OS:

```sh
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install pytest ruff==0.17.6 Pillow
```

On Windows, also run `pip install -r requirements.txt` so you can run the app itself with `python main.py`.

## Checks

Run these before you push. CI runs the same ones on Linux and Windows.

```sh
ruff check .
ruff format --check .            # `ruff format .` fixes formatting
pytest -q
```

Keep the ruff version in step with CI (`0.17.6`); a different version can format the same code differently.

## What needs Windows

The tests cover parsing, normalization and the logic around the Windows parts, so they run anywhere. These parts only run for real on Windows:

- reading Apple Music through Windows' media controls, and iTunes through COM
- the tray icon and the setup window
- link handler and Start with Windows registration (`HKEY_CURRENT_USER`)
- the Discord connection and the Join listener (named pipes)
- `build.ps1` and the exe it produces

If your change touches any of these, say in the pull request what you ran and on which Windows version. If you couldn't test on Windows, say that too; it's fine, someone else will.

## Project rules

- **No elevation.** A normal launch must never show a UAC prompt. No `--uac-admin` in `build.ps1`; registry writes stay under `HKEY_CURRENT_USER`.
- **No secrets in the repo.** `config.py` is gitignored and stays that way. Never commit a real Client Secret, token or log.
- **Fail softly.** The app must keep running when Discord, Spotify or the cover-art host is down or returns garbage.
- **Idle means idle.** No busy loops; CPU use while nothing plays should be negligible.
- **Untrusted input.** Join links, config values and player metadata can be anything. Validate them, and write values into `config.py` with `repr()`, never raw string formatting.
- **A fresh clone runs.** Every module the app imports is tracked.

## Commits

- Small commits, one logical change each.
- Conventional prefixes: `feat:`, `fix:`, `refactor:`, `test:`, `docs:`, `chore:`, `ci:`. A scope is welcome: `fix(spotify): ...`.
- Say what changed and why in the message body.
- Sign off each commit (Developer Certificate of Origin) with `git commit -s`. The sign-off certifies you wrote the change or have the right to submit it. Pull requests without it will be asked to amend.

## Where things are

```text
main.py              entry point, tray app, command-line options, Listen Along receiver
app_info.py          name, version, built-in Discord application id, shared paths
presence.py          Discord activity: card fields, album art, reconnects
manager.py           picks the active player (Spotify first, then Apple Music)
providers/
  base.py            TrackInfo and the provider interface
  apple_music.py     iTunes (COM) and the Apple Music app (Windows media controls)
  spotify.py         Spotify Web API through spotipy
discord_events.py    Discord named-pipe listener for Join events
utils.py             config.py writing, link handlers, autostart, artwork lookup and upload
setup_gui.py         the settings window (tkinter)
logger.py            rotating log under %LOCALAPPDATA%\EternalRichPresence
assets/              app, tray and social icons
tools/make_icons.py  regenerates assets/ (needs Pillow)
tests/               pytest suite
build.ps1            PyInstaller build of the portable exe
```

## Good places to start

Issues labelled [good first issue](https://github.com/sidebandstudio/Eternal-Rich-Presence/labels/good%20first%20issue).
