# Security policy

## Supported versions

| Version | Supported |
|---|---|
| 2.0 and later, newest release only | Yes |
| Earlier builds, including v1.0.0-beta | No |

Fixes land on the `dev` branch first and ship in the next release; older releases don't get patches. Reports are checked against the current `dev` branch, so if you found the problem in an older build, please check whether `dev` still has it. A problem found only in v1.0.0-beta won't be patched in that build.

## Reporting a vulnerability

Please report security problems privately, not in a public issue.

- On GitHub: open the repository's **Security** tab and click **Report a vulnerability**, or go straight to <https://github.com/sidebandstudio/Eternal-Rich-Presence/security/advisories/new>.
- By email: hello@sideband.studio

Include:

- the EternalRichPresence version (tray icon > About) and your Windows version
- what the problem is and what an attacker could do with it
- steps to reproduce, or a proof of concept
- whether the problem is already public anywhere

Useful areas to look at: handling of `eternalrp://` and `discord-<id>://` links, which anyone can send you; writing `config.py` and registry keys; storage of the Spotify token; the album-art upload.

Please give us a reasonable chance to release a fix before you publish details. If you'd like credit in the release notes, say how you want to be named.
