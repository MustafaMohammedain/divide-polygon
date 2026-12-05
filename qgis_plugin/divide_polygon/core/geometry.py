# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""Analytical planar polygon geometry kernel (zero external dependencies).

Ported from the author's own GeoTools Flight Planner engine and hardened with scale-independent
tolerances so it works identically on 10 m^2 urban parcels and 100,000 km^2
regional AOIs.

Convention:
- A Point is a 2-tuple ``(x, y)`` of floats.
- A Ring is a list of Points, **open** (no closing duplicate vertex).
- A Polygon is a list of Rings: ``poly[0]`` is the exterior ring (CCW, positive
  signed area) and ``poly[1:]`` are interior holes (CW, negative signed area).
"""

import math
from typing import Dict, List, Optional, Sequence, Tuple

Point = Tuple[float, float]
Ring = List[Point]
Polygon = List[Ring]
BBox = Tuple[float, float, float, float]


# ---------------------------------------------------------------------------
# Basic planar measurements and cleanup
# ---------------------------------------------------------------------------


def ring_area(ring: Sequence[Point]) -> float:
    """Signed area of an open ring (>0 CCW, <0 CW)."""
    n = len(ring)
    if n < 3:
        return 0.0
    s = 0.0
    jx, jy = ring[-1]
    for ix, iy in ring:
        s += jx * iy - ix * jy
        jx, jy = ix, iy
    return 0.5 * s


def poly_area(poly: Sequence[Ring]) -> float:
    """Total signed area of a polygon (outer minus holes)."""
    return sum(ring_area(r) for r in poly)


def ring_perimeter(ring: Sequence[Point]) -> float:
    """Perimeter length of an open ring."""
    n = len(ring)
    if n < 2:
        return 0.0
    total = 0.0
    ax, ay = ring[-1]
    for bx, by in ring:
        total += math.hypot(bx - ax, by - ay)
        ax, ay = bx, by
    return total


def poly_perimeter(poly: Sequence[Ring]) -> float:
    """Total boundary length of a polygon (outer + holes)."""
    return sum(ring_perimeter(r) for r in poly)


def polsby_popper(poly: Sequence[Ring]) -> float:
    """Polsby-Popper compactness index 4*pi*A / P^2 in [0, 1] (circle = 1)."""
    a = poly_area(poly)
    p = poly_perimeter(poly)
    if a <= 0.0 or p <= 0.0:
        return 0.0
    return (4.0 * math.pi * a) / (p * p)


def clean_line(pts: Sequence[Point], eps: float = 1e-9) -> Ring:
    """Drop consecutive duplicate vertices within eps."""
    out: Ring = []
    for p in pts:
        if not out:
            out.append((float(p[0]), float(p[1])))
        else:
            q = out[-1]
            if abs(p[0] - q[0]) > eps or abs(p[1] - q[1]) > eps:
                out.append((float(p[0]), float(p[1])))
    return out


def clean_ring(ring: Sequence[Point], eps: float = 1e-9) -> Ring:
    """Clean an open ring, removing consecutive duplicates and closing duplicate."""
    out = clean_line(ring, eps)
    while (
        len(out) > 1
        and abs(out[0][0] - out[-1][0]) <= eps
        and abs(out[0][1] - out[-1][1]) <= eps
    ):
        out.pop()
    return out


def normalize(poly: Sequence[Sequence[Point]], eps: float = 1e-9) -> Polygon:
    """Normalize ring winding (outer CCW, holes CW) and drop degenerate rings."""
    out: Polygon = []
    for idx, raw in enumerate(poly):
        r = clean_ring(raw, eps)
        if len(r) < 3:
            if idx == 0:
                return []
            continue
        a = ring_area(r)
        if abs(a) <= 1e-12:
            if idx == 0:
                return []
            continue
        if (idx == 0) != (a > 0.0):
            r = list(reversed(r))
        out.append(r)
    if not out or ring_area(out[0]) <= 0.0:
        return []
    return out


def bbox(poly: Sequence[Ring]) -> BBox:
    """Axis-aligned bounding box ``(min_x, min_y, max_x, max_y)`` of outer ring."""
    outer = poly[0]
    x0 = x1 = outer[0][0]
    y0 = y1 = outer[0][1]
    for x, y in outer:
        if x < x0:
            x0 = x
        elif x > x1:
            x1 = x
        if y < y0:
            y0 = y
        elif y > y1:
            y1 = y
    return (x0, y0, x1, y1)


def poly_span(poly: Sequence[Ring]) -> float:
    """Maximum horizontal or vertical extent of poly."""
    x0, y0, x1, y1 = bbox(poly)
    return max(x1 - x0, y1 - y0, 1e-9)


def in_ring(pt: Point, ring: Sequence[Point]) -> bool:
    """Ray-casting point-in-ring test."""
    x, y = pt
    inside = False
    n = len(ring)
    if n < 3:
        return False
    xj, yj = ring[-1]
    for xi, yi in ring:
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        xj, yj = xi, yi
    return inside


def in_poly(pt: Point, poly: Sequence[Ring]) -> bool:
    """Return True if pt lies inside outer ring and outside all holes."""
    if not in_ring(pt, poly[0]):
        return False
    for hole in poly[1:]:
        if in_ring(pt, hole):
            return False
    return True


def seg_dist2(p: Point, a: Point, b: Point) -> float:
    """Squared distance from point p to segment ab."""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    length2 = dx * dx + dy * dy
    if length2 > 0.0:
        t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length2
        if t < 0.0:
            t = 0.0
        elif t > 1.0:
            t = 1.0
    else:
        t = 0.0
    rx = a[0] + t * dx - p[0]
    ry = a[1] + t * dy - p[1]
    return rx * rx + ry * ry


def boundary_dist(p: Point, poly: Sequence[Ring]) -> float:
    """Unsigned distance from point p to the nearest boundary edge of poly."""
    best = math.inf
    for r in poly:
        if not r:
            continue
        ax, ay = r[-1]
        for bx, by in r:
            q = seg_dist2(p, (ax, ay), (bx, by))
            if q < best:
                best = q
            ax, ay = bx, by
    return math.sqrt(best)


def rotate_poly(poly: Sequence[Ring], ang: float) -> Polygon:
    """Rotate polygon into frame turned by ang: u = x cos + y sin, v = -x sin + y cos."""
    c = math.cos(ang)
    s = math.sin(ang)
    return [[(x * c + y * s, -x * s + y * c) for x, y in r] for r in poly]


def unrotate_pt(p: Point, ang: float) -> Point:
    """Inverse rotation of a point from zone frame back to part frame."""
    c = math.cos(ang)
    s = math.sin(ang)
    return (p[0] * c - p[1] * s, p[0] * s + p[1] * c)


def unrotate_poly(poly: Sequence[Ring], ang: float) -> Polygon:
    """Inverse rotation of a polygon from zone frame back to part frame."""
    c = math.cos(ang)
    s = math.sin(ang)
    return [[(u * c - v * s, u * s + v * c) for u, v in r] for r in poly]


def centroid(poly: Sequence[Ring]) -> Point:
    """Area-weighted planar centroid of a polygon."""
    a2 = 0.0
    cx = 0.0
    cy = 0.0
    for r in poly:
        if len(r) < 3:
            continue
        jx, jy = r[-1]
        for ix, iy in r:
            f = jx * iy - ix * jy
            a2 += f
            cx += (jx + ix) * f
            cy += (jy + iy) * f
            jx, jy = ix, iy
    if abs(a2) > 1e-18:
        return (cx / (3.0 * a2), cy / (3.0 * a2))
    return poly[0][0]


def interior_point(poly: Sequence[Ring]) -> Point:
    """Return a point well inside poly (midpoint of longest horizontal chord)."""
    b = bbox(poly)
    span_y = b[3] - b[1]
    eps = max(1e-11, span_y * 1e-9)
    best: Optional[Point] = None
    best_len = -1.0
    for f in (0.5, 0.3, 0.7, 0.15, 0.85, 0.4, 0.6):
        y = b[1] + span_y * f + eps
        xs: List[float] = []
        for r in poly:
            if len(r) < 3:
                continue
            ax, ay = r[-1]
            for bx, by in r:
                if (ay > y) != (by > y):
                    xs.append(ax + (y - ay) * (bx - ax) / (by - ay))
                ax, ay = bx, by
        xs.sort()
        for k in range(0, len(xs) - 1, 2):
            length = xs[k + 1] - xs[k]
            if length > best_len:
                best_len = length
                best = (0.5 * (xs[k] + xs[k + 1]), y)
    return best if best is not None else centroid(poly)


def interior_ring_point(ring: Sequence[Point]) -> Point:
    """Return a point strictly inside a simple ring."""
    r = list(ring) if ring_area(ring) > 0.0 else list(reversed(ring))
    return interior_point([r])


# ---------------------------------------------------------------------------
# Convex hull and minimum-area bounding rectangle (rotating calipers)
# ---------------------------------------------------------------------------


def convex_hull(pts: Sequence[Point]) -> Ring:
    """Andrew's monotone chain convex hull (CCW, open)."""
    p = sorted(set(pts))
    if len(p) < 3:
        return list(p)

    def cross(o: Point, a: Point, b: Point) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lo: Ring = []
    for q in p:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], q) <= 0.0:
            lo.pop()
        lo.append(q)
    hi: Ring = []
    for q in reversed(p):
        while len(hi) >= 2 and cross(hi[-2], hi[-1], q) <= 0.0:
            hi.pop()
        hi.append(q)
    return lo[:-1] + hi[:-1]


