# SPDX-License-Identifier: GPL-3.0-or-later
"""Regenerate the EternalRichPresence logo and icon set in assets/.

    pip install pillow resvg-py
    python tools/make_icons.py [--font PATH] [--font-index N]

The committed files were made on macOS with resvg-py 0.5.0 and Pillow 13; the
social preview is set in Avenir Next Demi Bold there, so regenerate it on macOS
(or pass --font) to keep the lettering; the icons do not depend on a font.

The mark is a vinyl record that borrows one idea from each service the app
connects: the grooves are three stacked green arcs outlined in black (Spotify),
the centre label is a white note on a red-pink gradient (Apple Music), and the
status dot cut into the record's edge is a blurple face (Discord). It is drawn here as
SVG, which is the source of truth (assets/logo.svg, assets/logo-small.svg);
every PNG and the ICO are rendered from those two files. At 48 px and below
the grooves, the note and the face turn to mush, so those sizes use the small
mark: a bigger record, one groove, a plain label and a heavier, plain dot.
"""

from __future__ import annotations

import argparse
import io
import math
import sys
from pathlib import Path

import resvg_py
from PIL import Image, ImageDraw, ImageFont

ASSETS = Path(__file__).resolve().parent.parent / "assets"
S = 1024  # viewBox
INK = "#0C0C0C"  # tile, groove outlines and the cut-out around the dot
DISC = "#FFF3DD"
GROOVE = "#1ED760"  # Spotify green
OUTLINE = 0.032  # black outline around each groove, as a fraction of the record radius
LABEL = ("#FB5C74", "#FA233B")  # Apple Music style red-pink, top to bottom
NOTE = "#FFFFFF"
DOT = "#5865F2"  # Discord blurple
EYES = "#FFFFFF"
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
SMALL_MAX = 48  # sizes at or below this use the small mark
FONTS = (  # (path, ttc index) tried in order for the social preview
    ("/System/Library/Fonts/Avenir Next.ttc", 2),  # Demi Bold
    ("C:/Windows/Fonts/segoeuib.ttf", 0),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
)


def _squircle() -> str:
    """Superellipse (n=5) tile filling the viewBox, as an SVG path."""
    h, pts = S / 2, []
    for i in range(240):
        t = math.tau * i / 240
        x, y = (h + h * math.copysign(abs(v) ** 0.4, v) for v in (math.cos(t), math.sin(t)))
        pts.append(f"{x:.1f},{y:.1f}")
    return "M" + " L".join(pts) + "Z"


def _arc(cx: float, r: float, half_span: float, width: float, outline: float) -> str:
    """A groove: a round-capped green arc with a black outline, centred on the record and
    leaning 10 degrees left of top."""
    a1, a2 = (math.radians(-100 + d) for d in (-half_span, half_span))
    x1, y1, x2, y2 = (cx + r * f(a) for a in (a1, a2) for f in (math.cos, math.sin))
    d = f"M{x1:.1f} {y1:.1f} A{r:.1f} {r:.1f} 0 0 1 {x2:.1f} {y2:.1f}"
    return "".join(
        f'<path d="{d}" fill="none" stroke="{colour}" stroke-width="{w:.1f}" '
        'stroke-linecap="round"/>'
        for colour, w in ((INK, width + 2 * outline), (GROOVE, width))
    )


def _note(c: float, u: float) -> str:
    """A single eighth note, optically centred on the label; u = label radius / 100."""
    hx, hy = c - 13 * u, c + 33 * u
    sx, top, w = hx + 23 * u, c - 58 * u, 11 * u
    left = sx - w / 2
    return (
        f'<g fill="{NOTE}"><ellipse cx="{hx:.1f}" cy="{hy:.1f}" rx="{28 * u:.1f}" '
        f'ry="{21 * u:.1f}" transform="rotate(-22 {hx:.1f} {hy:.1f})"/>'
        f'<rect x="{left:.1f}" y="{top:.1f}" width="{w:.1f}" height="{hy - top:.1f}" '
        f'rx="{w / 2:.1f}"/>'
        f'<path d="M{left:.1f} {top + 2 * u:.1f} '
        f"C{sx + 6 * u:.1f} {top + 2 * u:.1f}, {sx + 14 * u:.1f} {top + 14 * u:.1f}, "
        f"{sx + 28 * u:.1f} {top + 22 * u:.1f} "
        f"C{sx + 44 * u:.1f} {top + 31 * u:.1f}, {sx + 44 * u:.1f} {top + 50 * u:.1f}, "
        f"{sx + 34 * u:.1f} {top + 64 * u:.1f} "
        f"C{sx + 36 * u:.1f} {top + 48 * u:.1f}, {sx + 24 * u:.1f} {top + 40 * u:.1f}, "
        f'{left:.1f} {top + 34 * u:.1f} Z"/></g>'
    )


