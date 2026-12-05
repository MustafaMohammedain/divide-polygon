# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""Analytical equal-area polygon partitioning engine (pure Python, zero dependencies).

Ported from the author's own GeoTools Flight Planner engine and enhanced for general QGIS workflows:
- Analytical O(V) Green's-theorem ``area_below`` + exact ``split_axis`` +
  interval-cancellation ``dissolve``.
- Two layout modes:
  * ``grid`` (default): 2D compact square-ish equal-area blocks.
  * ``strips``: 1D parallel equal-area strips (with auto-angle search for
    maximum compactness and singlepart connectivity).
- Two sizing modes:
  * ``count``: divide each polygon into exactly ``N`` equal-area parts.
  * ``area``: divide by target area under ``target`` / ``max`` / ``min`` rules.
- Automatic optimal angle search (rotating calipers + 6 deg / 1 deg refinement)
  or explicit user angle.
- Reflex-corner concave bend decomposition (L/U/dog-leg corridors) with
  optional exact-area parallel chord shifting so every zone holds an exact
  integer multiple of the ideal piece area (0.00% cross-zone area error).
- Exact strip balancing: when a strip breaks into several disconnected
  components, each component keeps an integer number of whole cells and its
  surplus slab is handed to the adjacent component of the next strip, so
  concave shapes still produce exactly ``N`` equal-area parts.
- Optional 4-way grid junction alignment (``align_cuts``) and optional block
  overlap (``overlap``).