def min_rect(poly: Sequence[Ring]) -> Dict[str, float]:
    """Minimum-area oriented bounding rectangle: ``{ang, w, h, area}``."""
    h = convex_hull(poly[0])
    n = len(h)
    if n < 3:
        return {"ang": 0.0, "w": 0.0, "h": 0.0, "area": 0.0}
    best: Optional[Dict[str, float]] = None
    for i in range(n):
        a = h[i]
        b = h[(i + 1) % n]
        ang = math.atan2(b[1] - a[1], b[0] - a[0])
        c = math.cos(ang)
        s = math.sin(ang)
        u0 = v0 = math.inf
        u1 = v1 = -math.inf
        for px, py in h:
            u = px * c + py * s
            v = -px * s + py * c
            if u < u0:
                u0 = u
            if u > u1:
                u1 = u
            if v < v0:
                v0 = v
            if v > v1:
                v1 = v
        w = u1 - u0
        ht = v1 - v0
        area = w * ht
        if best is None or area < best["area"] - 1e-12 * max(1.0, area):
            best = {
                "ang": ang % math.pi,
                "w": w,
                "h": ht,
                "area": area,
            }
    return best if best is not None else {"ang": 0.0, "w": 0.0, "h": 0.0, "area": 0.0}


def obb_fill(poly: Sequence[Ring]) -> float:
    """Ratio of polygon area to its oriented minimum bounding box area."""
    mr = min_rect(poly)
    if mr["area"] <= 0.0:
        return 0.0
    return poly_area(poly) / mr["area"]


