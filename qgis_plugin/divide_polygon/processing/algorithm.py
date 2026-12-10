# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""QGIS Processing algorithm for Divide Polygon (Toolbox, Modeler, Batch, PyQGIS)."""

import traceback

from qgis.core import (
    QgsFeature,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingLayerPostProcessorInterface,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterFeatureSink,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterNumber,
)

from ..core.engine import CancelledError, DivideOptions
from ..core.qgis_adapter import build_output_fields, divide_feature, output_attributes
from ..core.styling import STYLE_NAME, apply_output_style
from ..core.units import AREA_UNIT_KEYS, AREA_UNIT_LABELS
from ..ui.compat import (
    PARAM_FLAG_ADVANCED,
    PROC_TYPE_DOUBLE,
    PROC_TYPE_INT,
    PROC_TYPE_POLYGON,
    SINK_FAST_INSERT,
    WKB_MULTIPOLYGON,
    log_message,
    plugin_icon,
)

_MODE_KEYS = ("count", "area")
_MODE_LABELS = ("Equal part count (N parts per polygon)", "Target area per part")

_SIZE_RULE_KEYS = ("target", "max", "min")
_SIZE_RULE_LABELS = (
    "Target (closest equal-area count)",
    "Maximum (every part <= target area)",
    "Minimum (every part >= target area)",
)

_LAYOUT_KEYS = ("grid", "strips")
_LAYOUT_LABELS = (
    "2D Compact Grid (square-ish equal-area blocks)",
    "1D Parallel Strips (equal-area parallel slices)",
)


class _OutputStylePostProcessor(QgsProcessingLayerPostProcessorInterface):
    """Applies the built-in output style once QGIS has loaded the output layer."""

    # QGIS takes ownership of the C++ object; this Python reference keeps the
    # Python half alive until QGIS calls postProcessLayer().
    _instance = None

    def __init__(self, part_field, area_field):
        super().__init__()
        self.part_field = part_field
        self.area_field = area_field

    def postProcessLayer(self, layer, context, feedback):
        if not apply_output_style(layer, self.part_field, self.area_field) and feedback is not None:
            feedback.pushInfo(f"{STYLE_NAME} style was not applied; QGIS default style kept.")

    @classmethod
    def create(cls, part_field, area_field):
        cls._instance = cls(part_field, area_field)
        return cls._instance


