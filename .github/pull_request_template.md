## What and why

<!-- What this changes, why, and the issue it fixes (Fixes #123). -->

## Tested on

<!-- Windows version, player (Apple Music / iTunes / Spotify), and what you
clicked through. Say so if you could only run the tests. -->

## Checklist

- [ ] This pull request targets `dev`, not `main`.
- [ ] New or changed behaviour has tests, and `pytest -q` passes.
- [ ] `ruff check .` and `ruff format --check .` pass.
- [ ] It degrades gracefully when Discord, Spotify or the cover-art host is down.
- [ ] A normal launch still shows no UAC prompt (no `--uac-admin`, registry writes stay under `HKCU`).
- [ ] No secrets, tokens or a real `config.py` in the diff.
