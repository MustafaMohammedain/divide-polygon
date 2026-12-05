# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""QGIS geometry/CRS adapter bridging QgsGeometry <-> analytical planar engine.

Working frames
--------------
* **Native** -- projected layers whose area scale is (near) constant across the
  feature are divided directly in source coordinates, so the original boundary
  is reproduced exactly. Areas are converted to true ground m^2 with the
  feature's ellipsoidal/planar area ratio (``QgsDistanceArea``), which keeps
  target areas and reported areas right even for EPSG:3857 or UTM scale error.
* **Geodetic** -- geographic layers (any datum), layers without usable linear
  units, and projected layers whose area scale varies by more than
  ``SCALE_SPREAD_LIMIT`` across the feature (e.g. a large polygon in Web
  Mercator) are projected into a feature-centred ellipsoidal Lambert Azimuthal
  Equal-Area frame. Equal planar area there means equal ground area.
"""

from dataclasses import dataclass, field, replace
import math
import traceback
from typing import Callable, List, Optional, Sequence, Tuple

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsDistanceArea,
    QgsFeature,
    QgsField,
    QgsFieldConstraints,
    QgsFields,
    QgsGeometry,
    QgsPointXY,
    QgsUnitTypes,
    QgsWkbTypes,
)

from .engine import CancelledError, DivideOptions, PartitionResult, _share_out, partition_polygon
from .geodesy import LocalEqualAreaFrame
from .geometry import Point, Polygon, Ring, bbox, normalize, poly_area, snap_vertices
from .units import to_square_metres
from ..ui.compat import (
    AREA_SQ_METERS,
    DIST_DEGREES,
    DIST_METERS,
    DIST_UNKNOWN,
    GEOM_POLYGON,
    QVARIANT_DOUBLE,
    QVARIANT_INT,
    QVARIANT_LONGLONG,
    TRANSFORM_REVERSE,
    WKB_GEOMETRY_COLLECTION,
    log_message,
)

SCALE_SPREAD_LIMIT = 1e-3  # 0.1 % area-scale variation across a feature
_WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")


@dataclass
class OutputPart:
    """One output feature ready to be written to a QGIS layer or previewed."""

    source_fid: int
    source_attributes: list
    geometry: QgsGeometry
    part_id: int
    zone_index: int
    area_m2: float
    target_m2: float
    error_pct: float
    angle_deg: float
    compactness_pp: float


@dataclass
class BatchSummary:
    """Aggregated diagnostics for a divided batch of input features."""

    parts: List[OutputPart]
    input_features: int
    total_input_area_m2: float
    total_output_area_m2: float
    max_error_pct: float
    mean_error_pct: float
    mean_compactness_pp: float
    zones_total: int
    slivers: int
    warnings: List[str]
    failed_features: int = 0


# ---------------------------------------------------------------------------
# Output attribute schema
# ---------------------------------------------------------------------------

# Always written: what almost every user needs (all names <= 10 chars so they
# survive Shapefile export unchanged).
BASIC_FIELDS = (
    ("pd_part", QVARIANT_INT),        # 1-based part number within its source feature
    ("pd_area_m2", QVARIANT_DOUBLE),  # true ground area of the part (m^2)
)

# Optional (Advanced > "Add diagnostic fields"): QA / debugging information.
DIAGNOSTIC_FIELDS = (
    ("pd_src_fid", QVARIANT_LONGLONG),  # feature id of the source polygon
    ("pd_zone", QVARIANT_INT),          # orientation zone (1-based)
    ("pd_targ_m2", QVARIANT_DOUBLE),    # ideal equal-share area (m^2)
    ("pd_err_pct", QVARIANT_DOUBLE),    # deviation from the ideal area (%)
    ("pd_angle", QVARIANT_DOUBLE),      # cut orientation (degrees)
    ("pd_compact", QVARIANT_DOUBLE),    # Polsby-Popper compactness (0-1)
)


def build_output_fields(
    source_fields: Optional[QgsFields],
    keep_source_attrs: bool = True,
    diagnostics: bool = False,
) -> Tuple[QgsFields, List[str]]:
    """Build output QgsFields: optional source fields + collision-safe plugin fields.

    Splitting one polygon into N parts duplicates source attribute values across
    all N output features, so field constraints (such as UNIQUE) are cleared on
    copied fields and a source GeoPackage primary key named ``fid`` is renamed
    to ``src_fid`` so saving to a GeoPackage never hits a UNIQUE FID violation.
    """
    fields = QgsFields()
    existing = set()
    if keep_source_attrs and source_fields is not None:
        src_names_lower = {f.name().lower() for f in source_fields}
        for f in source_fields:
            nf = QgsField(f)
            nf.setConstraints(QgsFieldConstraints())
            if nf.name().lower() == "fid":
                cand = "src_fid"
                suffix = 1
                while cand.lower() in existing or cand.lower() in src_names_lower:
                    cand = f"src_fid_{suffix}"
                    suffix += 1
                nf.setName(cand)
            fields.append(nf)
            existing.add(nf.name().lower())

    added: List[str] = []
    specs = BASIC_FIELDS + (DIAGNOSTIC_FIELDS if diagnostics else ())
    for base_name, ftype in specs:
        name = base_name
        suffix = 1
        while name.lower() in existing:
            name = f"{base_name[:8]}_{suffix}"
            suffix += 1
        existing.add(name.lower())
        fields.append(QgsField(name, ftype))
        added.append(name)
    return fields, added


def output_attributes(part: OutputPart, keep_source_attrs: bool, diagnostics: bool) -> list:
    """Attribute list matching :func:`build_output_fields` for one output part."""
    attrs = list(part.source_attributes) if keep_source_attrs else []
    attrs += [part.part_id, round(part.area_m2, 4)]
    if diagnostics:
        attrs += [
            part.source_fid,
            part.zone_index,
            round(part.target_m2, 4),
            round(part.error_pct, 5),
            round(part.angle_deg, 2),
            round(part.compactness_pp, 4),
        ]
    return attrs


# ---------------------------------------------------------------------------
# CRS helpers
# ---------------------------------------------------------------------------


def crs_metres_per_unit(crs: QgsCoordinateReferenceSystem) -> Tuple[bool, float]:
    """Return ``(is_geographic, metres_per_linear_unit)`` for a QGIS CRS."""
    if crs is None or not crs.isValid():
        return (False, 1.0)
    unit = crs.mapUnits()
    if crs.isGeographic() or unit == DIST_DEGREES:
        return (True, 1.0)
    if unit == DIST_UNKNOWN:
        return (False, 1.0)
    factor = QgsUnitTypes.fromUnitToUnitFactor(unit, DIST_METERS)
    if not math.isfinite(factor) or factor <= 0.0:
        return (False, 1.0)
    return (False, float(factor))


def _distance_area(crs: QgsCoordinateReferenceSystem, ctx: QgsCoordinateTransformContext) -> QgsDistanceArea:
    da = QgsDistanceArea()
    da.setSourceCrs(crs, ctx)
    ell = crs.ellipsoidAcronym() if crs is not None and crs.isValid() else ""
    if not ell or not da.setEllipsoid(ell):
        da.setEllipsoid("EPSG:7030")  # WGS 84
    return da


def describe_crs(crs: QgsCoordinateReferenceSystem) -> str:
    """Short human-readable description used by the dialog."""
    if crs is None or not crs.isValid():
        return "No CRS (units assumed metres)"
    tag = crs.authid() or "Custom CRS"
    if crs.isGeographic():
        return f"{tag} (geographic, local equal-area frame)"
    return f"{tag} (projected)"


# ---------------------------------------------------------------------------
# Geometry conversion
# ---------------------------------------------------------------------------


def _polygon_parts(work: QgsGeometry) -> list:
    """Return polygon parts (lists of QgsPointXY rings) from any geometry type."""
    if QgsWkbTypes.isCurvedType(work.wkbType()):
        work = QgsGeometry(work.constGet().segmentize())
    if work.type() == GEOM_POLYGON:
        if work.isMultipart():
            return list(work.asMultiPolygon())
        p = work.asPolygon()
        return [p] if p else []
    # GeometryCollection (typically returned by makeValid): keep polygonal members only
    if QgsWkbTypes.flatType(work.wkbType()) == WKB_GEOMETRY_COLLECTION:
        out = []
        for part in work.asGeometryCollection():
            if part is None or part.isEmpty():
                continue
            out.extend(_polygon_parts(part))
        return out
    return []


def _qgs_to_polygons(geom: QgsGeometry) -> List[Polygon]:
    """Extract normalized planar polygons (open rings) from a QgsGeometry."""
    if geom is None or geom.isNull() or geom.isEmpty():
        return []
    work = QgsGeometry(geom)
    if not work.isGeosValid():
        repaired = work.makeValid()
        if repaired is not None and not repaired.isEmpty():
            work = repaired

    out: List[Polygon] = []
    for qpoly in _polygon_parts(work):
        rings: List[Ring] = []
        for qring in qpoly:
            pts: Ring = [(float(pt.x()), float(pt.y())) for pt in qring]
            if len(pts) > 1 and pts[0] == pts[-1]:
                pts.pop()
            if len(pts) >= 3:
                rings.append(pts)
        norm = normalize(rings)
        if norm:
            out.append(norm)
    return out


def _polygons_to_qgs(polys: Sequence[Polygon]) -> QgsGeometry:
    """Convert open-ring Polygons into a MultiPolygon QgsGeometry."""
    q_polys = []
    for poly in polys:
        q_rings = []
        for r in poly:
            if len(r) < 3:
                continue
            pts = [QgsPointXY(x, y) for x, y in r]
            pts.append(QgsPointXY(r[0][0], r[0][1]))
            q_rings.append(pts)
        if q_rings:
            q_polys.append(q_rings)
    if not q_polys:
        return QgsGeometry()
    return QgsGeometry.fromMultiPolygonXY(q_polys)


def _transform_poly(poly: Polygon, fn: Callable[[float, float], Point]) -> Polygon:
    return [[fn(x, y) for x, y in r] for r in poly]


# ---------------------------------------------------------------------------
# Working frames
# ---------------------------------------------------------------------------


@dataclass
class _Frame:
    kind: str                                   # "native" | "geodetic"
    area_to_m2: float                           # m^2 per working-unit^2
    fwd: Optional[Callable[[float, float], Point]] = None
    inv: Optional[Callable[[float, float], Point]] = None
    notes: List[str] = field(default_factory=list)


def _geodetic_frame(poly: Polygon, crs: QgsCoordinateReferenceSystem, ctx: QgsCoordinateTransformContext) -> _Frame:
    src_is_wgs84 = crs.isValid() and crs.authid().upper() == "EPSG:4326"
    xform = None if src_is_wgs84 else QgsCoordinateTransform(crs, _WGS84, ctx)
    if xform is not None and not xform.isValid():
        if crs.isGeographic():
            xform = None
        else:
            raise ValueError(f"Cannot transform CRS {crs.authid() or '(custom)'} to WGS 84.")

    def to_ll(x: float, y: float) -> Point:
        if xform is None:
            return (x, y)
        p = xform.transform(QgsPointXY(x, y))
        return (p.x(), p.y())

    ll = [to_ll(x, y) for x, y in poly[0]]
    ref = ll[0][0]
    lons = [ref + ((lon - ref + 180.0) % 360.0 - 180.0) for lon, _ in ll]
    lats = [lat for _, lat in ll]
    lon0 = 0.5 * (min(lons) + max(lons))
    lat0 = 0.5 * (min(lats) + max(lats))
    wrap = all(-180.0 <= x <= 180.0 for x, _ in poly[0]) if src_is_wgs84 else True
    laea = LocalEqualAreaFrame(lon0, lat0, wrap_output=wrap)

    def fwd(x: float, y: float) -> Point:
        lon, lat = to_ll(x, y)
        return laea.fwd(lon, lat)

    def inv(ex: float, ny: float) -> Point:
        lon, lat = laea.inv(ex, ny)
        if xform is None:
            return (lon, lat)
        p = xform.transform(QgsPointXY(lon, lat), TRANSFORM_REVERSE)
        return (p.x(), p.y())

    return _Frame(kind="geodetic", area_to_m2=1.0, fwd=fwd, inv=inv)


def _square(cx: float, cy: float, s: float) -> QgsGeometry:
    h = 0.5 * s
    ring = [QgsPointXY(cx - h, cy - h), QgsPointXY(cx + h, cy - h), QgsPointXY(cx + h, cy + h),
            QgsPointXY(cx - h, cy + h), QgsPointXY(cx - h, cy - h)]
    return QgsGeometry.fromPolygonXY([ring])


def _make_frame(poly: Polygon, crs: QgsCoordinateReferenceSystem, ctx: QgsCoordinateTransformContext) -> _Frame:
    """Choose the working frame for one polygon (see module docstring)."""
    if crs is None or not crs.isValid():
        return _Frame(kind="native", area_to_m2=1.0,
                      notes=["layer has no valid CRS; map units were assumed to be metres."])

    is_geo, m_per_unit = crs_metres_per_unit(crs)
    if is_geo or crs.mapUnits() == DIST_UNKNOWN:
        return _geodetic_frame(poly, crs, ctx)

    planar = poly_area(poly)
    try:
        da = _distance_area(crs, ctx)
        x0, y0, x1, y1 = bbox(poly)
        s = max(x1 - x0, y1 - y0) * 0.01
        ratios = []
        if s > 0.0:
            for cx, cy in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (0.5 * (x0 + x1), 0.5 * (y0 + y1))):
                raw = da.measureArea(_square(cx, cy, s))
                a_e = da.convertAreaMeasurement(raw, AREA_SQ_METERS)
                if math.isfinite(a_e) and a_e > 0.0:
                    ratios.append(a_e / (s * s))
        if len(ratios) >= 2:
            mean = sum(ratios) / len(ratios)
            if (max(ratios) - min(ratios)) / mean > SCALE_SPREAD_LIMIT:
                return _geodetic_frame(poly, crs, ctx)
        raw_ell = da.measureArea(_polygons_to_qgs([poly]))
        a_ell = da.convertAreaMeasurement(raw_ell, AREA_SQ_METERS)
        if math.isfinite(a_ell) and a_ell > 0.0 and planar > 0.0:
            return _Frame(kind="native", area_to_m2=a_ell / planar)
    except Exception:  # noqa: BLE001 - fall back to nominal unit scale
        log_message(f"Ellipsoidal area unavailable, using nominal units:\n{traceback.format_exc()}")
    return _Frame(kind="native", area_to_m2=m_per_unit * m_per_unit)


def measure_feature_area_m2(
    geom: QgsGeometry,
    crs: QgsCoordinateReferenceSystem,
    transform_context: Optional[QgsCoordinateTransformContext] = None,
) -> float:
    """True ellipsoidal ground area (m^2) of a geometry in any CRS."""
    if geom is None or geom.isNull() or geom.isEmpty():
        return 0.0
    if crs is None or not crs.isValid():
        return float(geom.area())
    da = _distance_area(crs, transform_context or QgsCoordinateTransformContext())
    try:
        val = float(da.convertAreaMeasurement(da.measureArea(geom), AREA_SQ_METERS))
    except Exception:  # noqa: BLE001
        val = float("nan")
    if math.isfinite(val):
        return val
    _, m = crs_metres_per_unit(crs)
    return float(geom.area()) * m * m


# ---------------------------------------------------------------------------
# Division
# ---------------------------------------------------------------------------


def divide_feature(
    feature: QgsFeature,
    crs: QgsCoordinateReferenceSystem,
    options: DivideOptions,
    target_area_unit: str = "ha",
    overlap_metres: float = 0.0,
    cancelled: Optional[Callable[[], bool]] = None,
    transform_context: Optional[QgsCoordinateTransformContext] = None,
) -> Tuple[List[OutputPart], float, int, int, List[str]]:
    """Divide a single QgsFeature into equal-area OutputPart objects.

    Returns ``(parts, input_area_m2, zones, slivers, warnings)``. ``options.target_area``
    is interpreted in ``target_area_unit`` when ``options.mode == "area"``.
    """
    ctx = transform_context or QgsCoordinateTransformContext()
    warnings: List[str] = []
    fid = feature.id()
    geom = feature.geometry()
    if geom is None or geom.isNull() or geom.isEmpty():
        warnings.append(f"Feature {fid}: skipped empty geometry.")
        return ([], 0.0, 0, 0, warnings)

    if geom.type() != GEOM_POLYGON:
        warnings.append(f"Feature {fid}: skipped non-polygon geometry.")
        return ([], 0.0, 0, 0, warnings)

    if not geom.isGeosValid():
        warnings.append(f"Feature {fid}: repaired invalid input geometry before dividing.")

    polys_src = _qgs_to_polygons(geom)
    if not polys_src:
        warnings.append(f"Feature {fid}: no valid polygon rings found.")
        return ([], 0.0, 0, 0, warnings)

    work_items: List[Tuple[Polygon, Polygon, _Frame, float]] = []
    for p in polys_src:
        frame = _make_frame(p, crs, ctx)
        for note in frame.notes:
            if not any(note in w for w in warnings):
                warnings.append(f"Feature {fid}: {note}")
        p_work = normalize(_transform_poly(p, frame.fwd)) if frame.fwd is not None else p
        if p_work:
            work_items.append((p, p_work, frame, poly_area(p_work)))
    if not work_items:
        return ([], 0.0, 0, 0, warnings)

    target_m2 = to_square_metres(options.target_area, target_area_unit) if options.mode == "area" else 0.0

    # Allocate part counts across disconnected MultiPolygon islands in count mode
    island_counts: Optional[List[int]] = None
    if options.mode == "count" and len(work_items) > 1:
        areas_m2 = [item[3] * item[2].area_to_m2 for item in work_items]
        if options.parts >= len(work_items):
            island_counts = _share_out(areas_m2, options.parts, 1)
        else:
            warnings.append(
                f"Feature {fid}: MultiPolygon has {len(work_items)} disconnected islands "
                f"(more than requested {options.parts} parts); keeping each island intact."
            )
            island_counts = [1] * len(work_items)

    out_parts: List[OutputPart] = []
    total_in_m2 = 0.0
    zones_total = 0
    slivers_total = 0
    part_counter = 0
    src_attrs = list(feature.attributes())
    src_fid = int(fid)

    for idx, (p_src, p_work, frame, area_w) in enumerate(work_items):
        k = frame.area_to_m2
        total_in_m2 += area_w * k
        overlap_work = max(0.0, float(overlap_metres)) / math.sqrt(k)
        if options.mode == "count":
            n_this = island_counts[idx] if island_counts is not None else options.parts
            run_opts = replace(options, mode="count", parts=n_this, overlap=overlap_work)
        else:
            run_opts = replace(options, mode="area", target_area=target_m2 / k, overlap=overlap_work)

        res: PartitionResult = partition_polygon(p_work, run_opts, cancelled=cancelled)
        zones_total += res.zones_count
        slivers_total += res.slivers
        for w in res.warnings:
            warnings.append(f"Feature {fid}: {w}")

        polys_per_piece = [pr.polys for pr in res.pieces]
        if frame.inv is not None:
            polys_per_piece = [[_transform_poly(pl, frame.inv) for pl in group] for group in polys_per_piece]
            # Snap back onto the exact source vertices / shared vertices
            x0, y0, x1, y1 = bbox(p_src)
            span = max(x1 - x0, y1 - y0, 1e-12)
            tol = max(span * 1e-9, max(abs(x0), abs(y0), abs(x1), abs(y1)) * 4e-15)
            flat = [pl for group in polys_per_piece for pl in group]
            snapped = snap_vertices(flat, [pt for r in p_src for pt in r], tol)
            if len(snapped) == len(flat):
                regrouped, pos = [], 0
                for group in polys_per_piece:
                    regrouped.append(snapped[pos:pos + len(group)])
                    pos += len(group)
                polys_per_piece = regrouped

        for pr, polys_out in zip(res.pieces, polys_per_piece):
            part_counter += 1
            out_parts.append(
                OutputPart(
                    source_fid=src_fid,
                    source_attributes=src_attrs,
                    geometry=_polygons_to_qgs(polys_out),
                    part_id=part_counter,
                    zone_index=pr.zone_index + 1,
                    area_m2=pr.area * k,
                    target_m2=pr.target_area * k,
                    error_pct=pr.area_error_pct,
                    angle_deg=pr.angle_deg,
                    compactness_pp=pr.compactness_pp,
                )
            )

    return (out_parts, total_in_m2, zones_total, slivers_total, warnings)


def divide_features(
    features: Sequence[QgsFeature],
    crs: QgsCoordinateReferenceSystem,
    options: DivideOptions,
    target_area_unit: str = "ha",
    overlap_metres: float = 0.0,
    cancelled: Optional[Callable[[], bool]] = None,
    progress: Optional[Callable[[float], None]] = None,
    transform_context: Optional[QgsCoordinateTransformContext] = None,
) -> BatchSummary:
    """Divide a batch of QgsFeatures; a failing feature is reported and skipped."""
    feat_list = list(features)
    all_parts: List[OutputPart] = []
    all_warnings: List[str] = []
    total_in_m2 = 0.0
    zones_total = 0
    slivers_total = 0
    failed = 0
    n_total = max(1, len(feat_list))

    for i, feat in enumerate(feat_list):
        if cancelled is not None and cancelled():
            raise CancelledError("Operation cancelled by user.")
        try:
            parts, in_m2, z_cnt, sliv, warns = divide_feature(
                feat,
                crs,
                options,
                target_area_unit=target_area_unit,
                overlap_metres=overlap_metres,
                cancelled=cancelled,
                transform_context=transform_context,
            )
        except CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad feature must not sink the batch
            failed += 1
            all_warnings.append(f"Feature {feat.id()}: failed ({exc}); skipped.")
            log_message(f"Feature {feat.id()} failed:\n{traceback.format_exc()}")
        else:
            all_parts.extend(parts)
            all_warnings.extend(warns)
            total_in_m2 += in_m2
            zones_total += z_cnt
            slivers_total += sliv
        if progress is not None:
            progress(100.0 * (i + 1) / n_total)

    total_out_m2 = sum(p.area_m2 for p in all_parts)
    max_err = max((p.error_pct for p in all_parts), default=0.0)
    mean_err = (sum(p.error_pct for p in all_parts) / len(all_parts)) if all_parts else 0.0
    mean_pp = (sum(p.compactness_pp for p in all_parts) / len(all_parts)) if all_parts else 0.0

    return BatchSummary(
        parts=all_parts,
        input_features=len(feat_list),
        total_input_area_m2=total_in_m2,
        total_output_area_m2=total_out_m2,
        max_error_pct=max_err,
        mean_error_pct=mean_err,
        mean_compactness_pp=mean_pp,
        zones_total=zones_total,
        slivers=slivers_total,
        warnings=all_warnings,
        failed_features=failed,
    )
