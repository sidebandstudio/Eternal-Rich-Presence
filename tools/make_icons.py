# SPDX-License-Identifier: GPL-3.0-or-later
"""Regenerate the EternalRichPresence icon set in assets/ (needs Pillow).

    python tools/make_icons.py [--font PATH[:INDEX]]

The mark merges the three apps the program bridges: a white music note whose
head is a chat bubble (Discord), with three curved sound-wave flags (Spotify's
three arcs) coloured Discord blurple, Apple Music red-pink and Spotify green, on
a near-black squircle tile. The 1024 px master is drawn at 4x and downsampled;
icon.png and the large ICO frames are derived from it. At 48 px and below, a
simplified mark with a heavier note and thicker, tighter flags is drawn instead
so the colours do not blur together.
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ASSETS = Path(__file__).resolve().parent.parent / "assets"
INK, WHITE = (12, 12, 12, 255), (255, 255, 255, 255)
FLAGS = ((88, 101, 242, 255), (250, 45, 72, 255), (30, 215, 96, 255))  # blurple, red, green
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
SMALL_MAX = 48  # frames at or below this size use the simplified mark
FONTS = (  # (path, ttc index) tried in order for the social preview
    ("/System/Library/Fonts/Avenir Next.ttc", 2),  # Demi Bold
    ("C:/Windows/Fonts/segoeuib.ttf", 0),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
)
# Note geometry in design units: stem width, head radius, flag thickness and
# gap, flag curve radius and reach, stem length, and the mark's share of the tile.
LARGE = dict(w=72, r=118, t=54, gap=26, R=230, reach=215, stem=380, fit=0.51)
SMALL = dict(w=104, r=150, t=86, gap=22, R=240, reach=225, stem=380, fit=0.80)


def draw_note(p: dict) -> Image.Image:
    """Draw the note on a transparent layer, cropped to its bounding box."""
    k = 4  # design units to layer pixels
    im = Image.new("RGBA", (1100 * k, 1100 * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    x0, y0 = 400, 100  # stem's right edge and top
    w, r, t = p["w"], p["r"], p["t"]

    def circle(x, y, rad, fill):
        d.ellipse([v * k for v in (x - rad, y - rad, x + rad, y + rad)], fill=fill)

    for i, colour in enumerate(FLAGS):  # three flags, each an arc bowing upward
        top = y0 + 10 + i * (t + p["gap"])
        cx, cy, R = x0 + 0.42 * p["reach"], top + p["R"], p["R"]
        a0 = 360 - math.degrees(math.acos((x0 - w / 2 - cx) / R))
        a1 = 360 - math.degrees(math.acos((x0 + p["reach"] - cx) / R))
        d.arc([v * k for v in (cx - R, cy - R, cx + R, cy + R)], a0, a1, colour, t * k)
        mid = R - t / 2  # round cap on the free end
        circle(
            cx + mid * math.cos(math.radians(a1)),
            cy + mid * math.sin(math.radians(a1)),
            t / 2,
            colour,
        )
    hx, hy = x0 - r, y0 + p["stem"]  # head centre: head and stem share a right edge
    circle(x0 - w / 2, y0 + w / 2, w / 2, WHITE)  # round top, square foot into the head
    d.rectangle([v * k for v in (x0 - w, y0 + w / 2, x0, hy)], fill=WHITE)
    circle(hx, hy, r, WHITE)

    # Chat-bubble tail at the lower left of the head, its tip rounded by a
    # circle tangent to both sides.
    def on_head(angle, dist=1.0):
        rad = math.radians(angle)
        return hx + dist * r * math.cos(rad), hy + dist * r * math.sin(rad)

    b0, tip, b1 = on_head(115), on_head(135, 1.5), on_head(155)
    sides = [(bx - tip[0], by - tip[1]) for bx, by in (b0, b1)]
    u0, u1 = [(x / math.hypot(x, y), y / math.hypot(x, y)) for x, y in sides]
    half = math.acos(u0[0] * u1[0] + u0[1] * u1[1]) / 2
    rt = 0.09 * r
    bis = (u0[0] + u1[0], u0[1] + u1[1])
    bis = [v / math.hypot(*bis) * rt / math.sin(half) for v in bis]
    along = rt / math.tan(half)
    t0 = (tip[0] + u0[0] * along, tip[1] + u0[1] * along)
    t1 = (tip[0] + u1[0] * along, tip[1] + u1[1] * along)
    d.polygon([(x * k, y * k) for x, y in (b0, t0, t1, b1, (hx, hy))], fill=WHITE)
    circle(tip[0] + bis[0], tip[1] + bis[1], rt, WHITE)
    return im.crop(im.getbbox())


def draw_mark(size: int, small: bool = False) -> Image.Image:
    s = size * 4
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # Squircle tile (superellipse, n=5) filling the canvas.
    h = s / 2
    pts = []
    for i in range(1440):
        c, n = math.cos(i * math.pi / 720), math.sin(i * math.pi / 720)
        pts.append(tuple(h + h * math.copysign(abs(v) ** 0.4, v) for v in (c, n)))
    d.polygon(pts, fill=INK)

    p = SMALL if small else LARGE
    note = draw_note(p)
    scale = p["fit"] * s / max(note.size)
    note = note.resize((round(note.width * scale), round(note.height * scale)), Image.LANCZOS)
    im.alpha_composite(note, (round(h - note.width / 2), round(h - note.height / 2)))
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
    im = Image.new("RGBA", (1280, 640), (26, 26, 30, 255))
    im.alpha_composite(master.resize((300, 300), Image.LANCZOS), (110, 170))
    d = ImageDraw.Draw(im)
    name = "EternalRichPresence"
    x, max_w = 470, 1280 - 470 - 90
    size = 84
    while load_font(font, size).getlength(name) > max_w:
        size -= 2
    d.text((x, 340), name, font=load_font(font, size), fill=WHITE, anchor="ls")
    tagline = "Apple Music and Spotify on your Discord profile"
    tsize = 34
    while load_font(font, tsize).getlength(tagline) > max_w:
        tsize -= 1
    d.text((x, 400), tagline, font=load_font(font, tsize), fill=(161, 161, 170, 255), anchor="ls")
    for i, colour in enumerate(FLAGS):  # accent rule in the three flag colours
        d.rounded_rectangle((x + 34 * i, 238, x + 34 * i + 26, 246), radius=4, fill=colour)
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
