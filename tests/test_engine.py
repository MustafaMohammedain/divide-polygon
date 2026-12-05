# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""Pure-Python unit tests for Divide Polygon's analytical engine (no QGIS required)."""

import math
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "qgis_plugin"))

from divide_polygon.core.engine import CancelledError, DivideOptions, partition_polygon
from divide_polygon.core.geodesy import (
    LocalEqualAreaFrame,
    TransverseMercator,
    WGS84,
    geodesic_ring_area_check,
)
from divide_polygon.core.geometry import (
    area_below,
    cut_at_area,
    dissolve,
    normalize,
    poly_area,
    ring_area,
    rotate_poly,
    snap_vertices,
    split_axis,
)
from divide_polygon.core.units import from_square_metres, to_square_metres


def _rect(x0, y0, x1, y1):
    return [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]


def _rotated_L():
    # L-corridor rotated by 28 degrees
    raw = [
        (0.0, 0.0), (5000.0, 0.0), (5000.0, 1200.0),
        (1200.0, 1200.0), (1200.0, 4500.0), (0.0, 4500.0),
    ]
    return rotate_poly([raw], math.radians(-28.0))


def _holed_parcel():
    outer = [(0, 0), (4000, 0), (4200, 2600), (2000, 3600), (-200, 2500)]
    hole1 = [(600, 600), (600, 1400), (1400, 1400), (1400, 600)]
    hole2 = [(2200, 1000), (2200, 1800), (3100, 1800), (3100, 1000)]
    return [outer, hole1, hole2]


def _dogleg_corridor():
    pts = [
        (0.0, 0.0), (3200.0, 600.0), (3500.0, 1600.0), (2000.0, 1400.0),
        (3200.0, 4600.0), (6500.0, 5200.0), (6300.0, 6200.0), (2200.0, 5500.0),
        (800.0, 1800.0), (-200.0, 1500.0),
    ]
    return normalize([pts])


def test_geodesy_roundtrip_and_local_frame():
    tm = TransverseMercator(WGS84, lon0=57.0, k0=0.9996, fe=500000.0, fn=0.0)
    lon, lat = 58.3829, 23.5880
    e, n = tm.fwd(lon, lat)
    lon2, lat2 = tm.inv(e, n)
    assert abs(lon2 - lon) < 1e-10
    assert abs(lat2 - lat) < 1e-10

    frame = LocalEqualAreaFrame(58.0, 23.5)
    x, y = frame.fwd(58.01, 23.51)
    assert 950.0 < x < 1100.0
    assert 1050.0 < y < 1150.0
    lon_b, lat_b = frame.inv(x, y)
    assert abs(lon_b - 58.01) < 1e-10
    assert abs(lat_b - 23.51) < 1e-10


def test_local_frame_is_truly_equal_area():
    # 1 x 1 degree quadrangle, densified so straight chords follow the parallels
    lo0, la0, lo1, la1 = 58.0, 23.0, 59.0, 24.0
    n = 400
    pts = [(lo0 + (lo1 - lo0) * i / n, la0) for i in range(n)]
    pts += [(lo1, la0 + (la1 - la0) * i / n) for i in range(n)]
    pts += [(lo1 - (lo1 - lo0) * i / n, la1) for i in range(n)]
    pts += [(lo0, la1 - (la1 - la0) * i / n) for i in range(n)]
    frame = LocalEqualAreaFrame(58.5, 23.5)
    planar = ring_area([frame.fwd(*p) for p in pts])
    exact = geodesic_ring_area_check(lo0, la0, lo1, la1)
    assert abs(planar - exact) / exact < 1e-7


def test_local_frame_antimeridian():
    frame = LocalEqualAreaFrame(179.95, -17.0)
    x, y = frame.fwd(-179.95, -17.0)
    assert 5_000.0 < x < 15_000.0  # ~10 km east, not 40 000 km west
    lon, lat = frame.inv(x, y)
    assert abs(lon - (-179.95)) < 1e-9 and abs(lat + 17.0) < 1e-9


def test_units_conversion():
    assert abs(to_square_metres(1.0, "ha") - 10_000.0) < 1e-9
    assert abs(to_square_metres(2.5, "km2") - 2_500_000.0) < 1e-6
    assert abs(from_square_metres(4046.8564224, "ac") - 1.0) < 1e-9