class DividePolygonsAlgorithm(QgsProcessingAlgorithm):
    """Divide polygons into equal-area compact 2D blocks or 1D parallel strips."""

    INPUT = "INPUT"
    MODE = "MODE"
    PARTS = "PARTS"
    TARGET_AREA = "TARGET_AREA"
    AREA_UNIT = "AREA_UNIT"
    SIZE_RULE = "SIZE_RULE"
    LAYOUT = "LAYOUT"
    AUTO_ANGLE = "AUTO_ANGLE"
    ANGLE_DEG = "ANGLE_DEG"
    CONCAVE_ZONES = "CONCAVE_ZONES"
    EXACT_ZONES = "EXACT_ZONES"
    ALIGN_CUTS = "ALIGN_CUTS"
    OVERLAP_M = "OVERLAP_M"
    KEEP_ATTRS = "KEEP_ATTRS"
    INCLUDE_DIAGNOSTICS = "INCLUDE_DIAGNOSTICS"
    APPLY_STYLE = "APPLY_STYLE"
    OUTPUT = "OUTPUT"

    def createInstance(self):
        return DividePolygonsAlgorithm()

    def name(self):
        return "divide_polygons"

    def displayName(self):
        return "Divide Polygons"

    def group(self):
        return ""

    def groupId(self):
        return ""

    def icon(self):
        ic = plugin_icon()
        return ic if not ic.isNull() else super().icon()

    def shortHelpString(self):
        return (
            "<p>Divides polygon features into <b>equal-area compact 2D blocks</b> or "
            "<b>1D parallel strips</b> using an analytical Green's-theorem partitioning engine.</p>"
            "<h3>Highlights</h3>"
            "<ul>"
            "<li><b>Auto-optimal cut orientation:</b> Aligns cuts to each polygon's "
            "dominant geometry (rotating calipers + fine angle refinement) for high compactness.</li>"
            "<li><b>Concave &amp; hole-safe:</b> Preserves interior holes and optionally decomposes "
            "bent corridors (L-, U-, and dog-leg shapes) at reflex bends with exact-area chord balancing.</li>"
            "<li><b>True ground areas in any CRS:</b> Works directly on projected layers (including "
            "Web Mercator / EPSG:3857) and geographic degree layers (WGS 84, ETRS89, NAD83, etc.) "
            "via ellipsoidal area scaling and local Lambert Azimuthal Equal-Area frames.</li>"
            "</ul>"
            "<h3>Output attributes</h3>"
            "<p>Preserves source attributes (optional) and always adds <code>pd_part</code> "
            "(1-based part number) and <code>pd_area_m2</code> (ground area in m²). "
            "Enable <b>Add diagnostic fields</b> under Advanced Parameters to also append "
            "<code>pd_src_fid</code>, <code>pd_zone</code>, <code>pd_targ_m2</code>, "
            "<code>pd_err_pct</code> (deviation from ideal equal share A/N), "
            "<code>pd_angle</code>, and <code>pd_compact</code> (Polsby-Popper).</p>"
            "<h3>Output style</h3>"
            f"<p>The loaded output is drawn with the <b>{STYLE_NAME}</b> style: unfilled cells "
            "with a coloured ribbon along each part's inside edge, cased cut lines, part-number "
            "labels, and corner nodes when zoomed in. Detail is reduced automatically as cells get "
            "small on screen. Turn it off under Advanced Parameters to keep the QGIS default.</p>"
        )

    def _add_advanced(self, param):
        if PARAM_FLAG_ADVANCED is not None:
            param.setFlags(param.flags() | PARAM_FLAG_ADVANCED)
        self.addParameter(param)

    def initAlgorithm(self, config=None):
        # --- Basic parameters ---
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.INPUT,
                "Input polygon layer",
                PROC_TYPE_POLYGON,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.MODE,
                "Division mode",
                options=list(_MODE_LABELS),
                defaultValue=0,
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.PARTS,
                "Number of equal parts (Equal part count mode)",
                type=PROC_TYPE_INT,
                defaultValue=4,
                minValue=1,
                maxValue=10000,
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.TARGET_AREA,
                "Target area per part (Target area mode)",
                type=PROC_TYPE_DOUBLE,
                defaultValue=10.0,
                minValue=1e-6,
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.AREA_UNIT,
                "Target area unit",
                options=list(AREA_UNIT_LABELS),
                defaultValue=1,  # Hectares (ha)
            )
        )
        self.addParameter(
            QgsProcessingParameterEnum(
                self.LAYOUT,
                "Partition layout",
                options=list(_LAYOUT_LABELS),
                defaultValue=0,
            )
        )

        # --- Advanced parameters (collapsed by default in QGIS Processing) ---
        self._add_advanced(
            QgsProcessingParameterEnum(
                self.SIZE_RULE,
                "Target area sizing rule",
                options=list(_SIZE_RULE_LABELS),
                defaultValue=0,
            )
        )
        self._add_advanced(
            QgsProcessingParameterBoolean(
                self.AUTO_ANGLE,
                "Auto-optimize cut orientation",
                defaultValue=True,
            )
        )
        self._add_advanced(
            QgsProcessingParameterNumber(
                self.ANGLE_DEG,
                "Fixed cut angle in degrees (when Auto-optimize is disabled)",
                type=PROC_TYPE_DOUBLE,
                defaultValue=0.0,
                minValue=0.0,
                maxValue=180.0,
            )
        )
        self._add_advanced(
            QgsProcessingParameterBoolean(
                self.CONCAVE_ZONES,
                "Decompose bent concave corridors into orientation zones (2D Grid + Auto)",
                defaultValue=True,
            )
        )
        self._add_advanced(
            QgsProcessingParameterBoolean(
                self.EXACT_ZONES,
                "Balance zone bend cuts for exact equal area",
                defaultValue=True,
            )
        )
        self._add_advanced(
            QgsProcessingParameterBoolean(
                self.ALIGN_CUTS,
                "Align staggered grid T-junctions into 4-way crossings (2D Grid)",
                defaultValue=False,
            )
        )
        self._add_advanced(
            QgsProcessingParameterNumber(
                self.OVERLAP_M,
                "Optional block overlap in metres (0 = exact topological partition)",
                type=PROC_TYPE_DOUBLE,
                defaultValue=0.0,
                minValue=0.0,
            )
        )
        self._add_advanced(
            QgsProcessingParameterBoolean(
                self.KEEP_ATTRS,
                "Preserve source layer attributes",
                defaultValue=True,
            )
        )
        self._add_advanced(
            QgsProcessingParameterBoolean(
                self.INCLUDE_DIAGNOSTICS,
                "Add diagnostic fields (pd_src_fid, pd_zone, pd_targ_m2, pd_err_pct, pd_angle, pd_compact)",
                defaultValue=False,
            )
        )

        self._add_advanced(
            QgsProcessingParameterBoolean(
                self.APPLY_STYLE,
                f"Style the loaded output layer ({STYLE_NAME}: unfilled, coloured part edges + labels)",
                defaultValue=True,
            )
        )

        self.addParameter(
            QgsProcessingParameterFeatureSink(
                self.OUTPUT,
                "Divided polygons",
            )
        )

    def processAlgorithm(self, parameters, context, feedback):
        source = self.parameterAsSource(parameters, self.INPUT, context)
        if source is None:
            raise QgsProcessingException("Invalid input polygon layer.")

        mode = _MODE_KEYS[self.parameterAsEnum(parameters, self.MODE, context)]
        parts = self.parameterAsInt(parameters, self.PARTS, context)
        target_area = self.parameterAsDouble(parameters, self.TARGET_AREA, context)
        area_unit = AREA_UNIT_KEYS[self.parameterAsEnum(parameters, self.AREA_UNIT, context)]
        size_rule = _SIZE_RULE_KEYS[self.parameterAsEnum(parameters, self.SIZE_RULE, context)]
        layout = _LAYOUT_KEYS[self.parameterAsEnum(parameters, self.LAYOUT, context)]
        auto_angle = self.parameterAsBool(parameters, self.AUTO_ANGLE, context)
        angle_deg = self.parameterAsDouble(parameters, self.ANGLE_DEG, context)
        concave_zones = self.parameterAsBool(parameters, self.CONCAVE_ZONES, context)
        exact_zones = self.parameterAsBool(parameters, self.EXACT_ZONES, context)
        align_cuts = self.parameterAsBool(parameters, self.ALIGN_CUTS, context)
        overlap_m = self.parameterAsDouble(parameters, self.OVERLAP_M, context)
        keep_attrs = self.parameterAsBool(parameters, self.KEEP_ATTRS, context)
        diagnostics = self.parameterAsBool(parameters, self.INCLUDE_DIAGNOSTICS, context)
        apply_style = self.parameterAsBool(parameters, self.APPLY_STYLE, context)

        options = DivideOptions(
            mode=mode,
            parts=parts,
            target_area=target_area,
            size_rule=size_rule,
            layout=layout,
            angle_deg=None if auto_angle else angle_deg,
            zones=concave_zones,
            exact_zones=exact_zones,
            align_cuts=align_cuts,
            overlap=0.0,
        )

        out_fields, added_fields = build_output_fields(
            source.fields(),
            keep_source_attrs=keep_attrs,
            diagnostics=diagnostics,
        )
        sink, dest_id = self.parameterAsSink(
            parameters,
            self.OUTPUT,
            context,
            out_fields,
            WKB_MULTIPOLYGON,
            source.sourceCrs(),
        )
        if sink is None:
            raise QgsProcessingException("Could not create output sink.")

        if apply_style and context.willLoadLayerOnCompletion(dest_id):
            # added_fields starts with the (collision-safe) pd_part, pd_area_m2 names
            details = context.layerToLoadOnCompletionDetails(dest_id)
            details.setPostProcessor(_OutputStylePostProcessor.create(added_fields[0], added_fields[1]))

        total = source.featureCount()
        step_scale = 100.0 / total if total > 0 else 0.0
        crs = source.sourceCrs()
        transform_ctx = context.transformContext()
        out_count = 0
        failed_count = 0

        for idx, feat in enumerate(source.getFeatures()):
            if feedback.isCanceled():
                break
            try:
                out_parts, _, _, _, warns = divide_feature(
                    feat,
                    crs,
                    options,
                    target_area_unit=area_unit,
                    overlap_metres=overlap_m,
                    cancelled=feedback.isCanceled,
                    transform_context=transform_ctx,
                )
            except CancelledError:
                break
            except Exception as exc:  # noqa: BLE001 - continue remaining features
                failed_count += 1
                msg = f"Feature {feat.id()}: failed ({exc}); skipped."
                feedback.reportError(msg)
                log_message(f"{msg}\n{traceback.format_exc()}")
                if step_scale > 0.0:
                    feedback.setProgress((idx + 1) * step_scale)
                continue

            for w in warns:
                feedback.pushWarning(w)

            for part in out_parts:
                out_feat = QgsFeature(out_fields)
                out_feat.setGeometry(part.geometry)
                out_feat.setAttributes(output_attributes(part, keep_attrs, diagnostics))
                sink.addFeature(out_feat, SINK_FAST_INSERT)
                out_count += 1

            if step_scale > 0.0:
                feedback.setProgress((idx + 1) * step_scale)

        if failed_count:
            feedback.pushWarning(
                f"Skipped {failed_count} feature(s) that could not be divided; see log for details."
            )
        feedback.pushInfo(f"Created {out_count} divided polygon feature(s).")
        return {self.OUTPUT: dest_id}
