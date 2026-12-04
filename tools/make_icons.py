# SPDX-License-Identifier: GPL-3.0-or-later
"""Regenerate the EternalRichPresence icon set in assets/ (needs Pillow).

    python tools/make_icons.py [--font PATH[:INDEX]]

The mark is a record wearing a live-status badge: an amber disc with grooves
and a label, and a cream dot cut into its lower-right edge, on a near-black
squircle tile. The 1024 px master is drawn at 4x and downsampled; icon.png and
the large ICO frames are derived from it. At 48 px and below the grooves and
label turn to mush, so those frames and tray.png use a simplified mark: a
bigger disc with a plain spindle hole and a heavier badge.
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ASSETS = Path(__file__).resolve().parent.parent / "assets"
INK, AMBER, CREAM = (12, 12, 12, 255), (255, 178, 62, 255), (255, 243, 221, 255)
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
SMALL_MAX = 48  # frames at or below this size use the simplified mark
FONTS = (  # (path, ttc index) tried in order for the social preview
    ("/System/Library/Fonts/Avenir Next.ttc", 2),  # Demi Bold
    ("C:/Windows/Fonts/segoeuib.ttf", 0),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
)


def draw_mark(size: int, small: bool = False) -> Image.Image:
    s = size * 4
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    def circle(x, y, r, **kw):
        d.ellipse((x - r, y - r, x + r, y + r), **kw)

    # Squircle tile (superellipse, n=5) filling the canvas.
    h = s / 2
    pts = []
    for i in range(1440):
        c, n = math.cos(i * math.pi / 720), math.sin(i * math.pi / 720)
        pts.append(tuple(h + h * math.copysign(abs(v) ** 0.4, v) for v in (c, n)))
    d.polygon(pts, fill=INK)

    # Disc radius, badge radius and cut-out gap (as fractions of the disc radius).
    r, rb, gap = (0.37 * s, 0.42, 0.20) if small else (0.293 * s, 0.30, 0.07)
    rb, gap, dist = rb * r, gap * r, 0.92 * r
    k = math.sqrt(0.5)
    shift = (dist + rb - r) / 2  # centre the disc+badge group on the tile
    cx = cy = h - shift * k
    bx = by = cx + dist * k

    circle(cx, cy, r, fill=AMBER)
    if small:
        circle(cx, cy, 0.24 * r, fill=INK)
    else:
        for g in (0.80, 0.64):
            circle(cx, cy, g * r, outline=INK, width=round(0.035 * r))
        circle(cx, cy, 0.32 * r, fill=CREAM)
        circle(cx, cy, 0.055 * r, fill=INK)
    circle(bx, by, rb + gap, fill=INK)
    circle(bx, by, rb, fill=CREAM)
    return im.resize((size, size), Image.LANCZOS)


def load_font(spec: str | None, size: int) -> ImageFont.FreeTypeFont:
    candidates = list(FONTS)
    if spec:
        path, _, idx = spec.partition(":")
        candidates.insert(0, (path, int(idx or 0)))
    for path, idx in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size, index=idx)
    sys.exit("No bold font found; pass --font PATH[:INDEX]")


def social_preview(master: Image.Image, font: str | None) -> Image.Image:
    im = Image.new("RGBA", (1280, 640), (20, 18, 16, 255))
    im.alpha_composite(master.resize((300, 300), Image.LANCZOS), (110, 170))
    d = ImageDraw.Draw(im)
    name = "EternalRichPresence"
    x, max_w = 470, 1280 - 470 - 90
    size = 84
    while load_font(font, size).getlength(name) > max_w:
        size -= 2
    d.text((x, 340), name, font=load_font(font, size), fill=CREAM, anchor="ls")
    tagline = "Apple Music and Spotify on your Discord profile"
    tsize = 34
    while load_font(font, tsize).getlength(tagline) > max_w:
        tsize -= 1
    d.text((x, 400), tagline, font=load_font(font, tsize), fill=(176, 166, 150, 255), anchor="ls")
    d.rounded_rectangle((x, 238, x + 64, 246), radius=4, fill=AMBER)
    return im


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--font", help="bold font for the social preview, PATH[:TTC_INDEX]")
    args = ap.parse_args()
    ASSETS.mkdir(exist_ok=True)

    master = draw_mark(1024)
    master.save(ASSETS / "icon-1024.png")
    master.resize((256, 256), Image.LANCZOS).save(ASSETS / "icon.png")
    draw_mark(64, small=True).save(ASSETS / "tray.png")
    frames = [
        draw_mark(n, small=True) if n <= SMALL_MAX else master.resize((n, n), Image.LANCZOS)
        for n in ICO_SIZES
    ]
    frames[-1].save(
        ASSETS / "icon.ico", sizes=[(n, n) for n in ICO_SIZES], append_images=frames[:-1]
    )
    social_preview(master, args.font).save(ASSETS / "social-preview.png")


if __name__ == "__main__":
    main()