def test_green_area_below_and_split_dissolve_with_holes():
    poly = normalize(_holed_parcel())
    total = poly_area(poly)
    c = cut_at_area(poly, 0, total * 0.5, -200.0, 4200.0)
    assert abs(area_below(poly, 0, c) - total * 0.5) < 1e-4

    sp = split_axis(poly, 0, c)
    a_lo = sum(poly_area(p) for p in sp["lo"])
    a_hi = sum(poly_area(p) for p in sp["hi"])
    assert abs(a_lo - total * 0.5) < 1e-3
    assert abs((a_lo + a_hi) - total) < 1e-3

    merged = dissolve(sp["lo"] + sp["hi"])
    assert len(merged) == 1
    assert abs(poly_area(merged[0]) - total) < 1e-3


def test_scale_independence_tiny_and_huge():
    # Tiny 10 m^2 urban plot (2m x 5m) -> 5 equal 2 m^2 parts
    tiny = _rect(0.0, 0.0, 5.0, 2.0)
    r_tiny = partition_polygon(tiny, DivideOptions(mode="count", parts=5, layout="grid"))
    assert len(r_tiny.pieces) == 5
    assert r_tiny.max_area_error_pct < 0.01

    # Giant 40,000 km^2 basin (200km x 200km) -> 16 equal parts
    huge = _rect(0.0, 0.0, 200_000.0, 200_000.0)
    r_huge = partition_polygon(huge, DivideOptions(mode="count", parts=16, layout="grid"))
    assert len(r_huge.pieces) == 16
    assert r_huge.max_area_error_pct < 0.01
    assert r_huge.mean_compactness_pp > 0.78


def test_rotated_L_auto_angle_exact():
    poly = _rotated_L()
    res = partition_polygon(poly, DivideOptions(mode="count", parts=10, layout="grid", zones=True, exact_zones=True))
    assert len(res.pieces) == 10
    assert res.max_area_error_pct < 0.05
    assert res.mean_compactness_pp > 0.70
    assert res.slivers == 0


def test_holed_parcel_preserves_area_and_holes():
    poly = normalize(_holed_parcel())
    in_area = poly_area(poly)
    res = partition_polygon(poly, DivideOptions(mode="count", parts=12, layout="grid"))
    assert len(res.pieces) == 12
    assert abs(sum(p.area for p in res.pieces) - in_area) / in_area < 1e-6
    assert res.max_area_error_pct < 0.05
    assert res.slivers == 0


def test_dogleg_corridor_exact_zones():
    poly = _dogleg_corridor()
    in_area = poly_area(poly)
    res = partition_polygon(
        poly, DivideOptions(mode="count", parts=14, layout="grid", zones=True, exact_zones=True)
    )
    assert len(res.pieces) == 14
    assert abs(sum(p.area for p in res.pieces) - in_area) / in_area < 1e-5
    assert res.max_area_error_pct < 0.5
    assert res.mean_compactness_pp > 0.65
    assert res.slivers == 0


def test_1d_parallel_strips_mode():
    poly = _rotated_L()
    res = partition_polygon(poly, DivideOptions(mode="count", parts=8, layout="strips"))
    assert len(res.pieces) == 8
    assert res.max_area_error_pct < 0.01
    assert sum(1 for p in res.pieces if p.is_multipart) == 0


def test_align_cuts_and_overlap():
    poly = _rect(0.0, 0.0, 4000.0, 3000.0)
    res_al = partition_polygon(poly, DivideOptions(mode="count", parts=12, layout="grid", align_cuts=True))
    assert len(res_al.pieces) == 12

    res_ov = partition_polygon(poly, DivideOptions(mode="count", parts=4, layout="grid", overlap=100.0))
    assert len(res_ov.pieces) == 4
    # Overlapped blocks have strictly larger summed area than non-overlapped polygon
    assert sum(p.area for p in res_ov.pieces) > poly_area(poly)


def test_cancellation_aborts_cleanly():
    poly = _rotated_L()
    with pytest.raises(CancelledError):
        partition_polygon(poly, DivideOptions(mode="count", parts=10), cancelled=lambda: True)


# ---------------------------------------------------------------------------
# Regression tests for review findings (exact count, exact area, precision)
# ---------------------------------------------------------------------------