def extent_at(poly: Sequence[Ring], ang: float) -> Tuple[float, float]:
    """Extent ``(U, V)`` of poly along direction ang and perpendicular to it."""
    c = math.cos(ang)
    s = math.sin(ang)
    u0 = v0 = math.inf
    u1 = v1 = -math.inf
    for px, py in poly[0]:
        u = px * c + py * s
        v = -px * s + py * c
        if u < u0:
            u0 = u
        if u > u1:
            u1 = u
        if v < v0:
            v0 = v
        if v > v1:
            v1 = v
    return (u1 - u0, v1 - v0)


# ---------------------------------------------------------------------------
# Analytical Green's-theorem area integration and exact axis splitting
# ---------------------------------------------------------------------------


def area_below(poly: Sequence[Ring], axis: int, t: float) -> float:
    """Exact area of poly on the low side of ``coord[axis] = t`` in O(V).

    Uses Green's theorem directly on each edge clipped against the half-plane
    ``coord[axis] < t`` (no polygon allocations; handles arbitrary concavities
    and holes automatically).
    """
    s = 0.0
    if axis == 0:
        for r in poly:
            if len(r) < 3:
                continue
            ax, ay = r[-1]
            for bx, by in r:
                ea = ax < t
                eb = bx < t
                if ea or eb:
                    x0, y0, x1, y1 = ax, ay, bx, by
                    if not ea or not eb:
                        f = (t - ax) / (bx - ax)
                        my = ay + f * (by - ay)
                        if ea:
                            x1, y1 = t, my
                        else:
                            x0, y0 = t, my
                    s -= 0.5 * (y0 + y1) * (x1 - x0)
                ax, ay = bx, by
    else:
        for r in poly:
            if len(r) < 3:
                continue
            ax, ay = r[-1]
            for bx, by in r:
                ea = ay < t
                eb = by < t
                if ea or eb:
                    x0, y0, x1, y1 = ax, ay, bx, by
                    if not ea or not eb:
                        f = (t - ay) / (by - ay)
                        mx = ax + f * (bx - ax)
                        if ea:
                            x1, y1 = mx, t
                        else:
                            x0, y0 = mx, t
                    s += 0.5 * (x0 + x1) * (y1 - y0)
                ax, ay = bx, by
    return s


