# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""
EternalRichPresence — First-run settings GUI.

Launches a modern tkinter window so non-technical users can configure
their Discord Client ID and optional Spotify credentials without
touching a text editor.
"""

import hashlib
import os
import urllib.parse
import webbrowser

from app_info import (
    APP_AUTHOR,
    APP_NAME,
    APP_REPO_URL,
    DEFAULT_ASSET_KEY,
    EMBEDDED_CLIENT_ID,
    PLACEHOLDER_CLIENT_ID,
    config_path,
    is_valid_client_id,
)
from logger import get_logger, safe_error
from utils import read_config_values, render_config, resource_path, write_config_file

log = get_logger("erp.setup_gui")

_BG = "#1a1a2e"
_BG_FIELD = "#16213e"
_FG = "#e0e0e0"
_FG_DIM = "#8a8a9a"
_ACCENT = "#e94560"
_BTN_BG = "#e94560"
_BTN_FG = "#ffffff"
_BTN_HOVER = "#c73650"
_ENTRY_BORDER = "#0f3460"


def _write_config(
    client_id: str,
    asset_key: str,
    sp_id: str,
    sp_secret: str,
    sp_redirect: str,
    auto_accept: bool | None = None,
    cover_upload: bool | None = None,
    cfg_path: str | None = None,
) -> str:
    """Write config.py and return the file path.

    Rendering goes through utils.render_config — repr-escaped values and the
    full canonical key set. The privacy toggles come from the GUI checkboxes;
    when None they are preserved from the existing file through the core
    reader (rewriting used to silently reset them). The core writer is atomic
    and keeps a .bak copy of a file that didn't load cleanly.
    """
    cfg_path = cfg_path or config_path()
    if auto_accept is None or cover_upload is None:
        existing = read_config_values(cfg_path)
    if auto_accept is None:
        auto_accept = existing["AUTO_ACCEPT_JOIN_REQUESTS"]
    if cover_upload is None:
        cover_upload = existing["COVER_ART_UPLOAD"]
    content = render_config(
        client_id=client_id,
        asset_key=asset_key,
        spotify_client_id=sp_id,
        spotify_client_secret=sp_secret,
        spotify_redirect_uri=sp_redirect,
        auto_accept_join_requests=auto_accept,
        cover_art_upload=cover_upload,
    )
    write_config_file(content, cfg_path)
    log.info("config.py saved at %s", cfg_path)
    return cfg_path


# Generous: real values are 32-character Spotify ids, short asset keys and
# short URLs. The cap stops a stray multi-megabyte paste reaching config.py.
_MAX_FIELD_LEN = 256

_FIELD_LABELS = {
    "ASSET_KEY": "Discord Art Asset Key",
    "SPOTIFY_CLIENT_ID": "Spotify Client ID",
    "SPOTIFY_CLIENT_SECRET": "Spotify Client Secret",
    "SPOTIFY_REDIRECT_URI": "Spotify Redirect URI",
}


def _validate_fields(values: dict) -> str | None:
    """Return the message for the first invalid field, or None if all pass.

    ``values`` holds the stripped form text keyed by config name. Every field
    is an ASCII identifier, key or URL; pasted spaces, line breaks, smart
    quotes or other Unicode used to be saved as-is and then failed later,
    out of sight, in pypresence or the Spotify sign-in.
    """
    cid = values["CLIENT_ID"]
    if not cid or cid == PLACEHOLDER_CLIENT_ID:
        return "Discord Client ID is required."
    if not is_valid_client_id(cid):
        return "Discord Client ID must be the 17-20 digit number from the Developer Portal."
    if not values["ASSET_KEY"]:
        return "Discord Art Asset Key is required."
    for key, label in _FIELD_LABELS.items():
        value = values[key]
        if len(value) > _MAX_FIELD_LEN:
            return f"{label} is too long."
        if not (value.isascii() and value.isprintable()) or any(c.isspace() for c in value):
            return f"{label} contains spaces or characters it can't have."
    if bool(values["SPOTIFY_CLIENT_ID"]) != bool(values["SPOTIFY_CLIENT_SECRET"]):
        return "Fill in both Spotify Client ID and Client Secret, or leave both blank."
    redirect = values["SPOTIFY_REDIRECT_URI"]
    # Blank is fine: the writer substitutes the default redirect URI.
    if redirect:
        try:
            parts = urllib.parse.urlsplit(redirect)
        except ValueError:  # e.g. an unmatched "[" in an IPv6 host
            return "Spotify Redirect URI must start with http:// or https://"
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return "Spotify Redirect URI must start with http:// or https://"
        try:
            _ = parts.port  # raises ValueError for a non-numeric or out-of-range port
        except ValueError:
            return "Spotify Redirect URI has an invalid port."
    return None


_FORM_KEYS = (
    "CLIENT_ID",
    "ASSET_KEY",
    "SPOTIFY_CLIENT_ID",
    "SPOTIFY_CLIENT_SECRET",
    "SPOTIFY_REDIRECT_URI",
)


class ConfigChangedError(RuntimeError):
    """config.py changed on disk while the setup window was open."""


def _file_identity(path: str) -> tuple | None:
    """(size, mtime_ns, SHA-256 of the bytes) of config.py, or None if it
    doesn't exist. The hash catches an edit that keeps size and timestamp."""
    try:
        stat = os.stat(path)
        with open(path, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
    except FileNotFoundError:
        return None
    except OSError as e:
        return ("unreadable", type(e).__name__)
    return (stat.st_size, stat.st_mtime_ns, digest)


def _initial_state(cfg_path: str) -> tuple[dict, bool, bool, str | None, tuple | None]:
    """What the form opens with: (field values, auto-accept, cover upload,
    warning, file identity).

    Everything comes from one core-reader snapshot. For a damaged file that
    is every value that could be recovered (a recovered field is never
    blanked), unreadable privacy settings read as off, and the warning names
    the unreadable settings, never their values. The identity is taken
    before the read, so any later change makes Save refuse."""
    identity = _file_identity(cfg_path)
    values = read_config_values(cfg_path)
    out = {key: str(values[key]) for key in _FORM_KEYS}
    if not out["CLIENT_ID"] or out["CLIENT_ID"] == PLACEHOLDER_CLIENT_ID:
        out["CLIENT_ID"] = EMBEDDED_CLIENT_ID or ""
    if not out["ASSET_KEY"]:
        out["ASSET_KEY"] = DEFAULT_ASSET_KEY
    notice = None
    if getattr(values, "recovered", False):
        names = ", ".join(getattr(values, "unreadable", ()))
        unreadable = (
            f"These settings couldn't be read and show defaults: {names}. "
            if names
            else "Some lines couldn't be read. "
        )
        reason = getattr(values, "error", "") or "unknown error"
        notice = (
            f"config.py didn't load cleanly ({reason}). {unreadable}Check the form before "
            "saving; the old file is kept beside it as a .bak copy."
        )
    return (
        out,
        values["AUTO_ACCEPT_JOIN_REQUESTS"] is True,  # on only if read as a real True
        values["COVER_ART_UPLOAD"] is True,
        notice,
        identity,
    )


def _save_config(
    values: dict,
    auto_accept: bool,
    cover_upload: bool,
    cfg_path: str,
    opened_identity: tuple | None,
) -> str:
    """Write the validated form through the core writer, which makes the one
    backup of a damaged file. Raises ConfigChangedError, writing nothing, if
    config.py changed since the form opened: saving would overwrite a repair
    (or other edit) made in the meantime without a backup."""
    if _file_identity(cfg_path) != opened_identity:
        raise ConfigChangedError("config.py changed while Setup was open")
    return _write_config(
        client_id=values["CLIENT_ID"],
        asset_key=values["ASSET_KEY"],
        sp_id=values["SPOTIFY_CLIENT_ID"],
        sp_secret=values["SPOTIFY_CLIENT_SECRET"],
        sp_redirect=values["SPOTIFY_REDIRECT_URI"],
        auto_accept=auto_accept,
        cover_upload=cover_upload,
        cfg_path=cfg_path,
    )


def run_setup_gui() -> bool:
    """Show the settings window. Returns True if the user saved valid config."""
    # Imported here so the validation and config helpers above stay
    # importable (and testable) on a Python without Tk.
    import tkinter as tk
    from tkinter import font as tkfont

    saved = [False]

    root = tk.Tk()
    root.title(f"{APP_NAME} — Setup")
    root.configure(bg=_BG)
    root.resizable(False, True)

    # Fit short/DPI-scaled displays: the form scrolls and the Save bar stays
    # pinned at the bottom, so nothing is ever clipped off-screen.
    # Under the DPI awareness main.py enables, Tk scales point-sized fonts
    # but not pixel sizes, so the window grows with the display scale.
    scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
    screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
    win_w = min(int(620 * scale), screen_w)
    win_h = min(int(760 * scale), screen_h - 80)
    sx = max(0, screen_w // 2 - win_w // 2)
    sy = max(0, screen_h // 2 - win_h // 2)
    root.geometry(f"{win_w}x{win_h}+{sx}+{sy}")

    # resource_path also finds the icons inside a frozen build's _MEIPASS,
    # where the release exe ships the assets folder. A missing or unreadable
    # icon only costs the window its icon. .ico is Windows-only in Tk, so the
    # PNG is the fallback elsewhere.
    try:
        ico_path = resource_path(os.path.join("assets", "icon.ico"))
        if not ico_path:
            raise FileNotFoundError("assets/icon.ico")
        root.iconbitmap(default=ico_path)
    except Exception:
        try:
            png_path = resource_path(os.path.join("assets", "tray.png"))
            if png_path:
                root.iconphoto(True, tk.PhotoImage(master=root, file=png_path))
        except Exception as e:
            log.debug("Setup window icon unavailable: %s", safe_error(e))

    # Fixed bottom bar (status + buttons + footer) packed first so it always
    # keeps its space; everything above lives in a scrollable canvas.
    bottom = tk.Frame(root, bg=_BG)
    bottom.pack(side="bottom", fill="x")

    scroll_area = tk.Frame(root, bg=_BG)
    scroll_area.pack(side="top", fill="both", expand=True)
    canvas = tk.Canvas(scroll_area, bg=_BG, highlightthickness=0, bd=0)
    scrollbar = tk.Scrollbar(scroll_area, orient="vertical", command=canvas.yview)
    content = tk.Frame(canvas, bg=_BG)
    content_id = canvas.create_window((0, 0), window=content, anchor="nw")
    content.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda e: canvas.itemconfigure(content_id, width=e.width))
    canvas.configure(yscrollcommand=scrollbar.set)
    canvas.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")

    def _on_mousewheel(event):
        step = int(-event.delta / 120) or (-1 if event.delta > 0 else 1)
        canvas.yview_scroll(step, "units")

    canvas.bind_all("<MouseWheel>", _on_mousewheel)

    title_font = tkfont.Font(family="Segoe UI", size=18, weight="bold")
    subtitle_font = tkfont.Font(family="Segoe UI", size=9)
    label_font = tkfont.Font(family="Segoe UI", size=10)
    entry_font = tkfont.Font(family="Consolas", size=10)
    btn_font = tkfont.Font(family="Segoe UI", size=11, weight="bold")
    small_font = tkfont.Font(family="Segoe UI", size=8)

    header = tk.Frame(content, bg=_BG)
    header.pack(fill="x", padx=30, pady=(24, 4))

    tk.Label(
        header,
        text=APP_NAME,
        font=title_font,
        fg=_ACCENT,
        bg=_BG,
        anchor="w",
    ).pack(anchor="w")
    tk.Label(
        header,
        text=f"by {APP_AUTHOR}",
        font=subtitle_font,
        fg=_FG_DIM,
        bg=_BG,
        anchor="w",
    ).pack(anchor="w")

    sep = tk.Frame(content, bg=_ACCENT, height=2)
    sep.pack(fill="x", padx=30, pady=(12, 16))

    cfg_path = config_path()
    existing, auto_accept_initial, cover_upload_initial, config_notice, opened_identity = (
        _initial_state(cfg_path)
    )

    fields: dict[str, tk.Entry] = {}
    secret_shown = tk.BooleanVar(value=False)

    def _add_field(parent, label_text: str, key: str, show: str = ""):
        frame = tk.Frame(parent, bg=_BG)
        frame.pack(fill="x", padx=30, pady=(0, 10))
        tk.Label(
            frame,
            text=label_text,
            font=label_font,
            fg=_FG,
            bg=_BG,
            anchor="w",
        ).pack(anchor="w")
        entry = tk.Entry(
            frame,
            font=entry_font,
            bg=_BG_FIELD,
            fg=_FG,
            insertbackground=_FG,
            relief="flat",
            highlightthickness=1,
            highlightcolor=_ACCENT,
            highlightbackground=_ENTRY_BORDER,
            show=show,
        )
        entry.pack(fill="x", ipady=6, pady=(2, 0))
        entry.insert(0, existing.get(key, ""))
        fields[key] = entry

    intro_text = (
        "Discord is already configured for EternalRichPresence. "
        "Optionally add Spotify below for Listen Along."
        if EMBEDDED_CLIENT_ID
        else (
            "Set up your Discord app once, then EternalRichPresence will live in "
            "your system tray and update automatically while you listen."
        )
    )
    intro = tk.Label(
        content,
        text=intro_text,
        font=label_font,
        fg=_FG,
        bg=_BG,
        justify="left",
        wraplength=560,
        anchor="w",
    )
    intro.pack(fill="x", padx=30, pady=(0, 16))

    if config_notice:
        tk.Label(
            content,
            text=config_notice,
            font=label_font,
            fg=_ACCENT,
            bg=_BG,
            justify="left",
            wraplength=560,
            anchor="w",
        ).pack(fill="x", padx=30, pady=(0, 16))

    discord_card = tk.Frame(
        content, bg=_BG_FIELD, highlightthickness=1, highlightbackground=_ENTRY_BORDER
    )
    discord_card.pack(fill="x", padx=30, pady=(0, 14))

    tk.Label(
        discord_card,
        text="Discord",
        font=label_font,
        fg=_ACCENT,
        bg=_BG_FIELD,
        anchor="w",
    ).pack(fill="x", padx=16, pady=(14, 2))
    discord_desc = (
        "Preconfigured for EternalRichPresence. The art asset key should match "
        "your app, usually `apple_music`."
        if EMBEDDED_CLIENT_ID
        else (
            "Required. Paste your Discord application Client ID. The Rich Presence "
            "art asset key below should match an asset in your Discord app, "
            f"usually `{DEFAULT_ASSET_KEY}`."
        )
    )
    tk.Label(
        discord_card,
        text=discord_desc,
        font=small_font,
        fg=_FG_DIM,
        bg=_BG_FIELD,
        justify="left",
        wraplength=530,
        anchor="w",
    ).pack(fill="x", padx=16, pady=(0, 12))

    _add_field(
        discord_card,
        "Discord Client ID (advanced override)" if EMBEDDED_CLIENT_ID else "Discord Client ID *",
        "CLIENT_ID",
    )
    _add_field(discord_card, "Discord Art Asset Key", "ASSET_KEY")

    discord_btns = tk.Frame(discord_card, bg=_BG_FIELD)
    discord_btns.pack(fill="x", padx=16, pady=(0, 14))

    tk.Button(
        discord_btns,
        text="Open Discord Developer Portal",
        font=small_font,
        bg=_BG,
        fg=_FG,
        activebackground=_ENTRY_BORDER,
        activeforeground=_FG,
        relief="flat",
        cursor="hand2",
        command=lambda: webbrowser.open("https://discord.com/developers/applications"),
        padx=10,
        pady=5,
    ).pack(side="left")

    spotify_card = tk.Frame(
        content, bg=_BG_FIELD, highlightthickness=1, highlightbackground=_ENTRY_BORDER
    )
    spotify_card.pack(fill="x", padx=30, pady=(0, 12))

    tk.Label(
        spotify_card,
        text="Spotify (optional)",
        font=label_font,
        fg=_ACCENT,
        bg=_BG_FIELD,
        anchor="w",
    ).pack(fill="x", padx=16, pady=(14, 2))
    tk.Label(
        spotify_card,
        text=(
            "Add Spotify if you want richer detection and Listen Along playback controls. "
            "Remote playback requires a Premium account and an active Spotify device."
        ),
        font=small_font,
        fg=_FG_DIM,
        bg=_BG_FIELD,
        justify="left",
        wraplength=530,
        anchor="w",
    ).pack(fill="x", padx=16, pady=(0, 12))

    _add_field(spotify_card, "Spotify Client ID", "SPOTIFY_CLIENT_ID")
    _add_field(spotify_card, "Spotify Client Secret", "SPOTIFY_CLIENT_SECRET", show="\u2022")
    _add_field(spotify_card, "Spotify Redirect URI", "SPOTIFY_REDIRECT_URI")

    tk.Checkbutton(
        spotify_card,
        text="Show Spotify Client Secret",
        variable=secret_shown,
        command=lambda: fields["SPOTIFY_CLIENT_SECRET"].configure(
            show="" if secret_shown.get() else "\u2022"
        ),
        bg=_BG_FIELD,
        fg=_FG_DIM,
        activebackground=_BG_FIELD,
        activeforeground=_FG,
        selectcolor=_BG_FIELD,
        highlightthickness=0,
        font=small_font,
    ).pack(anchor="w", padx=16, pady=(0, 8))

    spotify_btns = tk.Frame(spotify_card, bg=_BG_FIELD)
    spotify_btns.pack(fill="x", padx=16, pady=(0, 14))

    tk.Button(
        spotify_btns,
        text="Open Spotify Dashboard",
        font=small_font,
        bg=_BG,
        fg=_FG,
        activebackground=_ENTRY_BORDER,
        activeforeground=_FG,
        relief="flat",
        cursor="hand2",
        command=lambda: webbrowser.open("https://developer.spotify.com/dashboard"),
        padx=10,
        pady=5,
    ).pack(side="left")

    tk.Button(
        spotify_btns,
        text="Open Setup Guide",
        font=small_font,
        bg=_BG,
        fg=_FG,
        activebackground=_ENTRY_BORDER,
        activeforeground=_FG,
        relief="flat",
        cursor="hand2",
        command=lambda: webbrowser.open(f"{APP_REPO_URL}#spotify-setup"),
        padx=10,
        pady=5,
    ).pack(side="left", padx=(10, 0))

    auto_accept_var = tk.BooleanVar(value=auto_accept_initial)
    cover_upload_var = tk.BooleanVar(value=cover_upload_initial)

    privacy_card = tk.Frame(
        content, bg=_BG_FIELD, highlightthickness=1, highlightbackground=_ENTRY_BORDER
    )
    privacy_card.pack(fill="x", padx=30, pady=(0, 12))

    tk.Label(
        privacy_card,
        text="Privacy",
        font=label_font,
        fg=_ACCENT,
        bg=_BG_FIELD,
        anchor="w",
    ).pack(fill="x", padx=16, pady=(14, 2))
    tk.Label(
        privacy_card,
        text=(
            "These control what leaves your machine. Album art: Discord gets the "
            "track's public artwork link from Spotify or Apple's catalogue when one "
            "exists; only otherwise is the image uploaded to litterbox, which deletes "
            "it after 24 hours. Turned off, there is no lookup and no upload, and the "
            "app icon is shown instead. Join requests come from anyone who clicks "
            "Join on your presence."
        ),
        font=small_font,
        fg=_FG_DIM,
        bg=_BG_FIELD,
        justify="left",
        wraplength=530,
        anchor="w",
    ).pack(fill="x", padx=16, pady=(0, 8))

    def _privacy_check(text: str, variable: tk.BooleanVar) -> None:
        tk.Checkbutton(
            privacy_card,
            text=text,
            variable=variable,
            bg=_BG_FIELD,
            fg=_FG,
            activebackground=_BG_FIELD,
            activeforeground=_FG,
            selectcolor=_BG_FIELD,
            highlightthickness=0,
            font=small_font,
        ).pack(anchor="w", padx=16, pady=(0, 4))

    _privacy_check(
        "Show album art (catalogue link, or a 24-hour litterbox upload)", cover_upload_var
    )
    _privacy_check('Auto-accept Discord "Listen Along" join requests', auto_accept_var)
    tk.Frame(privacy_card, bg=_BG_FIELD, height=8).pack()

    tray_hint = tk.Label(
        content,
        text=(
            "After saving, the app will launch in your system tray. Right-click "
            "the tray icon for controls and troubleshooting."
        ),
        font=small_font,
        fg=_FG_DIM,
        bg=_BG,
        wraplength=560,
        justify="left",
        anchor="w",
    )
    tray_hint.pack(fill="x", padx=30, pady=(0, 8))

    status_var = tk.StringVar(
        value="config.py didn't load cleanly; see the note above." if config_notice else ""
    )
    status_label = tk.Label(
        bottom,
        textvariable=status_var,
        font=small_font,
        fg=_ACCENT,
        bg=_BG,
        anchor="w",
        justify="left",
        wraplength=560,
    )
    status_label.pack(fill="x", padx=30, pady=(0, 4))

    def _on_save():
        values = {key: entry.get().strip() for key, entry in fields.items()}
        values["CLIENT_ID"] = values["CLIENT_ID"] or EMBEDDED_CLIENT_ID
        error = _validate_fields(values)
        if error:
            status_var.set(error)
            return
        try:
            _save_config(
                values, auto_accept_var.get(), cover_upload_var.get(), cfg_path, opened_identity
            )
            saved[0] = True
            root.destroy()
        except ConfigChangedError:
            status_var.set(
                "config.py changed while Setup was open, so nothing was saved. "
                "Close Setup and open it again to see the current settings."
            )
            log.warning("Setup save refused: config.py changed while the form was open")
        except Exception as e:
            status_var.set(f"Save failed: {e}")
            log.error("Setup GUI save failed: %s", type(e).__name__)

    btn_frame = tk.Frame(bottom, bg=_BG)
    btn_frame.pack(fill="x", padx=30, pady=(8, 0))

    save_btn = tk.Button(
        btn_frame,
        text="Save & Launch",
        font=btn_font,
        bg=_BTN_BG,
        fg=_BTN_FG,
        activebackground=_BTN_HOVER,
        activeforeground=_BTN_FG,
        relief="flat",
        cursor="hand2",
        command=_on_save,
        padx=16,
        pady=6,
    )
    save_btn.pack(side="left")

    def _on_help():
        webbrowser.open(APP_REPO_URL)

    help_btn = tk.Button(
        btn_frame,
        text="Help / Setup Guide",
        font=label_font,
        bg=_BG_FIELD,
        fg=_FG_DIM,
        activebackground=_ENTRY_BORDER,
        activeforeground=_FG,
        relief="flat",
        cursor="hand2",
        command=_on_help,
        padx=12,
        pady=6,
    )
    help_btn.pack(side="right")

    footer = tk.Label(
        bottom,
        text="github.com/sidebandstudio/Eternal-Rich-Presence",
        font=small_font,
        fg=_FG_DIM,
        bg=_BG,
        cursor="hand2",
    )
    footer.pack(side="bottom", pady=(0, 12))
    footer.bind("<Button-1>", lambda _e: webbrowser.open(APP_REPO_URL))

    # Wrap each label to its real width. The fixed wraplengths were wider
    # than the cards they sit in, clipping the right edge even at 100%, and
    # wrong at every other display scale.
    def _autowrap(widget) -> None:
        for child in widget.winfo_children():
            if isinstance(child, tk.Label) and str(child.cget("wraplength")) not in ("", "0"):
                child.bind(
                    "<Configure>",
                    lambda e, w=child: w.configure(wraplength=max(1, e.width - 4)),
                )
            _autowrap(child)

    _autowrap(root)

    root.mainloop()
    return saved[0]