"""

from dataclasses import dataclass, field
import math
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .geometry import (
    BBox,
    Point,
    Polygon,
    area_below,
    bbox,
    boundary_dist,
    centroid,
    clean_ring,
    clip_to_rects,
    cut_at_area,
    dissolve,
    extent_at,
    in_poly,
    interior_point,
    min_rect,
    normalize,
    obb_fill,
    polsby_popper,
    poly_area,
    poly_span,
    rotate_poly,
    shared_length,
    snap_vertices,
    split_axis,
    translate_poly,
    unrotate_poly,
    unrotate_pt,
)

D2R = math.pi / 180.0
R2D = 180.0 / math.pi
ALIGN_FRACTION = 0.30
AREA_WARN_PCT = 0.1  # warn when any part deviates more than this from the ideal area


class CancelledError(Exception):
    """Raised when a caller-supplied cancellation callback returns True."""


@dataclass
class DivideOptions:
    """Configuration for partitioning a single planar polygon."""

    mode: str = "count"              # "count" | "area"
    parts: int = 4                   # used when mode == "count"
    target_area: float = 10_000.0    # used when mode == "area" (working units^2)
    size_rule: str = "target"        # "target" | "max" | "min" (used when mode == "area")
    layout: str = "grid"             # "grid" (2D compact blocks) | "strips" (1D parallel)
    angle_deg: Optional[float] = None  # None = Auto-Optimal, else fixed degrees [0, 180)
    zones: bool = True               # concave bend decomposition (grid + auto-angle)
    exact_zones: bool = True         # shift bend chords so zones have exact integer shares
    align_cuts: bool = False         # snap staggered T-junctions into 4-way crossings
    overlap: float = 0.0             # optional overlap width (working length units)
    max_length: Optional[float] = None  # optional max block length (None = unlimited)
    offcut_ratio: float = 0.55       # offcut absorb threshold relative to piece area


@dataclass
class PieceResult:
    """One output piece produced from partitioning a polygon."""

    polys: List[Polygon]             # 1 Polygon (singlepart) or >1 (multipart strip only)
    area: float                      # planar area in working units^2
    target_area: float               # ideal target area per piece
    angle_deg: float                 # cut orientation used for this piece's zone
    zone_index: int                  # orientation zone index (0-based)
    strip_index: int                 # strip row index within zone
    compactness_pp: float            # Polsby-Popper compactness in [0, 1]
    obb_fill_ratio: float            # area / oriented minimum bounding box area
    core_area: Optional[float] = None  # exact partition share (differs from area only with overlap)

    @property
    def is_multipart(self) -> bool:
        return len(self.polys) > 1

    @property
    def area_error_pct(self) -> float:
        if self.target_area <= 0.0:
            return 0.0
        a = self.core_area if self.core_area is not None else self.area
        return abs(a - self.target_area) / self.target_area * 100.0


@dataclass
class PartitionResult:
    """Full result of partitioning one input polygon."""

    pieces: List[PieceResult] = field(default_factory=list)
    input_area: float = 0.0
    ideal_count: int = 1
    ideal_piece_area: float = 0.0
    zones_count: int = 1
    primary_angle_deg: float = 0.0
    aligned_junctions: int = 0
    warnings: List[str] = field(default_factory=list)

    @property
    def max_area_error_pct(self) -> float:
        return max((p.area_error_pct for p in self.pieces), default=0.0)

    @property
    def mean_area_error_pct(self) -> float:
        if not self.pieces:
            return 0.0
        return sum(p.area_error_pct for p in self.pieces) / len(self.pieces)

    @property
    def mean_compactness_pp(self) -> float:
        if not self.pieces:
            return 0.0
        return sum(p.compactness_pp for p in self.pieces) / len(self.pieces)

    @property
    def slivers(self) -> int:
        if self.ideal_piece_area <= 0.0:
            return 0
        return sum(
            1
            for p in self.pieces
            if (p.core_area if p.core_area is not None else p.area) < 0.5 * self.ideal_piece_area
        )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


@dataclass
class _ZoneOpt:
    """Internal numeric options for one zone."""

    T: float
    mode: str          # "target" | "max" | "min"
    max_len: float
    offcut: float
    angle: Optional[float]
    zones: bool
    exact_zones: bool
    align: bool
    overlap: float
    coarse: bool = False
    forced_n: Optional[int] = None


@dataclass
class _Piece:
    poly: Polygon
    area: float
    bb: BBox
    rects: List[Tuple[float, float, float, float]]
    strip: int
    length_cache: Optional[float] = None


def _count_for(rule: str, ratio: float) -> int:
    if rule == "min":
        return max(1, math.floor(ratio + 1e-9))
    if rule == "max":
        return max(1, math.ceil(ratio - 1e-9))
    return max(1, round(ratio))


def _small_limit(o: _ZoneOpt) -> float:
    return o.T * 0.999 if o.mode == "min" else o.offcut * o.T


def _big_limit(o: _ZoneOpt) -> float:
    if o.mode == "max":
        return o.T * 1.0005
    if o.mode == "target":
        return o.T * 1.5
    return math.inf


def _mk_piece(
    poly: Polygon,
    strip: int,
    rects: Optional[List[Tuple[float, float, float, float]]] = None,
) -> _Piece:
    bb = bbox(poly)
    r = rects if rects is not None else [(bb[0], bb[2], bb[1], bb[3])]
    return _Piece(poly=poly, area=poly_area(poly), bb=bb, rects=r, strip=strip)


def _bb_union(a: BBox, b: BBox) -> BBox:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _bb_touch(a: BBox, b: BBox, eps: float = 1e-6) -> bool:
    return (
        a[0] <= b[2] + eps
        and b[0] <= a[2] + eps
        and a[1] <= b[3] + eps
        and b[1] <= a[3] + eps
    )


def _bb_area(b: BBox) -> float:
    return (b[2] - b[0]) * (b[3] - b[1])


def _max_dim(b: BBox) -> float:
    return max(b[2] - b[0], b[3] - b[1])


def _piece_len(p: _Piece) -> float:
    if p.length_cache is None:
        mr = min_rect(p.poly)
        p.length_cache = max(mr["w"], mr["h"])
    return p.length_cache


def _share_out(weights: Sequence[float], total_n: int, floor_n: int) -> List[int]:
    """Allocate integer counts summing to total_n (each >= floor_n) by largest remainder."""
    if not weights:
        return []
    total_w = sum(weights) or 1.0
    exact = [w * total_n / total_w for w in weights]
    counts = [max(floor_n, math.floor(v)) for v in exact]
    cur = sum(counts)
    while cur > total_n:
        best_i = -1
        for j, v in enumerate(counts):
            if v > floor_n and (best_i < 0 or (exact[j] - v) < (exact[best_i] - counts[best_i])):
                best_i = j
        if best_i < 0:
            break
        counts[best_i] -= 1
        cur -= 1
    while cur < total_n:
        best_i = 0
        for j, v in enumerate(counts):
            if (exact[j] - v) > (exact[best_i] - counts[best_i]):
                best_i = j
        counts[best_i] += 1
        cur += 1
    return counts


# ---------------------------------------------------------------------------
# 2D Compact Grid segmentation for one zone at one angle
# ---------------------------------------------------------------------------


def _cell_plan(comp: Polygon, o: _ZoneOpt, n_cells: Optional[int]) -> Dict[str, object]:
    a = poly_area(comp)
    cb = bbox(comp)
    u_span = cb[2] - cb[0]
    if n_cells == 0 and u_span <= o.max_len * 1.0001:
        return {"C": comp, "a": a, "cb": cb, "cuts": [], "offcut": True}

    need_len = math.ceil(u_span / o.max_len - 1e-9) if math.isfinite(o.max_len) else 1
    if n_cells is not None:
        n = max(1, n_cells, need_len)
    else:
        n = max(_count_for(o.mode, a / o.T), need_len)

    cuts: List[float] = []
    for _ in range(8):
        cuts = []
        lo_u = cb[0]
        for j in range(1, n):
            lo_u = cut_at_area(comp, 0, a * j / n, lo_u, cb[2])
            cuts.append(lo_u)
        if not math.isfinite(o.max_len):
            break
        bd = [cb[0], *cuts, cb[2]]
        if all(bd[j + 1] - bd[j] <= o.max_len * 1.0001 for j in range(n)):
            break
        n += 1
    return {"C": comp, "a": a, "cb": cb, "cuts": cuts}


def _cut_cells(cp: Dict[str, object], si: int, out: List[_Piece]) -> None:
    rem: List[Polygon] = [cp["C"]]  # type: ignore[list-item]
    for t in cp["cuts"]:  # type: ignore[attr-defined]
        hi_next: List[Polygon] = []
        for q in rem:
            sp = split_axis(q, 0, t)
            for lp in sp["lo"]:  # type: ignore[attr-defined]
                out.append(_mk_piece(lp, si))
            hi_next.extend(sp["hi"])  # type: ignore[arg-type]
        rem = hi_next
    for q in rem:
        out.append(_mk_piece(q, si))


def _align_cuts(
    strips: List[List[Dict[str, object]]],
    bounds: List[float],
    o: _ZoneOpt,
    dist_thresh: float,
) -> int:
    """Line up close staggered T-junctions across neighbouring strips into 4-way crossings."""
    tol = 0.25
    cps: List[Dict[str, object]] = []
    for si, row in enumerate(strips):
        for cp in row:
            cuts_list: List[float] = cp["cuts"]  # type: ignore[assignment]
            if not cuts_list:
                continue
            area_c: float = cp["a"]  # type: ignore[assignment]
            ideal = area_c / (len(cuts_list) + 1)
            lo = ideal * (1.0 - tol)
            hi = ideal * (1.0 + tol)
            if o.mode == "min":
                lo = max(lo, min(o.T * 0.999, ideal * 0.999))
            if o.mode == "max":
                hi = min(hi, max(o.T * 1.0005, ideal * 1.001))
            cp["si"] = si
            cp["lim"] = (lo, hi)
            cp["ideal"] = ideal
            cp["pin"] = [None] * len(cuts_list)
            cps.append(cp)

    if not cps:
        return 0

    span_ref = max(1e-6, bounds[-1] - bounds[0])
    min_cell_w = max(1e-6, span_ref * 1e-4)
    eps_in = max(1e-6, span_ref * 1e-4)

    all_cuts: List[Dict[str, object]] = []
    for cp in cps:
        for k in range(len(cp["cuts"])):  # type: ignore[arg-type]
            all_cuts.append({"cp": cp, "k": k, "id": len(all_cuts)})

    clusters: List[List[int]] = [[i] for i in range(len(all_cuts))]
    cluster_of = list(range(len(all_cuts)))

    def cut_u(item: Dict[str, object]) -> float:
        return item["cp"]["cuts"][item["k"]]  # type: ignore[index]

    def layout_of(cp: Dict[str, object], pin: List[Optional[float]]) -> Optional[List[float]]:
        cuts_c: List[float] = cp["cuts"]  # type: ignore[assignment]
        cb: BBox = cp["cb"]  # type: ignore[assignment]
        comp: Polygon = cp["C"]  # type: ignore[assignment]
        area_c: float = cp["a"]  # type: ignore[assignment]
        n = len(cuts_c)
        out = list(cuts_c)
        k0 = -1
        u_l = cb[0]
        a_l = 0.0
        for k in range(n + 1):
            if k < n and pin[k] is None:
                continue
            u_r = pin[k] if k < n else cb[2]
            a_r = area_below(comp, 0, u_r) if k < n else area_c  # type: ignore[arg-type]
            if u_r <= u_l + min_cell_w:  # type: ignore[operator]
                return None
            for j in range(k0 + 1, k):
                target_a = a_l + (a_r - a_l) * (j - k0) / (k - k0)
                out[j] = cut_at_area(comp, 0, target_a, u_l, u_r)  # type: ignore[arg-type]
            if k < n:
                out[k] = u_r  # type: ignore[assignment]
            k0 = k
            u_l = u_r  # type: ignore[assignment]
            a_l = a_r
        return out

    def badness(cp: Dict[str, object], cs: List[float]) -> float:
        cb: BBox = cp["cb"]  # type: ignore[assignment]
        comp: Polygon = cp["C"]  # type: ignore[assignment]
        area_c: float = cp["a"]  # type: ignore[assignment]
        lim_lo, lim_hi = cp["lim"]  # type: ignore[misc]
        ideal: float = cp["ideal"]  # type: ignore[assignment]
        bd = [cb[0], *cs, cb[2]]
        prev = 0.0
        worst = 0.0
        for j in range(len(bd) - 1):
            w = bd[j + 1] - bd[j]
            if w <= min_cell_w or (math.isfinite(o.max_len) and w > o.max_len * 1.0001):
                return math.inf
            cum = area_below(comp, 0, bd[j + 1]) if j + 1 < len(bd) - 1 else area_c
            x = cum - prev
            prev = cum
            if x < lim_lo or x > lim_hi:
                return math.inf
            worst = max(worst, abs(x - ideal) / ideal)
        return worst

    def ends_adjacent(a: Dict[str, object], b: Dict[str, object], v_b: float) -> bool:
        ua, ub = cut_u(a), cut_u(b)
        if abs(ua - ub) >= dist_thresh:
            return False
        lo_p: Polygon = a["cp"]["C"]  # type: ignore[index]
        hi_p: Polygon = b["cp"]["C"]  # type: ignore[index]
        for x in (ua, ub, 0.5 * (ua + ub)):
            if not in_poly((x, v_b - eps_in), lo_p) or not in_poly((x, v_b + eps_in), hi_p):
                return False
        return True

    blocked = set()
    joined = 0
    by_strip: Dict[int, List[Dict[str, object]]] = {}
    for item in all_cuts:
        by_strip.setdefault(item["cp"]["si"], []).append(item)  # type: ignore[index]
    for _ in range(400):
        best_pair = None
        for a in all_cuts:
            a_si: int = a["cp"]["si"]  # type: ignore[index]
            a_id: int = a["id"]  # type: ignore[assignment]
            ua_cur = cut_u(a)
            for b in by_strip.get(a_si + 1, ()):
                b_id: int = b["id"]  # type: ignore[assignment]
                if cluster_of[a_id] == cluster_of[b_id] or (a_id, b_id) in blocked:
                    continue
                d = abs(ua_cur - cut_u(b))
                if d >= dist_thresh or (best_pair is not None and d >= best_pair[2]):
                    continue
                if ends_adjacent(a, b, bounds[a_si + 1]):
                    best_pair = (a, b, d)
        if best_pair is None:
            break
        a, b, _ = best_pair
        a_id = a["id"]  # type: ignore[assignment]
        b_id = b["id"]  # type: ignore[assignment]
        x_cl = clusters[cluster_of[a_id]]
        y_cl = clusters[cluster_of[b_id]]
        x_strips = {all_cuts[i]["cp"]["si"] for i in x_cl}  # type: ignore[index]
        if any(all_cuts[i]["cp"]["si"] in x_strips for i in y_cl):  # type: ignore[index]
            blocked.add((a_id, b_id))
            continue

        merged_ids = x_cl + y_cl
        touched_cps: List[Dict[str, object]] = []
        seen_cp_ids = set()
        for i in merged_ids:
            cp_i = all_cuts[i]["cp"]
            if id(cp_i) not in seen_cp_ids:
                seen_cp_ids.add(id(cp_i))
                touched_cps.append(cp_i)  # type: ignore[arg-type]

        pick = None
        ua, ub = cut_u(a), cut_u(b)
        for at in (0.5 * (ua + ub), ua, ub):
            res = []
            worst = 0.0
            for cp in touched_cps:
                pin = list(cp["pin"])  # type: ignore[arg-type]
                for i in merged_ids:
                    if all_cuts[i]["cp"] is cp:
                        pin[all_cuts[i]["k"]] = at  # type: ignore[index]
                cs = layout_of(cp, pin)
                w = badness(cp, cs) if cs is not None else math.inf
                if not math.isfinite(w):
                    worst = math.inf
                    break
                worst = max(worst, w)
                res.append((cp, pin, cs))
            if math.isfinite(worst) and (pick is None or worst < pick[0] - 1e-9):
                pick = (worst, res)

        if pick is None:
            blocked.add((a_id, b_id))
            continue

        for cp, pin, cs in pick[1]:
            cp["pin"] = pin
            cp["cuts"] = cs
        keep = cluster_of[a_id]
        drop = cluster_of[b_id]
        for i in clusters[drop]:
            cluster_of[i] = keep
        clusters[keep] = merged_ids
        clusters[drop] = []
        joined += 1
    return joined


def _halve(p: _Piece, o: _ZoneOpt) -> Optional[Tuple[_Piece, _Piece]]:
    """Split a piece in two equal-area halves along whichever axis wastes less bbox area."""
    best = None
    for axis in (0, 1):
        t = cut_at_area(p.poly, axis, 0.5 * p.area, p.bb[axis], p.bb[axis + 2])
        sp = split_axis(p.poly, axis, t)
        lo_list: List[Polygon] = sp["lo"]  # type: ignore[assignment]
        hi_list: List[Polygon] = sp["hi"]  # type: ignore[assignment]
        if len(lo_list) != 1 or len(hi_list) != 1:
            continue
        c_val: float = sp["c"]  # type: ignore[assignment]
        if axis == 0:
            r_lo = [(r[0], min(r[1], c_val), r[2], r[3]) for r in p.rects]
            r_hi = [(max(r[0], c_val), r[1], r[2], r[3]) for r in p.rects]
        else:
            r_lo = [(r[0], r[1], r[2], min(r[3], c_val)) for r in p.rects]
            r_hi = [(r[0], r[1], max(r[2], c_val), r[3]) for r in p.rects]
        r_lo = [r for r in r_lo if r[0] < r[1] and r[2] < r[3]]
        r_hi = [r for r in r_hi if r[0] < r[1] and r[2] < r[3]]

        pa = _mk_piece(lo_list[0], p.strip, r_lo)
        pb = _mk_piece(hi_list[0], p.strip, r_hi)
        if math.isfinite(o.max_len) and (
            _max_dim(pa.bb) > o.max_len * 1.0001 or _max_dim(pb.bb) > o.max_len * 1.0001
        ):
            continue
        waste = (_bb_area(pa.bb) - pa.area) + (_bb_area(pb.bb) - pb.area)
        if best is None or waste < best[0]:
            best = (waste, (pa, pb))
    return best[1] if best is not None else None


def _absorb(pieces: List[_Piece], o: _ZoneOpt) -> List[_Piece]:
    """Absorb tiny offcut pieces into the neighbour sharing the most cut boundary."""
    lim = _small_limit(o)
    big = _big_limit(o)
    skip = set()
    for _ in range(400):
        target = -1
        for i, p in enumerate(pieces):
            if p.area < lim and id(p) not in skip:
                if target < 0 or p.area < pieces[target].area:
                    target = i
        if target < 0:
            break
        p = pieces[target]
        best_j = -1
        best_score = -math.inf
        for j, q in enumerate(pieces):
            if j == target or not _bb_touch(p.bb, q.bb):
                continue
            sh = shared_length(p.poly, q.poly)
            if sh <= 1e-9:
                continue
            mb = _bb_union(p.bb, q.bb)
            ma = p.area + q.area
            if (
                math.isfinite(o.max_len)
                and _max_dim(mb) > o.max_len * 1.0001
                and not (o.mode != "min" and ma > big)
            ):
                continue
            sc = sh / math.sqrt(p.area + 1e-9) - (_bb_area(mb) - ma) / max(ma, 1e-12) - 0.4 * ma / o.T
            if o.mode == "max" and ma > big:
                sc -= 0.5
            if sc > best_score:
                best_score = sc
                best_j = j
        if best_j < 0:
            skip.add(id(p))
            continue
        q = pieces[best_j]
        merged = dissolve([p.poly, q.poly])
        if len(merged) != 1:
            skip.add(id(p))
            continue
        np_piece = _mk_piece(merged[0], q.strip, p.rects + q.rects)
        repl = [np_piece]
        too_big = (np_piece.area > big and o.mode != "min") or (
            o.mode == "min" and np_piece.area >= 2.0 * o.T
        )
        too_long = math.isfinite(o.max_len) and _max_dim(np_piece.bb) > o.max_len * 1.0001
        if too_big or too_long:
            halved = _halve(np_piece, o)
            if halved is not None and halved[0].area >= lim * 0.999 and halved[1].area >= lim * 0.999:
                repl = [halved[0], halved[1]]
            elif too_long:
                skip.add(id(p))
                continue
        pieces = [x for idx, x in enumerate(pieces) if idx not in (target, best_j)] + repl
    return pieces


def _split_long(pieces: List[_Piece], o: _ZoneOpt) -> List[_Piece]:
    """If max_len is finite, halve any pieces whose oriented length exceeds max_len."""
    if not math.isfinite(o.max_len):
        return pieces
    out: List[_Piece] = []
    queue = list(pieces)
    for _ in range(200):
        if not queue:
            break
        p = queue.pop(0)
        if _piece_len(p) <= o.max_len * 1.0005:
            out.append(p)
            continue
        best = None
        for axis in (0, 1):
            t = cut_at_area(p.poly, axis, 0.5 * p.area, p.bb[axis], p.bb[axis + 2])
            sp = split_axis(p.poly, axis, t)
            lo_list: List[Polygon] = sp["lo"]  # type: ignore[assignment]
            hi_list: List[Polygon] = sp["hi"]  # type: ignore[assignment]
            if len(lo_list) != 1 or len(hi_list) != 1:
                continue
            c_val: float = sp["c"]  # type: ignore[assignment]
            if axis == 0:
                r_lo = [(r[0], min(r[1], c_val), r[2], r[3]) for r in p.rects]
                r_hi = [(max(r[0], c_val), r[1], r[2], r[3]) for r in p.rects]
            else:
                r_lo = [(r[0], r[1], r[2], min(r[3], c_val)) for r in p.rects]
                r_hi = [(r[0], r[1], max(r[2], c_val), r[3]) for r in p.rects]
            r_lo = [r for r in r_lo if r[0] < r[1] and r[2] < r[3]]
            r_hi = [r for r in r_hi if r[0] < r[1] and r[2] < r[3]]
            pa = _mk_piece(lo_list[0], p.strip, r_lo)
            pb = _mk_piece(hi_list[0], p.strip, r_hi)
            longest = max(_piece_len(pa), _piece_len(pb))
            if best is None or longest < best[0]:
                best = (longest, (pa, pb))
        if best is None:
            out.append(p)
            continue
        queue.extend(best[1])
    return out + queue


def _cost_of(pieces: List[_Piece], o: _ZoneOpt) -> float:
    total_a = sum(p.area for p in pieces)
    n_want = o.forced_n if o.forced_n is not None else _count_for(o.mode, total_a / o.T)
    ideal = total_a / max(1, n_want)
    lim = _small_limit(o)
    big = _big_limit(o)
    c = 0.0
    area_w = 25.0 if o.exact_zones else 0.6
    for p in pieces:
        w = p.bb[2] - p.bb[0]
        h = p.bb[3] - p.bb[1]
        aspect = max(w, h) / max(1e-9, min(w, h))
        c += (
            1.0
            + 0.5 * (_bb_area(p.bb) - p.area) / max(o.T, 1e-12)
            + area_w * abs(p.area - ideal) / max(ideal, 1e-12)
            + 0.04 * (aspect - 1.0)
            + 0.08 * max(0.0, aspect - 2.5)
        )
        if math.isfinite(o.max_len) and max(_max_dim(p.bb), _piece_len(p)) > o.max_len * 1.0005:
            c += 3.0
        if p.area < lim:
            c += 0.6 if o.mode == "min" else 0.4
        if p.area > big:
            c += 2.0 if o.mode == "max" else 0.4
        if p.area < 0.25 * o.T:
            c += 0.3
    # A wrong part count is a hard failure in count mode, so it must outweigh
    # any shape-quality gain.
    return c + 50.0 * abs(len(pieces) - n_want)


def _balance_strip(
    comps: List[Polygon], rest: List[Polygon], unit: float
) -> Tuple[List[Polygon], List[Polygon], List[int]]:
    """Give each strip component a whole number of cells; hand surplus slabs upward.

    Every component keeps ``floor(area / unit)`` exact cells. Its leftover slab
    (the top part above the exact level) is merged into the adjacent component
    of the remaining polygon, so the next strip absorbs it. Components whose
    slab cannot be handed over fall back to the nearest whole cell count.
    """
    rest = list(rest)
    out_comps: List[Polygon] = []
    counts: List[int] = []
    for comp in comps:
        a = poly_area(comp)
        n_c = int(math.floor(a / unit + 1e-9))
        surplus = a - n_c * unit
        if surplus <= unit * 1e-9:
            out_comps.append(comp)
            counts.append(max(n_c, 0))
            continue

        lower: List[Polygon] = []
        slabs: List[Polygon] = [comp]
        if n_c > 0:
            cb = bbox(comp)
            t = cut_at_area(comp, 1, n_c * unit, cb[1], cb[3])
            sp = split_axis(comp, 1, t)
            lower = sp["lo"]  # type: ignore[assignment]
            slabs = sp["hi"]  # type: ignore[assignment]

        ok = (n_c == 0 or len(lower) == 1) and bool(slabs) and bool(rest)
        new_rest = list(rest)
        if ok:
            for s in slabs:
                sb = bbox(s)
                best_j = -1
                best_sh = 0.0
                for j, r in enumerate(new_rest):
                    rb = bbox(r)
                    if rb[1] > sb[3] + 1e-9 or rb[0] > sb[2] or rb[2] < sb[0]:
                        continue
                    sh = shared_length(s, r)
                    if sh > best_sh:
                        best_sh = sh
                        best_j = j
                if best_j < 0:
                    ok = False
                    break
                merged = dissolve([new_rest[best_j], s])
                if len(merged) != 1:
                    ok = False
                    break
                new_rest[best_j] = merged[0]

        if ok:
            rest = new_rest
            if n_c > 0:
                out_comps.append(lower[0])
                counts.append(n_c)
        else:
            out_comps.append(comp)
            counts.append(int(round(a / unit)))
    return out_comps, rest, counts


def _segment_zone(
    zone_poly: Polygon,
    ang: float,
    k: int,
    o: _ZoneOpt,
    align: bool = False,
) -> Dict[str, object]:
    rot = rotate_poly(zone_poly, ang)
    a_tot = poly_area(rot)
    b = bbox(rot)
    v_span = b[3] - b[1]
    n_want = o.forced_n if o.forced_n is not None else _count_for(o.mode, a_tot / o.T)
    k = max(1, min(k, n_want))

    nat: List[float] = []
    prev = 0.0
    for i in range(1, k + 1):
        cum = a_tot if i == k else area_below(rot, 1, b[1] + v_span * i / k)
        nat.append(max(0.0, cum - prev))
        prev = cum
    m = _share_out(nat, n_want, 1)

    unit = a_tot / max(1, n_want)
    bounds = [b[1]]
    cum = 0.0
    lo_v = b[1]
    for i in range(k - 1):
        cum += m[i] * unit
        lo_v = cut_at_area(rot, 1, cum, lo_v, b[3])
        bounds.append(lo_v)
    bounds.append(b[3])

    strips: List[List[Dict[str, object]]] = []
    rest: List[Polygon] = [rot]
    used = 0
    balanced_prev = False
    for i in range(k):
        if i < k - 1:
            lo_list: List[Polygon] = []
            hi_list: List[Polygon] = []
            for q in rest:
                sp = split_axis(q, 1, bounds[i + 1])
                lo_list.extend(sp["lo"])  # type: ignore[arg-type]
                hi_list.extend(sp["hi"])  # type: ignore[arg-type]
            comps = lo_list
            rest = hi_list
        else:
            comps = rest
            rest = []
        if not comps:
            strips.append([])
            continue
        if rest:
            if len(comps) == 1 and not balanced_prev:
                counts = [m[i]]
            else:
                comps, rest, counts = _balance_strip(comps, rest, unit)
                balanced_prev = True
        else:
            remaining = max(0, n_want - used)
            if len(comps) == 1:
                counts = [remaining]
            else:
                counts = _share_out([poly_area(c) for c in comps], remaining, 0)
        used += sum(counts)
        strips.append([_cell_plan(c, o, counts[j]) for j, c in enumerate(comps)])

    aligned = _align_cuts(strips, bounds, o, ALIGN_FRACTION * math.sqrt(max(unit, 1e-12))) if (align and k > 1) else 0

    pieces: List[_Piece] = []
    for si, row in enumerate(strips):
        for cp in row:
            _cut_cells(cp, si, pieces)

    final = _split_long(_absorb(pieces, o), o)
    err = max((abs(p.area - unit) / unit for p in final), default=0.0) if unit > 0.0 else 0.0
    return {
        "ang": ang,
        "k": k,
        "R": rot,
        "pieces": final,
        "cost": _cost_of(final, o),
        "aligned": aligned,
        "err": err,
        "count_ok": len(final) == n_want,
    }


def _strip_counts(zone_poly: Polygon, ang: float, o: _ZoneOpt) -> List[int]:
    _, v_span = extent_at(zone_poly, ang)
    a_tot = poly_area(zone_poly)
    n_want = o.forced_n if o.forced_n is not None else _count_for(o.mode, a_tot / o.T)
    k_min = max(1, math.ceil(v_span / o.max_len - 1e-9)) if math.isfinite(o.max_len) else 1
    k_max = max(n_want, k_min)
    k0 = min(k_max, max(k_min, round(v_span / math.sqrt(max(1e-12, a_tot) / max(1, n_want)))))
    return sorted({k for k in (k0 - 1, k0, k0 + 1) if k_min <= k <= k_max})


def _best_segmentation(
    zone_poly: Polygon,
    o: _ZoneOpt,
    cancelled: Optional[Callable[[], bool]] = None,
) -> Dict[str, object]:
    a_tot = poly_area(zone_poly)
    mr = min_rect(zone_poly)
    long_ang = mr["ang"] if mr["w"] >= mr["h"] else (mr["ang"] + 0.5 * math.pi) % math.pi
    n_want = o.forced_n if o.forced_n is not None else _count_for(o.mode, a_tot / o.T)
    fits = not math.isfinite(o.max_len) or max(mr["w"], mr["h"]) <= o.max_len * 1.0001

    if o.angle is None and fits and n_want <= 1:
        rot = rotate_poly(zone_poly, long_ang)
        pieces = [_mk_piece(rot, 0)]
        return {"ang": long_ang, "k": 1, "R": rot, "pieces": pieces, "cost": _cost_of(pieces, o), "aligned": 0}

    best: Optional[Dict[str, object]] = None

    def try_ang(ang_rad: float) -> None:
        nonlocal best
        if cancelled is not None and cancelled():
            raise CancelledError("Partition cancelled")
        ang_norm = ang_rad % math.pi
        for k in _strip_counts(zone_poly, ang_norm, o):
            res = _segment_zone(zone_poly, ang_norm, k, o, align=False)
            if k > 1 and (res["err"] > 1e-4 or not res["count_ok"]):  # type: ignore[operator]
                # Sweep the strips from the opposite side: the last strip is the
                # only one that cannot hand its surplus on, so starting from the
                # other end often makes every part exact.
                flipped = _segment_zone(zone_poly, ang_norm + math.pi, k, o, align=False)
                if flipped["cost"] < res["cost"] - 1e-9:  # type: ignore[operator]
                    res = flipped
            if best is None or res["cost"] < best["cost"] - 1e-9:  # type: ignore[operator]
                best = res

    def line_up(res: Dict[str, object]) -> Dict[str, object]:
        if not o.align or res["k"] < 2:  # type: ignore[operator]
            return res
        al = _segment_zone(zone_poly, res["ang"], res["k"], o, align=True)  # type: ignore[arg-type]
        if al["aligned"]:
            al["cost"] = res["cost"]
            return al
        return res

    if o.angle is not None:
        try_ang(o.angle)
        if best is None:
            raise RuntimeError("Could not find a valid partition orientation.")
        return line_up(best)

    # Coarser angle sweeps for very large part counts keep runtimes bounded.
    step = 10 if o.coarse else 6
    if n_want > 400:
        step = max(step, 15)
    elif n_want > 120:
        step = max(step, 10)
    cands = {float(d) for d in range(0, 180, step)}
    cands.add(round((mr["ang"] * R2D) % 180.0, 1))
    cands.add(round(((mr["ang"] * R2D + 90.0) % 180.0), 1))
    for d in sorted(cands):
        try_ang(d * D2R)

    if best is None:
        raise RuntimeError("Could not find a valid partition orientation.")
    if not o.coarse:
        base_ang: float = best["ang"]  # type: ignore[assignment]
        refine = (-3, -2, -1, 1, 2, 3) if n_want <= 120 else (-2, 2)
        for dd in refine:
            try_ang(base_ang + dd * D2R)
    return line_up(best)


# ---------------------------------------------------------------------------
# Reflex-corner concave bend zones (+ exact-area parallel chord shift!)
# ---------------------------------------------------------------------------


def _chord_split_at(
    poly: Polygon,
    phi: float,
    v_cut: float,
    target_u: float,
    u_tol: float,
    min_chord_len: float,
) -> Optional[Tuple[List[Dict[str, object]], Tuple[float, float]]]:
    """Split poly along a single interior chord on line v = v_cut near target_u."""
    c = math.cos(phi)
    s = math.sin(phi)
    rot = rotate_poly(poly, phi)
    sp = split_axis(rot, 1, v_cut)
    lo_polys: List[Polygon] = sp["lo"]  # type: ignore[assignment]
    hi_polys: List[Polygon] = sp["hi"]  # type: ignore[assignment]
    if not lo_polys or not hi_polys:
        return None
    cv: float = sp["c"]  # type: ignore[assignment]

    xs: List[float] = []
    for ring in rot:
        if len(ring) < 3:
            continue
        ax, ay = ring[-1]
        for bx, by in ring:
            if (ay > cv) != (by > cv):
                xs.append(ax + (cv - ay) * (bx - ax) / (by - ay))
            ax, ay = bx, by
    xs.sort()

    chord: Optional[Tuple[float, float]] = None
    best_dist = math.inf
    for k in range(0, len(xs) - 1, 2):
        xa, xb = xs[k], xs[k + 1]
        if xb - xa <= min_chord_len:
            continue
        if u_tol >= 0.0:
            if abs(xa - target_u) < u_tol:
                chord = (xa, xb)
                break
        else:
            # Pick chord interval whose midpoint or span is closest to target_u
            if xa <= target_u <= xb:
                d = 0.0
            else:
                d = min(abs(xa - target_u), abs(xb - target_u))
            if d < best_dist:
                best_dist = d
                chord = (xa, xb)
    if chord is None:
        return None

    pieces = [{"p": p, "lo": True} for p in lo_polys] + [{"p": p, "lo": False} for p in hi_polys]

    def edges_on(p2: Polygon) -> List[Tuple[float, float]]:
        segs: List[Tuple[float, float]] = []
        for ring in p2:
            n = len(ring)
            for i in range(n):
                a = ring[i]
                b = ring[(i + 1) % n]
                if a[1] == cv and b[1] == cv:
                    segs.append((min(a[0], b[0]), max(a[0], b[0])))
        return segs

    ed = [edges_on(item["p"]) for item in pieces]  # type: ignore[arg-type]
    parent = list(range(len(pieces)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(pieces)):
        if not pieces[i]["lo"]:
            continue
        for j in range(len(pieces)):
            if pieces[j]["lo"]:
                continue
            for a0, a1 in ed[i]:
                for b0, b1 in ed[j]:
                    lo_u = max(a0, b0)
                    hi_u = min(a1, b1)
                    if hi_u - lo_u <= 1e-9:
                        continue
                    mid = 0.5 * (lo_u + hi_u)
                    if not (chord[0] < mid < chord[1]):
                        parent[find(i)] = find(j)

    groups: Dict[int, Dict[str, object]] = {}
    for i, item in enumerate(pieces):
        g = find(i)
        if g not in groups:
            groups[g] = {"polys": [], "lo": item["lo"]}
        groups[g]["polys"].append(item["p"])  # type: ignore[attr-defined]
    if len(groups) != 2:
        return None

    zones: List[Dict[str, object]] = []
    for g in groups.values():
        g_polys: List[Polygon] = g["polys"]  # type: ignore[assignment]
        d_polys = dissolve(g_polys) if len(g_polys) > 1 else g_polys
        if len(d_polys) != 1:
            return None
        zones.append({"poly": unrotate_poly(d_polys[0], phi), "lo": g["lo"]})

    pa = unrotate_pt((chord[0], cv), phi)
    pb = unrotate_pt((chord[1], cv), phi)
    nrm = (-s, c)
    result = [
        {
            "poly": z["poly"],
            "lo": z["lo"],
            "chord": {"a": pa, "b": pb, "n": nrm if z["lo"] else (-nrm[0], -nrm[1])},
        }
        for z in zones
    ]
    # Canonical order: lo-side first, hi-side second
    result.sort(key=lambda z: 0 if z["lo"] else 1)
    return result, chord


def _chord_split(poly: Polygon, corner: Point, phi: float) -> Optional[Tuple[List[Dict[str, object]], Tuple[float, float], float]]:
    c = math.cos(phi)
    s = math.sin(phi)
    ru = corner[0] * c + corner[1] * s
    rv = -corner[0] * s + corner[1] * c
    span = poly_span(poly)
    res = _chord_split_at(poly, phi, rv, ru, max(1e-4, span * 5e-5), max(1e-4, span * 1e-4))
    if res is None:
        return None
    zones, chord = res
    return zones, chord, rv


def _shift_chord_to_exact_area(
    poly: Polygon,
    phi: float,
    rv0: float,
    chord0: Tuple[float, float],
    target_lo_area: float,
    unit_area: float,
) -> Optional[List[Dict[str, object]]]:
    """Shift a bend chord parallel to phi so the lo-side zone has exact area target_lo_area."""
    span = poly_span(poly)
    min_chord = max(1e-4, span * 1e-4)
    chord_mid_u = 0.5 * (chord0[0] + chord0[1])

    def eval_at(v_try: float) -> Optional[Tuple[float, List[Dict[str, object]]]]:
        res = _chord_split_at(poly, phi, v_try, chord_mid_u, -1.0, min_chord)
        if res is None:
            return None
        zs, _ = res
        return poly_area(zs[0]["poly"]), zs  # type: ignore[arg-type]

    base = eval_at(rv0)
    if base is None:
        return None
    a0, z0 = base
    if abs(a0 - target_lo_area) <= unit_area * 1e-5:
        return z0

    direction = 1.0 if target_lo_area > a0 else -1.0
    step = 0.04 * span
    v_prev = rv0
    a_prev = a0
    v_bracket = None
    for k in range(1, 16):
        v_try = rv0 + direction * step * k
        ev = eval_at(v_try)
        if ev is None:
            # Try halving step once to stay inside valid bend corridor
            ev = eval_at(0.5 * (v_prev + v_try))
            if ev is None:
                return None
            v_try = 0.5 * (v_prev + v_try)
        a_try, z_try = ev
        if (direction > 0.0 and a_try >= target_lo_area) or (
            direction < 0.0 and a_try <= target_lo_area
        ):
            v_bracket = (v_prev, v_try, a_prev, a_try, z_try)
            break
        v_prev = v_try
        a_prev = a_try

    if v_bracket is None:
        return None

    v_a, v_b, a_a, a_b, best_z = v_bracket
    best_err = abs(a_b - target_lo_area)
    if abs(a_a - target_lo_area) < best_err:
        best_err = abs(a_a - target_lo_area)
        best_z = z0

    for _ in range(32):
        if abs(v_b - v_a) <= max(1e-10, span * 1e-11):
            break
        v_m = 0.5 * (v_a + v_b)
        ev = eval_at(v_m)
        if ev is None:
            break
        a_m, z_m = ev
        err = abs(a_m - target_lo_area)
        if err < best_err:
            best_err = err
            best_z = z_m
        if err <= unit_area * 1e-6:
            return z_m
        if (a_m < target_lo_area) == (a_a < a_b):
            v_a, a_a = v_m, a_m
        else:
            v_b, a_b = v_m, a_m

    if best_err <= unit_area * 1e-4:
        return best_z
    return None


def _reflex_corners(poly: Polygon, min_turn: float) -> List[Dict[str, object]]:
    r = poly[0]
    n = len(r)
    out = []
    for i in range(n):
        a = r[(i - 1) % n]
        b = r[i]
        c = r[(i + 1) % n]
        d1 = (b[0] - a[0], b[1] - a[1])
        d2 = (c[0] - b[0], c[1] - b[1])
        turn = math.atan2(d1[0] * d2[1] - d1[1] * d2[0], d1[0] * d2[0] + d1[1] * d2[1])
        if turn < -min_turn:
            out.append({"i": i, "p": b, "d1": d1, "d2": d2, "turn": turn})
    return out


def _mr_waste(poly: Polygon) -> float:
    return min_rect(poly)["area"] - poly_area(poly)


def _touches_line(poly: Polygon, ch: Dict[str, object]) -> bool:
    pa: Point = ch["a"]  # type: ignore[assignment]
    pb: Point = ch["b"]  # type: ignore[assignment]
    dx = pb[0] - pa[0]
    dy = pb[1] - pa[1]
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return False
    tol = max(1e-4, length * 1e-5)
    on = 0
    for px, py in poly[0]:
        d = abs((px - pa[0]) * dy - (py - pa[1]) * dx) / length
        t = ((px - pa[0]) * dx + (py - pa[1]) * dy) / (length * length)
        if d < tol and -1e-3 < t < 1.0 + 1e-3:
            on += 1
    return on >= 2


def _zones_of(
    poly: Polygon,
    o: _ZoneOpt,
    depth: int = 0,
    chords: Optional[List[Dict[str, object]]] = None,
    cancelled: Optional[Callable[[], bool]] = None,
) -> List[Dict[str, object]]:
    ch_list = list(chords) if chords else []
    a_tot = poly_area(poly)
    n_tot = o.forced_n if o.forced_n is not None else _count_for(o.mode, a_tot / o.T)
    one = [{"poly": poly, "chords": ch_list, "n": n_tot}]
    if o.angle is not None or not o.zones or depth >= 3 or n_tot < 3 or a_tot < 2.5 * o.T:
        return one

    coarse_opt = _ZoneOpt(
        T=o.T,
        mode=o.mode,
        max_len=o.max_len,
        offcut=o.offcut,
        angle=None,
        zones=False,
        exact_zones=o.exact_zones,
        align=False,
        overlap=0.0,
        coarse=True,
        forced_n=n_tot,
    )
    w0 = _mr_waste(poly)
    if w0 < 0.08 * a_tot:
        return one
    base_cost: float = _best_segmentation(poly, coarse_opt, cancelled)["cost"]  # type: ignore[assignment]

    unit_area = a_tot / n_tot
    cands = []
    for rc in _reflex_corners(poly, 12.0 * D2R):
        d1: Point = rc["d1"]  # type: ignore[assignment]
        d2: Point = rc["d2"]  # type: ignore[assignment]
        l1 = math.hypot(d1[0], d1[1]) or 1.0
        l2 = math.hypot(d2[0], d2[1]) or 1.0
        dirs = [
            math.atan2(d1[1], d1[0]),
            math.atan2(-d2[1], -d2[0]),
            math.atan2(d1[1] / l1 - d2[1] / l2, d1[0] / l1 - d2[0] / l2),
        ]
        for phi in dirs:
            cs = _chord_split(poly, rc["p"], phi)  # type: ignore[arg-type]
            if cs is None:
                continue
            zs, chord0, rv0 = cs
            a0 = poly_area(zs[0]["poly"])  # type: ignore[arg-type]
            a1 = poly_area(zs[1]["poly"])  # type: ignore[arg-type]
            if min(a0, a1) < max(1.2 * o.T, 0.08 * a_tot):
                continue

            n0 = max(1, min(n_tot - 1, round(a0 / unit_area)))
            n1 = n_tot - n0

            if o.exact_zones:
                shifted = _shift_chord_to_exact_area(
                    poly, phi, rv0, chord0, n0 * unit_area, unit_area
                )
                if shifted is not None:
                    zs = shifted
                    a0 = poly_area(zs[0]["poly"])  # type: ignore[arg-type]
                    a1 = poly_area(zs[1]["poly"])  # type: ignore[arg-type]
                    if min(a0, a1) < max(0.85 * unit_area, 0.05 * a_tot):
                        continue

            gain = w0 - _mr_waste(zs[0]["poly"]) - _mr_waste(zs[1]["poly"])  # type: ignore[arg-type]
            if gain > 0.05 * a_tot:
                cands.append({"z": zs, "ns": (n0, n1), "gain": gain})

    cands.sort(key=lambda item: item["gain"], reverse=True)
    best = None
    for cand in cands[:4]:
        total_c = 0.0
        for z_item, n_sub in zip(cand["z"], cand["ns"]):
            sub_opt = _ZoneOpt(
                T=unit_area,
                mode="target",
                max_len=o.max_len,
                offcut=o.offcut,
                angle=None,
                zones=False,
                exact_zones=o.exact_zones,
                align=False,
                overlap=0.0,
                coarse=True,
                forced_n=n_sub,
            )
            total_c += _best_segmentation(z_item["poly"], sub_opt, cancelled)["cost"]  # type: ignore[operator]
        if best is None or total_c < best["cost"]:
            best = {**cand, "cost": total_c}

    if best is None:
        return one
    if o.exact_zones and o.overlap <= 0.0:
        margin = 0.0 if best["gain"] > 0.25 * a_tot else 0.05
    else:
        margin = 0.3 + 0.03 * n_tot
    if best["cost"] > base_cost - margin:
        return one

    out = []
    for z_item, n_sub in zip(best["z"], best["ns"]):
        z_poly: Polygon = z_item["poly"]
        keep = [ch for ch in ch_list if _touches_line(z_poly, ch)]
        sub_opt = _ZoneOpt(
            T=unit_area,
            mode="target",
            max_len=o.max_len,
            offcut=o.offcut,
            angle=None,
            zones=o.zones,
            exact_zones=o.exact_zones,
            align=o.align,
            overlap=o.overlap,
            coarse=False,
            forced_n=n_sub,
        )
        out.extend(_zones_of(z_poly, sub_opt, depth + 1, keep + [z_item["chord"]], cancelled))
    return out


def _push_chords(
    poly: Polygon, chords: Sequence[Dict[str, object]], d: float, parent: Polygon
) -> Polygon:
    """Extend edges lying on zone chords outward by d (for overlap mode)."""
    if not chords or d <= 0.0:
        return poly

    def on_parent(pt: Point) -> bool:
        return boundary_dist(pt, parent) < 1e-3

    out_rings: Polygon = []
    for ring in poly:
        r = list(ring)
        for ch in chords:
            pa: Point = ch["a"]  # type: ignore[assignment]
            pb: Point = ch["b"]  # type: ignore[assignment]
            nrm: Point = ch["n"]  # type: ignore[assignment]
            dx, dy = pb[0] - pa[0], pb[1] - pa[1]
            length = math.hypot(dx, dy)
            if length < 1e-9:
                continue

            def sd(pt: Point) -> float:
                return (pt[0] - pa[0]) * nrm[0] + (pt[1] - pa[1]) * nrm[1]

            def on_line(pt: Point) -> bool:
                t = ((pt[0] - pa[0]) * dx + (pt[1] - pa[1]) * dy) / (length * length)
                return abs(sd(pt)) < 1e-3 and -1e-3 < t < 1.0 + 1e-3

            n = len(r)
            on_flags = [on_line(p) for p in r]
            if sum(on_flags) < 2:
                continue

            def walk(p_pt: Point, from_pt: Point) -> Optional[List[Point]]:
                for pr in parent:
                    m = len(pr)
                    for j in range(m):
                        a, b = pr[j], pr[(j + 1) % m]
                        l2 = (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2
                        if l2 == 0.0:
                            continue
                        t = ((p_pt[0] - a[0]) * (b[0] - a[0]) + (p_pt[1] - a[1]) * (b[1] - a[1])) / l2
                        if t < -1e-9 or t > 1.0 + 1e-9:
                            continue
                        px = a[0] + t * (b[0] - a[0]) - p_pt[0]
                        py = a[1] + t * (b[1] - a[1]) - p_pt[1]
                        if px * px + py * py > 1e-6:
                            continue
                        fwd = (p_pt[0] - from_pt[0]) * (b[0] - a[0]) + (p_pt[1] - from_pt[1]) * (b[1] - a[1]) > 0.0
                        path: List[Point] = []
                        cur = p_pt
                        k = (j + 1) % m if fwd else j
                        for step in range(m + 1):
                            nx = pr[k]
                            s0, s1 = sd(cur), sd(nx)
                            if s1 >= d and abs(s1 - s0) > 1e-12:
                                f = (d - s0) / (s1 - s0)
                                path.append((cur[0] + f * (nx[0] - cur[0]), cur[1] + f * (nx[1] - cur[1])))
                                return path
                            if s1 < -1e-6 and step > 0:
                                return None
                            path.append(nx)
                            cur = nx
                            k = (k + 1) % m if fwd else (k - 1) % m
                        return None
                return None

            def extend(p_pt: Point, from_pt: Point) -> Optional[List[Point]]:
                ex, ey = p_pt[0] - from_pt[0], p_pt[1] - from_pt[1]
                den = ex * nrm[0] + ey * nrm[1]
                el = math.hypot(ex, ey)
                if abs(den) > 0.2 * el:
                    t = d / den
                    x = (p_pt[0] + t * ex, p_pt[1] + t * ey)
                    if t > 0.0 and math.hypot(x[0] - p_pt[0], x[1] - p_pt[1]) < 6.0 * d:
                        return [x]
                return None

            new_r: List[Point] = []
            for i in range(n):
                p = r[i]
                if not on_flags[i]:
                    new_r.append(p)
                    continue
                prev_on = on_flags[(i - 1) % n]
                next_on = on_flags[(i + 1) % n]
                if not prev_on and not next_on:
                    new_r.append(p)
                    continue
                q = (p[0] + nrm[0] * d, p[1] + nrm[1] * d)
                if prev_on and next_on:
                    new_r.append(q)
                    continue
                other = r[(i - 1) % n] if not prev_on else r[(i + 1) % n]
                mid_pt = (0.5 * (p[0] + other[0]), 0.5 * (p[1] + other[1]))
                via_area = on_parent(p) and on_parent(other) and on_parent(mid_pt)
                path = (walk(p, other) if via_area else None) or extend(p, other) or [q]
                if not prev_on:
                    new_r.append(p)
                    new_r.extend(path)
                else:
                    new_r.extend(reversed(path))
                    new_r.append(p)
            r = clean_ring(new_r, 1e-9)
        out_rings.append(r)
    return out_rings


def _fly_polygon(rot_zone: Polygon, piece: _Piece, half_ov: float) -> Polygon:
    if half_ov <= 0.0:
        return piece.poly
    rects = [(r[0] - half_ov, r[1] + half_ov, r[2] - half_ov, r[3] + half_ov) for r in piece.rects]
    clipped = clip_to_rects(rot_zone, rects)
    pt = interior_point(piece.poly)
    keep = [q for q in clipped if in_poly(pt, q)]
    return keep[0] if keep else piece.poly


def _order_pieces(pieces: List[_Piece]) -> List[_Piece]:
    """Order pieces strip-by-strip in boustrophedon (serpentine) sweep order."""
    cents = [centroid(p.poly) for p in pieces]
    strips = sorted({p.strip for p in pieces})
    out: List[_Piece] = []
    for k, s in enumerate(strips):
        idxs = [i for i, p in enumerate(pieces) if p.strip == s]
        idxs.sort(key=lambda i: (-cents[i][0] if k % 2 else cents[i][0]))
        for i in idxs:
            out.append(pieces[i])
    return out


# ---------------------------------------------------------------------------
# 1D Parallel Strips mode (with optional auto-angle optimization!)
# ---------------------------------------------------------------------------


def _partition_strips(
    poly: Polygon,
    n_want: int,
    options: DivideOptions,
    cancelled: Optional[Callable[[], bool]] = None,
) -> PartitionResult:
    a_tot = poly_area(poly)
    ideal = a_tot / max(1, n_want)

    def eval_angle(ang_rad: float) -> Tuple[float, List[List[Polygon]], float]:
        if cancelled is not None and cancelled():
            raise CancelledError("Partition cancelled")
        rot = rotate_poly(poly, ang_rad)
        b = bbox(rot)
        cuts = [cut_at_area(rot, 1, ideal * i, b[1], b[3]) for i in range(1, n_want)]
        rest: List[Polygon] = [rot]
        groups: List[List[Polygon]] = []
        for c_val in cuts:
            lo_list: List[Polygon] = []
            hi_list: List[Polygon] = []
            for q in rest:
                sp = split_axis(q, 1, c_val)
                lo_list.extend(sp["lo"])  # type: ignore[arg-type]
                hi_list.extend(sp["hi"])  # type: ignore[arg-type]
            groups.append(lo_list)
            rest = hi_list
        groups.append(rest)

        extra_comps = 0
        pps: List[float] = []
        for grp in groups:
            if not grp:
                extra_comps += 5
                continue
            if len(grp) > 1:
                extra_comps += len(grp) - 1
            for g in grp:
                pps.append(polsby_popper(g))
        mean_pp = (sum(pps) / len(pps)) if pps else 0.0
        cost = 5.0 * extra_comps + (1.0 - mean_pp)
        return cost, groups, ang_rad

    if options.angle_deg is not None:
        ang_rad = (options.angle_deg % 180.0) * D2R
        _, best_groups, best_ang = eval_angle(ang_rad)
    else:
        mr = min_rect(poly)
        cands = {float(d) for d in range(0, 180, 6)}
        cands.add(round((mr["ang"] * R2D) % 180.0, 1))
        cands.add(round(((mr["ang"] * R2D + 90.0) % 180.0), 1))
        best = None
        for d in sorted(cands):
            res = eval_angle(d * D2R)
            if best is None or res[0] < best[0] - 1e-9:
                best = res
        if best is None:
            raise RuntimeError("Could not find a valid partition orientation.")
        base_ang = best[2]
        for dd in (-3, -2, -1, 1, 2, 3):
            res = eval_angle((base_ang + dd * D2R) % math.pi)
            if res[0] < best[0] - 1e-9:
                best = res
        _, best_groups, best_ang = best

    ang_deg = (best_ang * R2D) % 180.0
    out_pieces: List[PieceResult] = []
    for si, grp in enumerate(best_groups):
        unrot = [unrotate_poly(g, best_ang) for g in grp]
        area_s = sum(poly_area(g) for g in unrot)
        per_s = sum(
            sum(
                math.hypot(r[i][0] - r[i - 1][0], r[i][1] - r[i - 1][1])
                for i in range(len(r))
            )
            for g in unrot
            for r in g
        )
        pp = (4.0 * math.pi * area_s) / (per_s * per_s) if per_s > 0.0 else 0.0
        obb = obb_fill(unrot[0]) if len(unrot) == 1 else 0.0
        out_pieces.append(
            PieceResult(
                polys=unrot,
                area=area_s,
                target_area=ideal,
                angle_deg=ang_deg,
                zone_index=0,
                strip_index=si,
                compactness_pp=pp,
                obb_fill_ratio=obb,
            )
        )

    return PartitionResult(
        pieces=out_pieces,
        input_area=a_tot,
        ideal_count=n_want,
        ideal_piece_area=ideal,
        zones_count=1,
        primary_angle_deg=ang_deg,
        aligned_junctions=0,
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def _repair_count(pieces: List[_Piece], n_target: int, o: _ZoneOpt) -> List[_Piece]:
    """Last-resort fix so a zone returns exactly ``n_target`` pieces.

    Too many pieces: merge the smallest into the neighbour sharing the longest
    cut edge. Too few: halve the largest piece. Areas may then deviate from the
    ideal; the caller reports that as a warning.
    """
    pieces = list(pieces)
    for _ in range(4 * max(1, n_target) + 8):
        if len(pieces) > n_target:
            si = min(range(len(pieces)), key=lambda i: pieces[i].area)
            p = pieces[si]
            best_j = -1
            best_sh = 0.0
            for j, q in enumerate(pieces):
                if j == si or not _bb_touch(p.bb, q.bb):
                    continue
                sh = shared_length(p.poly, q.poly)
                if sh > best_sh:
                    best_sh = sh
                    best_j = j
            if best_j < 0:
                break
            merged = dissolve([p.poly, pieces[best_j].poly])
            if len(merged) != 1:
                break
            np_piece = _mk_piece(merged[0], pieces[best_j].strip, p.rects + pieces[best_j].rects)
            pieces = [x for i, x in enumerate(pieces) if i not in (si, best_j)] + [np_piece]
        elif len(pieces) < n_target:
            order = sorted(range(len(pieces)), key=lambda i: -pieces[i].area)
            done = False
            for li in order:
                halves = _halve(pieces[li], o)
                if halves is not None:
                    pieces = [x for i, x in enumerate(pieces) if i != li] + [halves[0], halves[1]]
                    done = True
                    break
            if not done:
                break
        else:
            break
    return pieces


def _resolve_counts(a_tot: float, opts: DivideOptions) -> Tuple[int, float, str, Optional[int]]:
    if opts.mode == "count":
        if opts.parts < 1:
            raise ValueError("Number of parts must be at least 1.")
        n_want = int(opts.parts)
        return n_want, a_tot / n_want, "target", n_want
    if opts.mode == "area":
        if opts.target_area <= 0.0:
            raise ValueError("Target area must be greater than zero.")
        target_a = float(opts.target_area)
        rule = opts.size_rule if opts.size_rule in ("target", "max", "min") else "target"
        return _count_for(rule, a_tot / target_a), target_a, rule, None
    raise ValueError(f"Unsupported mode: {opts.mode!r}")


def _partition_core(
    poly: Polygon,
    opts: DivideOptions,
    cancelled: Optional[Callable[[], bool]],
) -> PartitionResult:
    """Partition a normalized polygon that is already centred near the origin."""
    a_tot = poly_area(poly)
    n_want, target_a, rule, forced_n = _resolve_counts(a_tot, opts)
    ideal_area = a_tot / max(1, n_want)

    if n_want <= 1:
        return PartitionResult(
            pieces=[
                PieceResult(
                    polys=[poly],
                    area=a_tot,
                    target_area=ideal_area,
                    angle_deg=0.0,
                    zone_index=0,
                    strip_index=0,
                    compactness_pp=polsby_popper(poly),
                    obb_fill_ratio=obb_fill(poly),
                )
            ],
            input_area=a_tot,
            ideal_count=1,
            ideal_piece_area=a_tot,
            zones_count=1,
            primary_angle_deg=0.0,
            aligned_junctions=0,
        )

    if opts.layout == "strips":
        return _partition_strips(poly, n_want, opts, cancelled)

    # 2D Compact Grid mode
    ang_rad = ((opts.angle_deg % 180.0) * D2R) if opts.angle_deg is not None else None
    max_len = float(opts.max_length) if (opts.max_length is not None and opts.max_length > 0.0) else math.inf

    z_opt = _ZoneOpt(
        T=target_a,
        mode=rule,
        max_len=max_len,
        offcut=opts.offcut_ratio,
        angle=ang_rad,
        zones=bool(opts.zones and ang_rad is None),
        exact_zones=bool(opts.exact_zones),
        align=bool(opts.align_cuts),
        overlap=max(0.0, float(opts.overlap)),
        coarse=False,
        forced_n=forced_n if opts.mode == "count" else n_want,
    )

    zones = _zones_of(poly, z_opt, depth=0, chords=[], cancelled=cancelled)

    out_pieces: List[PieceResult] = []
    total_aligned = 0
    primary_ang_deg = 0.0
    warnings: List[str] = []

    for zi, z in enumerate(zones):
        z_poly: Polygon = z["poly"]  # type: ignore[assignment]
        z_chords: List[Dict[str, object]] = z["chords"]  # type: ignore[assignment]
        z_n: int = z["n"]  # type: ignore[assignment]
        sub_opt = _ZoneOpt(
            T=ideal_area,
            mode="target" if opts.mode == "count" else rule,
            max_len=max_len,
            offcut=opts.offcut_ratio,
            angle=ang_rad,
            zones=False,
            exact_zones=opts.exact_zones,
            align=bool(opts.align_cuts),
            overlap=z_opt.overlap,
            coarse=False,
            forced_n=z_n,
        )
        seg_res = _best_segmentation(z_poly, sub_opt, cancelled)
        z_ang: float = seg_res["ang"]  # type: ignore[assignment]
        z_ang_deg = (z_ang * R2D) % 180.0
        if zi == 0:
            primary_ang_deg = z_ang_deg
        total_aligned += int(seg_res.get("aligned", 0))  # type: ignore[arg-type]

        rot_zone: Polygon = seg_res["R"]  # type: ignore[assignment]
        zone_pieces: List[_Piece] = seg_res["pieces"]  # type: ignore[assignment]
        if len(zone_pieces) != z_n:
            zone_pieces = _repair_count(zone_pieces, z_n, sub_opt)
        ordered = _order_pieces(zone_pieces)
        for p in ordered:
            if z_opt.overlap > 0.0:
                fly_rot = _fly_polygon(rot_zone, p, 0.5 * z_opt.overlap)
                out_poly = _push_chords(unrotate_poly(fly_rot, z_ang), z_chords, 0.5 * z_opt.overlap, poly)
            else:
                out_poly = unrotate_poly(p.poly, z_ang)
            out_area = poly_area(out_poly)
            out_pieces.append(
                PieceResult(
                    polys=[out_poly],
                    area=out_area,
                    target_area=ideal_area,
                    angle_deg=z_ang_deg,
                    zone_index=zi,
                    strip_index=p.strip,
                    compactness_pp=polsby_popper(out_poly),
                    obb_fill_ratio=obb_fill(out_poly),
                    core_area=p.area,
                )
            )

    return PartitionResult(
        pieces=out_pieces,
        input_area=a_tot,
        ideal_count=n_want,
        ideal_piece_area=ideal_area,
        zones_count=len(zones),
        primary_angle_deg=primary_ang_deg,
        aligned_junctions=total_aligned,
        warnings=warnings,
    )


def partition_polygon(
    raw_poly: Sequence[Sequence[Point]],
    options: Optional[DivideOptions] = None,
    cancelled: Optional[Callable[[], bool]] = None,
) -> PartitionResult:
    """Partition a single planar polygon (outer CCW + optional CW holes).

    The polygon is shifted to a local origin before any arithmetic (large
    projected coordinates such as UTM eastings/northings would otherwise cost
    several significant digits), and output vertices are snapped back so the
    pieces reproduce the input boundary bit-for-bit and neighbouring pieces
    share identical vertices, also across orientation zones.

    Parameters
    ----------
    raw_poly : sequence of rings (each a sequence of (x, y) tuples)
        Input polygon in a planar coordinate frame (metres or CRS units).
    options : DivideOptions, optional
        Partitioning configuration.
    cancelled : callable, optional
        Zero-argument callable returning True if the operation should abort.

    The returned :class:`PartitionResult` lists any quality problems (wrong part
    count, area deviation above ``AREA_WARN_PCT``) in ``warnings``.
    """
    opts = options or DivideOptions()
    poly = normalize(raw_poly)
    if not poly:
        raise ValueError("Input polygon is empty or degenerate.")
    if poly_area(poly) <= 0.0:
        raise ValueError("Input polygon has zero or negative area.")

    b = bbox(poly)
    cx = 0.5 * (b[0] + b[2])
    cy = 0.5 * (b[1] + b[3])
    local = normalize(translate_poly(poly, -cx, -cy))
    if not local:
        raise ValueError("Input polygon is empty or degenerate.")

    res = _partition_core(local, opts, cancelled)

    span = max(b[2] - b[0], b[3] - b[1], 1e-12)
    max_abs = max(abs(b[0]), abs(b[1]), abs(b[2]), abs(b[3]))
    tol = max(span * 1e-9, max_abs * 4e-15, 1e-12)
    ref_pts = [p for r in poly for p in r]
    moved = [[translate_poly(pl, cx, cy) for pl in pr.polys] for pr in res.pieces]
    flat = [pl for group in moved for pl in group]
    snapped = snap_vertices(flat, ref_pts, tol)
    if len(snapped) == len(flat):
        k = 0
        for pr, group in zip(res.pieces, moved):
            pr.polys = snapped[k:k + len(group)]
            k += len(group)
    else:  # snapping collapsed something degenerate: keep unsnapped output
        for pr, group in zip(res.pieces, moved):
            pr.polys = group

    n_got = len(res.pieces)
    if n_got != res.ideal_count:
        res.warnings.append(
            f"produced {n_got} parts instead of {res.ideal_count} "
            "(shape too irregular for the chosen layout/angle)."
        )
    worst = res.max_area_error_pct
    if worst > AREA_WARN_PCT:
        res.warnings.append(
            f"largest part area deviation is {worst:.2f}% from the ideal "
            "(try Auto-optimal orientation or the 1D Parallel Strips layout)."
        )
    return res
