# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""Built-in "Edge Tint" cartographic style for Divide Polygon output layers.

An unfilled style modelled on the coloured boundary ribbons of hand-tinted
cadastral and atlas maps. Every part keeps its identity without hiding the
imagery or basemap underneath.

Symbol layers (bottom to top)
-----------------------------
1. **Edge wash** -- a soft band of the part colour fading to transparent about
   3.5 mm inside the boundary (shapeburst gradient). The interior stays clear.
2. **Edge ribbon** -- a solid band of the part colour drawn *inside* the polygon
   only, so the two parts on either side of a shared cut show their own colours
   side by side and never overprint each other.
3. **Casing** -- a translucent white line under the cut line, so the cut stays
   readable on both dark and bright imagery.
4. **Cut line** -- a fine dark line on the exact boundary.
5. **Corner nodes** -- small survey-style vertex dots, close-up views only.

Labels: ``pd_part`` in one neutral dark slate with a white halo, sized
7.5-11 pt. Colour carries identity, so the label colour stays constant.

Colour
------
A lightness-balanced qualitative palette: the first nine Tableau 10 colours
(as published in d3's ``schemeTableau10``), with the low-contrast grey left
out. Parts cycle through it by ``pd_part``, so consecutive parts always differ
and part *k* gets the same colour in every run.

Level of detail
---------------
The on-screen size of each part is worked out from its true ground area
(``pd_area_m2``) and ``@map_scale``, which works in any CRS. As cells shrink,
the style simplifies: first the nodes go, then the wash, then the labels. Very
small cells keep only the cased cut line, so a dense grid seen from far away
reads as a clean, single-tone mesh rather than rainbow noise. Where no map scale
is available (some third-party renderers), full detail is drawn.
"""

from typing import Optional

from qgis.core import (
    QgsExpression,
    QgsFillSymbol,
    QgsGeometryGeneratorSymbolLayer,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsProperty,
    QgsShapeburstFillSymbolLayer,
    QgsSimpleLineSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtGui import QColor, QFont

from ..ui.compat import (
    LABEL_OVER_POINT,
    LABEL_PROP_SHOW,
    LABEL_PROP_SIZE,
    SYMBOL_PROP_ENABLED,
    SYMBOL_PROP_FILL_COLOR,
    SYMBOL_PROP_SECONDARY_COLOR,
    SYMBOL_PROP_STROKE_COLOR,
    SYMBOL_PROP_STROKE_WIDTH,
    log_message,
)

STYLE_NAME = "Edge Tint"

# Tableau 10 (d3 schemeTableau10) minus its grey, as (r, g, b)
PALETTE = (
    (78, 121, 167),   # blue
    (242, 142, 44),   # orange
    (225, 87, 89),    # red
    (118, 183, 178),  # teal
    (89, 161, 79),    # green
    (237, 201, 73),   # yellow
    (175, 122, 161),  # purple
    (255, 157, 167),  # pink
    (156, 117, 95),   # brown
)

_LABEL_COLOR = QColor(30, 41, 59)        # slate-800
_CUT_COLOR = QColor(30, 41, 59, 230)
_CASING_COLOR = QColor(255, 255, 255, 95)
_NODE_FILL = "255,255,255,255"
_NODE_RING = "30,41,59,255"

WASH_ALPHA = 95
WASH_DEPTH_MM = 3.5

# Level-of-detail thresholds: on-screen cell size in millimetres
RIBBON_MIN_MM = 3.5
LABEL_MIN_MM = 7.0
WASH_MIN_MM = 10.0
NODES_MIN_MM = 18.0


def _rgba(color: QColor) -> str:
    return f"{color.red()},{color.green()},{color.blue()},{color.alpha()}"


def _palette_expr(part: str, alpha: Optional[int] = None) -> str:
    """Expression returning the palette colour of a part as an 'r,g,b[,a]' string."""
    suffix = f",{alpha}" if alpha is not None else ""
    items = ", ".join(f"'{r},{g},{b}{suffix}'" for r, g, b in PALETTE)
    return f"array_get(array({items}), ({part} - 1) % {len(PALETTE)})"


def _expressions(part_field: str, area_field: Optional[str]) -> dict:
    part = QgsExpression.quotedColumnRef(part_field)
    area = QgsExpression.quotedColumnRef(area_field) if area_field else "NULL"
    # Approximate on-screen side length of the part in mm ("large" without a map scale)
    side = f"coalesce(sqrt(coalesce({area}, $area)) / @map_scale * 1000, 1000)"
    return {
        "ribbon": _palette_expr(part),
        "wash": _palette_expr(part, WASH_ALPHA),
        "wash_end": _palette_expr(part, 0),
        # Full stroke width; only the inner half shows (draw inside polygon)
        "ribbon_width": f"min(1.8, max(0.6, {side} / 8))",
        "ribbon_on": f"{side} > {RIBBON_MIN_MM}",
        "wash_on": f"{side} > {WASH_MIN_MM}",
        "nodes_on": f"{side} > {NODES_MIN_MM}",
        "label_on": f"{side} > {LABEL_MIN_MM}",
        "label_size": f"min(11, max(7.5, {side} * 0.25))",
    }


def _dd(layer, key, expression: str) -> None:
    layer.setDataDefinedProperty(key, QgsProperty.fromExpression(expression))


def build_output_symbol(part_field: str = "pd_part", area_field: Optional[str] = "pd_area_m2") -> QgsFillSymbol:
    """Return the multi-layer "Edge Tint" fill symbol (no interior fill)."""
    ex = _expressions(part_field, area_field)
    first = QColor(*PALETTE[0])  # static fallback, e.g. for the legend patch
    wash_start = QColor(first)
    wash_start.setAlpha(WASH_ALPHA)
    wash_end = QColor(first)
    wash_end.setAlpha(0)

    # 1. Edge wash
    wash = QgsShapeburstFillSymbolLayer.create({
        "color": _rgba(wash_start),
        "color2": _rgba(wash_end),
        "color_type": "0",          # simple two-colour gradient
        "use_whole_shape": "0",
        "max_distance": str(WASH_DEPTH_MM),
        "distance_unit": "MM",
        "blur_radius": "0",
        "ignore_rings": "0",
    })
    _dd(wash, SYMBOL_PROP_FILL_COLOR, ex["wash"])
    _dd(wash, SYMBOL_PROP_SECONDARY_COLOR, ex["wash_end"])
    _dd(wash, SYMBOL_PROP_ENABLED, ex["wash_on"])

    # 2. Edge ribbon (inside the polygon only)
    ribbon = QgsSimpleLineSymbolLayer.create({
        "line_color": _rgba(first),
        "line_width": "1.4",
        "line_width_unit": "MM",
        "joinstyle": "miter",
        "capstyle": "square",
        "draw_inside_polygon": "1",
    })
    ribbon.setDrawInsidePolygon(True)
    _dd(ribbon, SYMBOL_PROP_STROKE_COLOR, ex["ribbon"])
    _dd(ribbon, SYMBOL_PROP_STROKE_WIDTH, ex["ribbon_width"])
    _dd(ribbon, SYMBOL_PROP_ENABLED, ex["ribbon_on"])

    # 3. Casing, 4. cut line
    casing = QgsSimpleLineSymbolLayer.create({
        "line_color": _rgba(_CASING_COLOR),
        "line_width": "0.55",
        "line_width_unit": "MM",
        "joinstyle": "miter",
        "capstyle": "square",
    })
    cut = QgsSimpleLineSymbolLayer.create({
        "line_color": _rgba(_CUT_COLOR),
        "line_width": "0.18",
        "line_width_unit": "MM",
        "joinstyle": "miter",
        "capstyle": "square",
    })

    # 5. Corner nodes. The zoom test sits in the generator expression because
    # geometry generator layers ignore the data-defined "enabled" property.
    nodes = QgsGeometryGeneratorSymbolLayer.create({
        "geometryModifier": f"if({ex['nodes_on']}, nodes_to_points($geometry, true), NULL)",
        "SymbolType": "Marker",
    })
    nodes.setSubSymbol(QgsMarkerSymbol.createSimple({
        "name": "circle",
        "color": _NODE_FILL,
        "outline_color": _NODE_RING,
        "outline_width": "0.25",
        "outline_width_unit": "MM",
        "size": "1.1",
        "size_unit": "MM",
    }))

    return QgsFillSymbol([wash, ribbon, casing, cut, nodes])


def build_output_labeling(
    part_field: str = "pd_part", area_field: Optional[str] = "pd_area_m2"
) -> QgsVectorLayerSimpleLabeling:
    """Return part-number labels: one neutral colour, white halo, zoom-aware size."""
    ex = _expressions(part_field, area_field)

    font = QFont()
    weights = QFont.Weight if hasattr(QFont, "Weight") else QFont  # Qt6 scoped / Qt5
    font.setWeight(weights.DemiBold)
    fmt = QgsTextFormat()
    fmt.setFont(font)
    fmt.setSize(9)
    fmt.setColor(_LABEL_COLOR)

    halo = QgsTextBufferSettings()
    halo.setEnabled(True)
    halo.setSize(0.7)
    halo.setColor(QColor(255, 255, 255))
    halo.setOpacity(0.85)
    fmt.setBuffer(halo)

    pal = QgsPalLayerSettings()
    pal.fieldName = part_field
    pal.isExpression = False
    pal.setFormat(fmt)
    pal.placement = LABEL_OVER_POINT
    pal.centroidInside = True
    try:  # skip labels that would spill outside their cell
        pal.fitInPolygonOnly = True
    except AttributeError:  # pragma: no cover - attribute removed in a future API
        log_message(f"{STYLE_NAME} style: fitInPolygonOnly unavailable; labels may overflow small cells.")

    props = pal.dataDefinedProperties()
    props.setProperty(LABEL_PROP_SIZE, QgsProperty.fromExpression(ex["label_size"]))
    props.setProperty(LABEL_PROP_SHOW, QgsProperty.fromExpression(ex["label_on"]))
    pal.setDataDefinedProperties(props)
    return QgsVectorLayerSimpleLabeling(pal)


def apply_output_style(
    layer: Optional[QgsVectorLayer],
    part_field: str = "pd_part",
    area_field: str = "pd_area_m2",
    labels: bool = True,
) -> bool:
    """Apply the "Edge Tint" style to a Divide Polygon output layer.

    Field names are passed in so the style still works when the output fields were
    renamed to avoid a clash with source attributes (e.g. ``pd_part_1``). Returns
    ``False`` and leaves the layer untouched if the layer or the part field is
    missing. A styling failure is logged, never raised.
    """
    if layer is None or not layer.isValid():
        return False
    try:
        names = set(layer.fields().names())
        if part_field not in names:
            log_message(f"{STYLE_NAME} style: field '{part_field}' not found; style not applied.")
            return False
        area = area_field if area_field in names else None  # fall back to $area
        layer.setRenderer(QgsSingleSymbolRenderer(build_output_symbol(part_field, area)))
        if labels:
            layer.setLabeling(build_output_labeling(part_field, area))
            layer.setLabelsEnabled(True)
        layer.triggerRepaint()
        return True
    except Exception as exc:  # noqa: BLE001 - styling must never break a run
        log_message(f"{STYLE_NAME} style could not be applied: {exc}")
        return False
