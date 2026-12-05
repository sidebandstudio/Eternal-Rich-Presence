# EternalRichPresence — Discord Rich Presence for Apple Music & Spotify
# Copyright (C) 2026 Ali Younes (@whoisaldo)
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the
# Free Software Foundation, either version 3 of the License, or (at your
# option) any later version. See <https://www.gnu.org/licenses/> for details.

"""Tests for app_info's shared helpers."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app_info import (  # noqa: E402
    EMBEDDED_CLIENT_ID,
    PLACEHOLDER_CLIENT_ID,
    is_valid_client_id,
)


@pytest.mark.parametrize(
    "value",
    [EMBEDDED_CLIENT_ID, "12345678901234567", "18446744073709551615", "  1475237860218241064\n"],
)
def test_valid_client_ids(value):
    assert is_valid_client_id(value)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        PLACEHOLDER_CLIENT_ID,
        "1234",  # too short to be a snowflake
        "123456789012345678901",  # longer than any 64-bit id
        "١٤٧٥٢٣٧٨٦٠٢١٨٢٤١٠٦٤",  # Arabic-Indic digits pass str.isdigit()
        "¹⁴⁷⁵²³⁷⁸⁶⁰²¹⁸²⁴¹⁰⁶⁴",  # superscripts too
        "1475237860218241064'; import os",
        "1475 2378 6021 8241 064",
        "-1475237860218241064",
    ],
)
def test_invalid_client_ids(value):
    assert not is_valid_client_id(value)


def test_int_client_id_from_unquoted_config_is_accepted():
    assert is_valid_client_id(1475237860218241064)
