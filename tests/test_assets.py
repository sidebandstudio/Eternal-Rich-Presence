# SPDX-License-Identifier: GPL-3.0-or-later
"""The committed icon set exists at the sizes the build, tray and Discord need.

Stdlib only: CI installs just pytest and ruff, so the PNG and ICO headers are
parsed by hand. Regenerate the assets with ``python tools/make_icons.py``.
"""

import struct
from pathlib import Path

import pytest

ASSETS = Path(__file__).resolve().parent.parent / "assets"
PNG_SIG = b"\x89PNG\r\n\x1a\n"
RGBA = 6  # PNG colour type for truecolour with alpha


def png_header(data: bytes) -> tuple[int, int, int, int]:
    """Return (width, height, bit depth, colour type) from a PNG's IHDR."""
    assert data[:8] == PNG_SIG, "not a PNG"
    assert data[12:16] == b"IHDR"
    width, height, depth, colour = struct.unpack(">IIBB", data[16:26])
    return width, height, depth, colour


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("icon-1024.png", (1024, 1024)),
        ("icon.png", (256, 256)),
        ("tray.png", (64, 64)),
        ("social-preview.png", (1280, 640)),
    ],
)
def test_png_size_and_rgba(name, size):
    width, height, depth, colour = png_header((ASSETS / name).read_bytes())
    assert (width, height) == size
    assert (depth, colour) == (8, RGBA)


def test_ico_has_every_frame():
    data = (ASSETS / "icon.ico").read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind) == (0, 1), "not an ICO"
    sizes = set()
    for i in range(count):
        w, h, _, _, _, _, length, offset = struct.unpack(
            "<BBBBHHII", data[6 + 16 * i : 22 + 16 * i]
        )
        w, h = w or 256, h or 256  # 0 means 256 in the directory
        frame = data[offset : offset + length]
        if frame[:8] == PNG_SIG:  # PNG-compressed frame: check it agrees
            assert png_header(frame)[:2] == (w, h)
        sizes.add((w, h))
    assert sizes == {(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 128, 256)}