def cut_at_area(
    poly: Sequence[Ring], axis: int, target: float, lo: float, hi: float
) -> float:
    """Find cut coordinate ``c`` in ``[lo, hi]`` with ``area_below(poly, axis, c) == target``.

    Uses active-slab edge pruning + bracketed secant/bisection on the monotone
    Green's-theorem integral, converging to 1e-12 relative accuracy in ~8-14
    evaluations instead of 64 full-polygon bisection passes.
    """
    span = abs(hi - lo)
    if span <= 0.0:
        return lo
    tol = max(1e-11, span * 1e-12)
    area_tol = max(1e-12, abs(target) * 1e-11)

    # Flatten edges once and split into:
    # - base_area: edges completely below lo (always included)
    # - active: edges intersecting [lo, hi]
    base_area = 0.0
    active: List[Tuple[float, float, float, float]] = []
    if axis == 0:
        for r in poly:
            if len(r) < 3:
                continue
            ax, ay = r[-1]
            for bx, by in r:
                if ax <= lo and bx <= lo:
                    base_area -= 0.5 * (ay + by) * (bx - ax)
                elif ax < hi or bx < hi:
                    active.append((ax, ay, bx, by))
                ax, ay = bx, by
    else:
        for r in poly:
            if len(r) < 3:
                continue
            ax, ay = r[-1]
            for bx, by in r:
                if ay <= lo and by <= lo:
                    base_area += 0.5 * (ax + bx) * (by - ay)
                elif ay < hi or by < hi:
                    active.append((ax, ay, bx, by))
                ax, ay = bx, by

    def eval_area(t: float, cur_base: float, cur_edges: List[Tuple[float, float, float, float]]) -> float:
        s = cur_base
        if axis == 0:
            for ax, ay, bx, by in cur_edges:
                ea = ax < t
                eb = bx < t
                if ea:
                    if eb:
                        s -= 0.5 * (ay + by) * (bx - ax)
                    else:
                        my = ay + (t - ax) * (by - ay) / (bx - ax)
                        s -= 0.5 * (ay + my) * (t - ax)
                elif eb:
                    my = ay + (t - ax) * (by - ay) / (bx - ax)
                    s -= 0.5 * (my + by) * (bx - t)
        else:
            for ax, ay, bx, by in cur_edges:
                ea = ay < t
                eb = by < t
                if ea:
                    if eb:
                        s += 0.5 * (ax + bx) * (by - ay)
                    else:
                        mx = ax + (t - ay) * (bx - ax) / (by - ay)
                        s += 0.5 * (ax + mx) * (t - ay)
                elif eb:
                    mx = ax + (t - ay) * (bx - ax) / (by - ay)
                    s += 0.5 * (mx + bx) * (by - t)
        return s

    f_lo = eval_area(lo, base_area, active) - target
    if f_lo >= 0.0:
        return lo
    f_hi = eval_area(hi, base_area, active) - target
    if f_hi <= 0.0:
        return hi

    for it in range(56):
        width = hi - lo
        if width <= tol:
            break
        # Safeguarded secant every 2 of 3 steps; pure bisection every 3rd step
        if it % 3 != 2 and f_hi > f_lo:
            s_t = lo + width * (-f_lo) / (f_hi - f_lo)
            margin = 0.05 * width
            if lo + margin < s_t < hi - margin:
                mid = s_t
            else:
                mid = 0.5 * (lo + hi)
        else:
            mid = 0.5 * (lo + hi)

        f_mid = eval_area(mid, base_area, active) - target
        if abs(f_mid) <= area_tol:
            return mid
        if f_mid < 0.0:
            lo = mid
            f_lo = f_mid
        else:
            hi = mid
            f_hi = f_mid

        # Periodically prune active edges once bracket shrinks
        if it in (4, 10, 18) and len(active) > 16:
            nxt_active: List[Tuple[float, float, float, float]] = []
            if axis == 0:
                for ax, ay, bx, by in active:
                    if ax <= lo and bx <= lo:
                        base_area -= 0.5 * (ay + by) * (bx - ax)
                    elif ax < hi or bx < hi:
                        nxt_active.append((ax, ay, bx, by))
            else:
                for ax, ay, bx, by in active:
                    if ay <= lo and by <= lo:
                        base_area += 0.5 * (ax + bx) * (by - ay)
                    elif ay < hi or by < hi:
                        nxt_active.append((ax, ay, bx, by))
            active = nxt_active

    return 0.5 * (lo + hi)


