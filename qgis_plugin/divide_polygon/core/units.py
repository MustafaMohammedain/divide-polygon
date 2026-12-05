# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""Area unit conversion helpers for projected and geographic workflows."""

from typing import Dict, Tuple

# key -> (display label, short symbol, square metres per 1 unit)
AREA_UNITS: Dict[str, Tuple[str, str, float]] = {
    "m2": ("Square metres", "m²", 1.0),
    "ha": ("Hectares", "ha", 10_000.0),
    "km2": ("Square kilometres", "km²", 1_000_000.0),
    "ac": ("Acres", "ac", 4046.8564224),
    "ft2": ("Square feet", "ft²", 0.09290304),
    "mi2": ("Square miles", "mi²", 2_589_988.110336),
}

DEFAULT_AREA_UNIT = "ha"

AREA_UNIT_KEYS = tuple(AREA_UNITS.keys())
AREA_UNIT_LABELS = tuple(f"{AREA_UNITS[k][0]} ({AREA_UNITS[k][1]})" for k in AREA_UNIT_KEYS)


def to_square_metres(value: float, unit_key: str) -> float:
    """Convert an area value from unit_key into square metres."""
    if unit_key not in AREA_UNITS:
        raise ValueError(f"Unsupported area unit: {unit_key!r}")
    return float(value) * AREA_UNITS[unit_key][2]


def from_square_metres(area_m2: float, unit_key: str) -> float:
    """Convert square metres into unit_key."""
    if unit_key not in AREA_UNITS:
        raise ValueError(f"Unsupported area unit: {unit_key!r}")
    return float(area_m2) / AREA_UNITS[unit_key][2]


def unit_symbol(unit_key: str) -> str:
    """Return short display symbol for unit_key."""
    return AREA_UNITS[unit_key][1]


def format_area(area_m2: float, unit_key: str = "ha") -> str:
    """Format an area (given in m²) cleanly in unit_key."""
    val = from_square_metres(area_m2, unit_key)
    sym = unit_symbol(unit_key)
    if abs(val) >= 1000:
        return f"{val:,.1f} {sym}"
    if abs(val) >= 10:
        return f"{val:,.2f} {sym}"
    return f"{val:,.4f} {sym}"
