# SPDX-License-Identifier: GPL-3.0-or-later
"""The committed logo and icon set has the sizes and formats the app and the build expect.

Reads file headers with the standard library only, so it runs on the CI job
that installs nothing but pytest and ruff.
"""

from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ASSETS = Path(__file__).resolve().parent.parent / "assets"
PNG_SIG = b"\x89PNG\r\n\x1a\n"
ICO_SIZES = {16, 20, 24, 32, 40, 48, 64, 128, 256}


def png_header(data: bytes) -> tuple[int, int, int, int]:
    """(width, height, bit depth, colour type) from a PNG's IHDR chunk."""
    assert data[:8] == PNG_SIG, "not a PNG"
    assert data[12:16] == b"IHDR"
    return struct.unpack(">IIBB", data[16:26])


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("icon-1024.png", (1024, 1024)),
        ("icon.png", (256, 256)),
        ("tray.png", (64, 64)),
        ("social-preview.png", (1280, 640)),
    ],
)
def test_png_is_rgba_at_the_expected_size(name, size):
    width, height, depth, colour = png_header((ASSETS / name).read_bytes())
    assert (width, height) == size
    assert (depth, colour) == (8, 6), "expected 8-bit RGBA"


def test_ico_frames_are_rgba_pngs_at_every_size():
    data = (ASSETS / "icon.ico").read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind) == (0, 1), "not an ICO"
    seen = set()
    for i in range(count):
        width, height, _, _, _, _, length, offset = struct.unpack(
            "<BBBBHHII", data[6 + 16 * i : 22 + 16 * i]
        )
        size = (width or 256, height or 256)
        assert length > 0 and offset + length <= len(data), f"frame {size} is out of bounds"
        frame_w, frame_h, depth, colour = png_header(data[offset : offset + length])
        assert (frame_w, frame_h) == size, "directory entry and frame disagree"
        assert (depth, colour) == (8, 6), f"frame {size} is not 8-bit RGBA"
        seen.add(size[0])
    assert seen == ICO_SIZES


@pytest.mark.parametrize("name", ["logo.svg", "logo-small.svg"])
def test_svg_source_is_a_square_mark(name):
    root = ET.parse(ASSETS / name).getroot()
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    assert root.get("viewBox") == "0 0 1024 1024"


def test_the_apple_music_icon_copy_is_gone():
    assert not (ASSETS.parent / "Apple_Music_Icon.png").exists()