def nudge(poly: Sequence[Ring], axis: int, c: float) -> float:
    """Perturb cut coordinate off any exact polygon vertex by a scale-aware epsilon."""
    span = poly_span(poly)
    eps = max(1e-9, span * 1e-10)
    step = 2.5 * eps
    for _ in range(24):
        hit = False
        for r in poly:
            for p in r:
                if abs(p[axis] - c) < eps:
                    hit = True
                    break
            if hit:
                break
        if not hit:
            return c
        c += step
    return c


def assemble(outers: List[Ring], holes: List[Ring]) -> List[Polygon]:
    """Attach each CW hole ring to its containing CCW outer ring."""
    polys: List[Polygon] = [[r] for r in outers]
    if not holes or not polys:
        return polys
    if len(polys) == 1:
        polys[0].extend(holes)
        return polys
    for h in holes:
        pt = interior_ring_point(h)
        owner = None
        for p in polys:
            if in_ring(pt, p[0]):
                owner = p
                break
        if owner is None:
            for p in polys:
                if in_ring(h[0], p[0]):
                    owner = p
                    break
        if owner is not None:
            owner.append(h)
    return polys


def split_axis(poly: Sequence[Ring], axis: int, c: float) -> Dict[str, object]:
    """Split a polygon (arbitrary holes & concavities) by ``coord[axis] = c``.

    Returns ``{"lo": List[Polygon], "hi": List[Polygon], "c": float}``.
    Vertices created on the cut line receive exact float ``c`` so neighbouring
    pieces share cut edges bit-for-bit.
    """
    c = nudge(poly, axis, c)
    other = 1 - axis
    whole: List[List[Tuple[Ring, bool]]] = [[], []]
    chains: List[List[Dict[str, object]]] = [[], []]

    for ri, r in enumerate(poly):
        n = len(r)
        if n < 3:
            continue
        side = [1 if p[axis] > c else 0 for p in r]
        n_hi = sum(side)
        if n_hi == 0:
            whole[0].append((r, ri > 0))
            continue
        if n_hi == n:
            whole[1].append((r, ri > 0))
            continue

        crossings: List[Optional[Point]] = [None] * n
        for i in range(n):
            j = (i + 1) % n
            if side[i] != side[j]:
                a = r[i]
                b = r[j]
                t = (c - a[axis]) / (b[axis] - a[axis])
                val_o = a[other] + t * (b[other] - a[other])
                crossings[i] = (c, val_o) if axis == 0 else (val_o, c)

        s_idx = 0
        while side[s_idx] == side[(s_idx + 1) % n]:
            s_idx += 1

        x_start = crossings[s_idx]
        cur_pts: Ring = [x_start]  # type: ignore[list-item]
        cur_s = x_start
        cur_side = side[(s_idx + 1) % n]

        for k in range(1, n + 1):
            i = (s_idx + k) % n
            cur_pts.append(r[i])
            xi = crossings[i]
            if xi is not None:
                cur_pts.append(xi)
                chains[cur_side].append({"pts": cur_pts, "s": cur_s, "e": xi})
                if k < n:
                    cur_pts = [xi]
                    cur_s = xi
                    cur_side = side[(i + 1) % n]

    area_eps = max(1e-12, poly_span(poly) ** 2 * 1e-14)
    out_sides: List[List[Polygon]] = []
    for sd in (0, 1):
        direction = (1 if sd == 0 else -1) if axis == 0 else (-1 if sd == 0 else 1)
        ch = chains[sd]
        outers: List[Ring] = []
        holes: List[Ring] = []
        for ring_w, is_hole in whole[sd]:
            if is_hole:
                holes.append(ring_w)
            else:
                outers.append(ring_w)

        if ch:
            events: List[Tuple[float, int, int]] = []
            for k_idx, q in enumerate(ch):
                qe: Point = q["e"]  # type: ignore[assignment]
                qs: Point = q["s"]  # type: ignore[assignment]
                # 0 = end, 1 = start (end sorts before start on ties)
                events.append((direction * qe[other], 0, k_idx))
                events.append((direction * qs[other], 1, k_idx))
            events.sort()

            nxt = [-1] * len(ch)
            ok = True
            for i in range(0, len(events), 2):
                if events[i][1] != 0 or events[i + 1][1] != 1:
                    ok = False
                    break
                nxt[events[i][2]] = events[i + 1][2]

            if not ok:
                nxt = [-1] * len(ch)
                starts = [ev for ev in events if ev[1] == 1]
                ends = [ev for ev in events if ev[1] == 0]
                used_starts = set()
                for ev in ends:
                    best_st = None
                    for st in starts:
                        if st[2] not in used_starts and st[0] >= ev[0]:
                            if best_st is None or st[0] < best_st[0]:
                                best_st = st
                    if best_st is None:
                        for st in starts:
                            if st[2] not in used_starts:
                                if best_st is None or st[0] < best_st[0]:
                                    best_st = st
                    if best_st is not None:
                        used_starts.add(best_st[2])
                        nxt[ev[2]] = best_st[2]

            seen = [False] * len(ch)
            for k0 in range(len(ch)):
                if seen[k0]:
                    continue
                ring: Ring = []
                k_cur = k0
                guard = 0
                while k_cur >= 0 and not seen[k_cur] and guard <= len(ch):
                    seen[k_cur] = True
                    guard += 1
                    pts_seg: Ring = ch[k_cur]["pts"]  # type: ignore[assignment]
                    ring.extend(pts_seg)
                    k_cur = nxt[k_cur]
                rr = clean_ring(ring, 0.0)
                if len(rr) >= 3:
                    a = ring_area(rr)
                    if a > area_eps:
                        outers.append(rr)
                    elif a < -area_eps:
                        holes.append(rr)

        out_sides.append(assemble(outers, holes))

    return {"lo": out_sides[0], "hi": out_sides[1], "c": c}