def mark_svg(small: bool = False) -> str:
    # Record radius, then the dot's radius and cut-out gap as fractions of it.
    r, rb, gap = (0.37 * S, 0.42, 0.20) if small else (0.293 * S, 0.30, 0.075)
    rb, gap, dist = rb * r, gap * r, (1.0 if small else 0.92) * r
    k = math.sqrt(0.5)
    c = S / 2 - (dist + rb - r) / 2 * k  # centre the record + dot group on the tile
    b = c + dist * k
    if small:
        grooves = _arc(c, 0.66 * r, 52, 0.15 * r, 1.3 * OUTLINE * r)
        label_r, note, eyes = 0.30 * r, "", ""
    else:
        grooves = "".join(
            _arc(c, rr * r, span, w * r, OUTLINE * r)
            for rr, span, w in ((0.857, 60, 0.098), (0.647, 52, 0.086), (0.447, 42, 0.074))
        )
        label_r = 0.32 * r
        note = _note(c, label_r * 0.98 / 100)
        eyes = "".join(
            f'<ellipse cx="{b + side * 0.36 * rb:.1f}" cy="{b + 0.04 * rb:.1f}" '
            f'rx="{0.17 * rb:.1f}" ry="{0.2125 * rb:.1f}" fill="{EYES}"/>'
            for side in (-1, 1)
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {S} {S}" role="img" '
        'aria-label="EternalRichPresence">'
        '<defs><linearGradient id="label" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{LABEL[0]}"/><stop offset="1" stop-color="{LABEL[1]}"/>'
        f'</linearGradient><mask id="cut"><rect width="{S}" height="{S}" fill="#fff"/>'
        f'<circle cx="{b:.1f}" cy="{b:.1f}" r="{rb + gap:.1f}" fill="#000"/></mask></defs>'
        f'<path d="{_squircle()}" fill="{INK}"/>'
        f'<g mask="url(#cut)"><circle cx="{c:.1f}" cy="{c:.1f}" r="{r:.1f}" fill="{DISC}"/>'
        f'{grooves}<circle cx="{c:.1f}" cy="{c:.1f}" r="{label_r:.1f}" fill="url(#label)"/>'
        f'{note}</g><circle cx="{b:.1f}" cy="{b:.1f}" r="{rb:.1f}" fill="{DOT}"/>{eyes}</svg>\n'
    )


def render(svg: str, px: int) -> Image.Image:
    png = resvg_py.svg_to_bytes(svg_string=svg, width=px, height=px)
    return Image.open(io.BytesIO(png)).convert("RGBA")


def load_font(path: str | None, index: int, size: int) -> ImageFont.FreeTypeFont:
    for p, i in ((path, index), *FONTS) if path else FONTS:
        if Path(p).exists():
            return ImageFont.truetype(p, size, index=i)
    sys.exit("No bold font found; pass --font PATH [--font-index N]")


def social_preview(full: str, font: str | None, index: int) -> Image.Image:
    im = Image.new("RGBA", (1280, 640), (30, 31, 38, 255))
    im.alpha_composite(render(full, 300), (110, 170))
    d = ImageDraw.Draw(im)
    x, max_w = 470, 1280 - 470 - 90
    lines = (
        ("EternalRichPresence", 84, 320, (255, 255, 255, 255)),
        ("Apple Music and Spotify on your Discord profile", 34, 382, (170, 172, 184, 255)),
    )
    for text, size, y, fill in lines:
        while load_font(font, index, size).getlength(text) > max_w:
            size -= 1
        d.text((x, y), text, font=load_font(font, index, size), fill=fill, anchor="ls")
    return im


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--font", help="bold font file for the social preview")
    ap.add_argument("--font-index", type=int, default=0, help="face index inside a .ttc")
    args = ap.parse_args()
    ASSETS.mkdir(exist_ok=True)

    full, small = mark_svg(), mark_svg(small=True)
    (ASSETS / "logo.svg").write_text(full, encoding="utf-8", newline="\n")
    (ASSETS / "logo-small.svg").write_text(small, encoding="utf-8", newline="\n")
    render(full, 1024).save(ASSETS / "icon-1024.png")
    render(full, 256).save(ASSETS / "icon.png")
    render(small, 64).save(ASSETS / "tray.png")
    frames = [render(small if n <= SMALL_MAX else full, n) for n in ICO_SIZES]
    frames[-1].save(
        ASSETS / "icon.ico", sizes=[(n, n) for n in ICO_SIZES], append_images=frames[:-1]
    )
    social_preview(full, args.font, args.font_index).save(ASSETS / "social-preview.png")


if __name__ == "__main__":
    main()
