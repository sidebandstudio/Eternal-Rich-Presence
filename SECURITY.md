# Security policy

## Supported versions

Security fixes go into the next release. Older versions don't get patches, so update to the latest release first and check the problem is still there.

| Version | Supported |
|---|---|
| 2.0.x | Yes |
| Earlier, including 1.0.0-beta | No |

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