# ---------------------------------------------------------------------------
# Exact interval-cancellation dissolve & rectangular clipping
# ---------------------------------------------------------------------------


def simplify_ring(ring: Sequence[Point]) -> Ring:
    """Drop collinear vertices on straight axis runs and numerical spikes."""
    pts = clean_ring(ring, 0.0)
    changed = True
    while changed and len(pts) > 3:
        changed = False
        out: Ring = []
        n = len(pts)
        for i in range(n):
            a = pts[(i - 1) % n]
            b = pts[i]
            c = pts[(i + 1) % n]
            axis_run = (a[0] == b[0] == c[0]) or (a[1] == b[1] == c[1])
            dx1, dy1 = b[0] - a[0], b[1] - a[1]
            dx2, dy2 = c[0] - b[0], c[1] - b[1]
            cr = dx1 * dy2 - dy1 * dx2
            length = math.hypot(c[0] - a[0], c[1] - a[1])
            dot = dx1 * dx2 + dy1 * dy2
            spike = abs(cr) < 1e-9 * max(1.0, length) and dot < 0.0
            if axis_run or spike or abs(cr) < 1e-12 * max(1.0, length * length):
                changed = True
                continue
            out.append(b)
        pts = out
    return pts


def chain_edges(edges: List[Tuple[Point, Point]]) -> List[Polygon]:
    """Chain directed boundary edges into outer and hole rings."""
    out_map: Dict[Point, List[int]] = {}
    for idx, (a, _) in enumerate(edges):
        out_map.setdefault(a, []).append(idx)

    used = [False] * len(edges)
    rings: List[Ring] = []

    for i0 in range(len(edges)):
        if used[i0]:
            continue
        start_pt = edges[i0][0]
        ring: Ring = [start_pt]
        cur = i0
        used[cur] = True
        for _ in range(len(edges) + 1):
            p = edges[cur][1]
            if p == start_pt:
                break
            ring.append(p)
            cands = [j for j in out_map.get(p, ()) if not used[j]]
            if not cands:
                break
            nx = cands[0]
            if len(cands) > 1:
                a = edges[cur][0]
                dx, dy = p[0] - a[0], p[1] - a[1]
                best_turn = -math.inf
                for j in cands:
                    q = edges[j][1]
                    ex, ey = q[0] - p[0], q[1] - p[1]
                    turn = math.atan2(dx * ey - dy * ex, dx * ex + dy * ey)
                    if turn > best_turn:
                        best_turn = turn
                        nx = j
            cur = nx
            used[cur] = True
        r = simplify_ring(ring)
        if len(r) >= 3:
            rings.append(r)

    outers: List[Ring] = []
    holes: List[Ring] = []
    for r in rings:
        a = ring_area(r)
        if a > 1e-9:
            outers.append(r)
        elif a < -1e-9:
            holes.append(r)
    return assemble(outers, holes)