_COMB = [
    (0, 0), (1000, 0), (1000, 1000), (850, 1000), (850, 200), (650, 200),
    (650, 1000), (350, 1000), (350, 200), (150, 200), (150, 1000), (0, 1000),
]


@pytest.mark.parametrize("parts", [5, 7, 9, 13])
@pytest.mark.parametrize("angle", [None, 0.0])
def test_comb_exact_count_and_area(parts, angle):
    res = partition_polygon([_COMB], DivideOptions(mode="count", parts=parts, angle_deg=angle))
    assert len(res.pieces) == parts
    assert res.max_area_error_pct < 0.01
    assert all(len(p.polys) == 1 for p in res.pieces)
    assert not res.warnings


def test_random_concave_polygons_fuzz():
    rng = random.Random(7)
    for _ in range(30):
        m = rng.randint(8, 24)
        pts = []
        for k in range(m):
            ang = 2 * math.pi * k / m + rng.uniform(-0.1, 0.1)
            rr = rng.uniform(300, 1000)
            pts.append((rr * math.cos(ang), rr * math.sin(ang)))
        n = rng.randint(3, 20)
        res = partition_polygon([pts], DivideOptions(mode="count", parts=n))
        a_in = poly_area(normalize([pts]))
        assert len(res.pieces) == n
        assert abs(sum(p.area for p in res.pieces) - a_in) / a_in < 1e-9
        assert res.max_area_error_pct < 0.1


def test_large_utm_coordinates_keep_full_precision():
    rect = [(0.0, 0.0), (20.0, 0.0), (20.0, 5.0), (0.0, 5.0)]
    utm = [(x + 500_000.0, y + 2_600_000.0) for x, y in rect]
    res = partition_polygon([utm], DivideOptions(mode="count", parts=7))
    assert len(res.pieces) == 7
    assert res.max_area_error_pct < 1e-6
    # Output reproduces the original corners bit-for-bit
    out_pts = {p for pr in res.pieces for poly in pr.polys for r in poly for p in r}
    for corner in utm:
        assert corner in out_pts


def _v_corridor():
    # Two arms meeting at an oblique 120-degree bend (genuinely needs 2 orientation zones)
    return normalize([[
        (0.0, 0.0), (4200.0, 0.0), (4200.0, 900.0),
        (1100.0, 900.0), (2600.0, 3500.0), (1820.0, 3950.0),
        (0.0, 800.0),
    ]])


@pytest.mark.parametrize("poly,parts", [(_dogleg_corridor(), 16), (_v_corridor(), 10)])
def test_zone_pieces_share_identical_vertices(poly, parts):
    res = partition_polygon(poly, DivideOptions(mode="count", parts=parts, zones=True))
    assert res.zones_count > 1
    pts = [p for pr in res.pieces for pl in pr.polys for r in pl for p in r]
    uniq = set(pts)
    # No two distinct vertices closer than 1 micrometre (would be a seam artefact)
    grid = {}
    for p in uniq:
        grid.setdefault((round(p[0], 3), round(p[1], 3)), []).append(p)
    for group in grid.values():
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                d = math.hypot(group[i][0] - group[j][0], group[i][1] - group[j][1])
                assert d > 1e-6


def test_snap_vertices_prefers_reference_points():
    ref = [(0.0, 0.0), (10.0, 0.0)]
    polys = [[[(1e-12, 0.0), (10.0, 1e-12), (5.0, 5.0)]]]
    out = snap_vertices(polys, ref, 1e-9)
    assert out[0][0][0] == (0.0, 0.0)
    assert out[0][0][1] == (10.0, 0.0)


def test_overlap_error_measured_on_core_block():
    poly = _rect(0.0, 0.0, 4000.0, 3000.0)
    res = partition_polygon(poly, DivideOptions(mode="count", parts=4, overlap=100.0))
    assert res.max_area_error_pct < 0.01
    assert all(p.area > p.core_area for p in res.pieces)


def test_large_part_count_is_exact():
    poly = _rect(0.0, 0.0, 10_000.0, 6_000.0)
    res = partition_polygon(poly, DivideOptions(mode="count", parts=150))
    assert len(res.pieces) == 150
    assert res.max_area_error_pct < 0.01