def dissolve(polys: Sequence[Polygon]) -> List[Polygon]:
    """Merge pieces created by exact axis-aligned cuts via interval cancellation."""
    horiz: Dict[float, List[Tuple[float, float]]] = {}
    vert: Dict[float, List[Tuple[float, float]]] = {}
    edges: List[Tuple[Point, Point]] = []

    for poly in polys:
        for r in poly:
            n = len(r)
            for i in range(n):
                a = r[i]
                b = r[(i + 1) % n]
                if a[1] == b[1]:
                    horiz.setdefault(a[1], []).append((a[0], b[0]))
                elif a[0] == b[0]:
                    vert.setdefault(a[0], []).append((a[1], b[1]))
                else:
                    edges.append((a, b))

    for c, segs in horiz.items():
        if len(segs) == 1:
            edges.append(((segs[0][0], c), (segs[0][1], c)))
            continue
        ts = sorted({t for s, e in segs for t in (s, e)})
        for k in range(len(ts) - 1):
            t0, t1 = ts[k], ts[k + 1]
            net = 0
            for s, e in segs:
                if s < e:
                    if s <= t0 and e >= t1:
                        net += 1
                else:
                    if e <= t0 and s >= t1:
                        net -= 1
            if net > 0:
                edges.append(((t0, c), (t1, c)))
            elif net < 0:
                edges.append(((t1, c), (t0, c)))

    for c, segs in vert.items():
        if len(segs) == 1:
            edges.append(((c, segs[0][0]), (c, segs[0][1])))
            continue
        ts = sorted({t for s, e in segs for t in (s, e)})
        for k in range(len(ts) - 1):
            t0, t1 = ts[k], ts[k + 1]
            net = 0
            for s, e in segs:
                if s < e:
                    if s <= t0 and e >= t1:
                        net += 1
                else:
                    if e <= t0 and s >= t1:
                        net -= 1
            if net > 0:
                edges.append(((c, t0), (c, t1)))
            elif net < 0:
                edges.append(((c, t1), (c, t0)))

    return chain_edges(edges)


def merge_intervals(intervals: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """Merge overlapping 1D intervals ``(a, b)``."""
    if not intervals:
        return []
    iv = sorted(intervals, key=lambda x: x[0])
    out: List[Tuple[float, float]] = [iv[0]]
    for a, b in iv[1:]:
        la, lb = out[-1]
        if a <= lb:
            out[-1] = (la, max(lb, b))
        else:
            out.append((a, b))
    return out


def clip_to_rects(
    poly: Polygon, rects: Sequence[Tuple[float, float, float, float]]
) -> List[Polygon]:
    """Clip poly to union of axis-aligned rects ``(u0, u1, v0, v1)`` in poly's frame."""
    vs = sorted({v for r in rects for v in (r[2], r[3])})
    b = bbox(poly)
    rest: List[Polygon] = [poly]
    pieces: List[Polygon] = []

    for i, v in enumerate(vs):
        if v <= b[1]:
            continue
        lo_list: List[Polygon] = []
        hi_list: List[Polygon] = []
        for q in rest:
            if bbox(q)[3] <= v:
                lo_list.append(q)
                continue
            sp = split_axis(q, 1, v)
            lo_list.extend(sp["lo"])  # type: ignore[arg-type]
            hi_list.extend(sp["hi"])  # type: ignore[arg-type]
        rest = hi_list
        if i > 0:
            va, vb = vs[i - 1], v
            iv = merge_intervals(
                [(r[0], r[1]) for r in rects if r[2] <= va and r[3] >= vb]
            )
            for q in lo_list:
                qb = bbox(q)
                for ua, ub in iv:
                    parts: List[Polygon] = [q]
                    if ua > qb[0]:
                        parts = [
                            x for p in parts for x in split_axis(p, 0, ua)["hi"]  # type: ignore[index]
                        ]
                    if ub < qb[2]:
                        parts = [
                            x for p in parts for x in split_axis(p, 0, ub)["lo"]  # type: ignore[index]
                        ]
                    pieces.extend(parts)
        if not rest:
            break
    return dissolve(pieces) if pieces else []


def translate_poly(poly: Sequence[Ring], dx: float, dy: float) -> Polygon:
    """Translate every vertex of poly by (dx, dy)."""
    return [[(x + dx, y + dy) for x, y in r] for r in poly]


def snap_vertices(
    polys: Sequence[Sequence[Ring]],
    ref_points: Sequence[Point],
    tol: float,
) -> List[Polygon]:
    """Snap near-coincident vertices to one shared, bit-identical coordinate.

    Reference points (e.g. the original input vertices) always win, so output
    pieces reproduce the source boundary exactly. Remaining vertices that lie
    within ``tol`` of each other (e.g. a bend-chord endpoint computed in two
    differently rotated zones) are merged onto the first one seen. Rings are
    cleaned afterwards and degenerate rings are dropped.
    """
    if tol <= 0.0:
        return [list(map(list, p)) for p in polys]  # type: ignore[arg-type]
    cell = tol * 4.0
    grid: Dict[Tuple[int, int], List[Point]] = {}

    def key(p: Point) -> Tuple[int, int]:
        return (int(math.floor(p[0] / cell)), int(math.floor(p[1] / cell)))

    def find(p: Point) -> Optional[Point]:
        kx, ky = key(p)
        best = None
        best_d = tol * tol
        for ix in (kx - 1, kx, kx + 1):
            for iy in (ky - 1, ky, ky + 1):
                for q in grid.get((ix, iy), ()):
                    d = (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2
                    if d <= best_d:
                        best_d = d
                        best = q
        return best

    def register(p: Point) -> Point:
        q = find(p)
        if q is not None:
            return q
        grid.setdefault(key(p), []).append(p)
        return p

    for p in ref_points:
        register((float(p[0]), float(p[1])))

    out: List[Polygon] = []
    for poly in polys:
        new_poly: Polygon = []
        for ri, r in enumerate(poly):
            nr = clean_ring([register(p) for p in r], 0.0)
            if len(nr) < 3 or ring_area(nr) == 0.0:
                if ri == 0:
                    new_poly = []
                    break
                continue
            new_poly.append(nr)
        if new_poly:
            out.append(new_poly)
    return out


def shared_length(poly_a: Polygon, poly_b: Polygon) -> float:
    """Total boundary length shared along opposite axis-aligned cut lines."""

    def extract_lines(p: Polygon) -> Dict[Tuple[str, float], List[Tuple[float, float]]]:
        m: Dict[Tuple[str, float], List[Tuple[float, float]]] = {}
        for r in p:
            n = len(r)
            for i in range(n):
                a = r[i]
                b = r[(i + 1) % n]
                if a[1] == b[1]:
                    m.setdefault(("h", a[1]), []).append((a[0], b[0]))
                elif a[0] == b[0]:
                    m.setdefault(("v", a[0]), []).append((a[1], b[1]))
        return m

    la = extract_lines(poly_a)
    lb = extract_lines(poly_b)
    tot = 0.0
    for k, segs_a in la.items():
        segs_b = lb.get(k)
        if not segs_b:
            continue
        for s1, e1 in segs_a:
            for s2, e2 in segs_b:
                if (s1 < e1) == (s2 < e2):
                    continue
                ov = min(max(s1, e1), max(s2, e2)) - max(min(s1, e1), min(s2, e2))
                if ov > 0.0:
                    tot += ov
    return tot
