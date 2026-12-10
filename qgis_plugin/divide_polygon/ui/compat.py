# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""Compatibility helpers for QGIS 3.22+ (Qt5) and QGIS 4.x (Qt6)."""

import os

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsFeatureSink,
    QgsMessageLog,
    QgsTask,
    QgsUnitTypes,
    QgsVectorFileWriter,
    QgsWkbTypes,
)
from qgis.PyQt.QtGui import QIcon

try:
    from qgis.PyQt.QtGui import QAction
except ImportError:  # Qt5
    from qgis.PyQt.QtWidgets import QAction

_PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def plugin_icon():
    """Return the plugin QIcon (prefers SVG for crisp scaling, falls back to PNG)."""
    for fname in ("icon.svg", "icon.png"):
        path = os.path.join(_PLUGIN_DIR, fname)
        if os.path.isfile(path):
            return QIcon(path)
    return QIcon()


def _qgis_enum(group_name, member_name, legacy_owner, legacy_name):
    group = getattr(Qgis, group_name, None)
    if group is not None and hasattr(group, member_name):
        return getattr(group, member_name)
    return getattr(legacy_owner, legacy_name)


def _scoped_enum(owner, enum_name, member_name, legacy_name=None):
    enum_cls = getattr(owner, enum_name, None)
    if enum_cls is not None and hasattr(enum_cls, member_name):
        return getattr(enum_cls, member_name)
    return getattr(owner, legacy_name or member_name)


GEOM_POLYGON = _qgis_enum("GeometryType", "Polygon", QgsWkbTypes, "PolygonGeometry")
WKB_MULTIPOLYGON = _qgis_enum("WkbType", "MultiPolygon", QgsWkbTypes, "MultiPolygon")
WKB_GEOMETRY_COLLECTION = _qgis_enum(
    "WkbType", "GeometryCollection", QgsWkbTypes, "GeometryCollection"
)

DIST_METERS = _qgis_enum("DistanceUnit", "Meters", QgsUnitTypes, "DistanceMeters")
DIST_DEGREES = _qgis_enum("DistanceUnit", "Degrees", QgsUnitTypes, "DistanceDegrees")
DIST_UNKNOWN = _qgis_enum("DistanceUnit", "Unknown", QgsUnitTypes, "DistanceUnknownUnit")
AREA_SQ_METERS = _qgis_enum("AreaUnit", "SquareMeters", QgsUnitTypes, "AreaSquareMeters")

TRANSFORM_REVERSE = _qgis_enum(
    "TransformDirection", "Reverse", QgsCoordinateTransform, "ReverseTransform"
)
MSG_WARNING = _qgis_enum("MessageLevel", "Warning", Qgis, "Warning")

TASK_CAN_CANCEL = _scoped_enum(QgsTask, "Flag", "CanCancel")
SINK_FAST_INSERT = _scoped_enum(QgsFeatureSink, "Flag", "FastInsert")
WRITER_NO_ERROR = _scoped_enum(QgsVectorFileWriter, "WriterError", "NoError")
WRITER_OVERWRITE_FILE = _scoped_enum(
    QgsVectorFileWriter, "ActionOnExistingFile", "CreateOrOverwriteFile"
)
WRITER_OVERWRITE_LAYER = _scoped_enum(
    QgsVectorFileWriter, "ActionOnExistingFile", "CreateOrOverwriteLayer"
)


try:
    from qgis.core import QgsPalLayerSettings, QgsSymbolLayer

    SYMBOL_PROP_ENABLED = _scoped_enum(QgsSymbolLayer, "Property", "LayerEnabled", "PropertyLayerEnabled")
    SYMBOL_PROP_FILL_COLOR = _scoped_enum(QgsSymbolLayer, "Property", "FillColor", "PropertyFillColor")
    SYMBOL_PROP_SECONDARY_COLOR = _scoped_enum(
        QgsSymbolLayer, "Property", "SecondaryColor", "PropertySecondaryColor"
    )
    SYMBOL_PROP_STROKE_COLOR = _scoped_enum(QgsSymbolLayer, "Property", "StrokeColor", "PropertyStrokeColor")
    SYMBOL_PROP_STROKE_WIDTH = _scoped_enum(QgsSymbolLayer, "Property", "StrokeWidth", "PropertyStrokeWidth")

    LABEL_PROP_SIZE = _scoped_enum(QgsPalLayerSettings, "Property", "Size")
    LABEL_PROP_SHOW = _scoped_enum(QgsPalLayerSettings, "Property", "Show")
    LABEL_OVER_POINT = _qgis_enum("LabelPlacement", "OverPoint", QgsPalLayerSettings, "OverPoint")
except (ImportError, AttributeError):  # pragma: no cover
    SYMBOL_PROP_ENABLED = SYMBOL_PROP_FILL_COLOR = SYMBOL_PROP_SECONDARY_COLOR = None
    SYMBOL_PROP_STROKE_COLOR = SYMBOL_PROP_STROKE_WIDTH = None


def log_message(text, level=None):
    """Write to the QGIS Log Messages panel under the plugin's own tab (thread-safe)."""
    QgsMessageLog.logMessage(str(text), "Divide Polygon", MSG_WARNING if level is None else level)


try:
    from qgis.core import QgsProcessingParameterDefinition

    PARAM_FLAG_ADVANCED = _scoped_enum(
        QgsProcessingParameterDefinition, "Flag", "FlagAdvanced"
    )
except (ImportError, AttributeError):  # pragma: no cover
    PARAM_FLAG_ADVANCED = None

try:
    from qgis.core import QgsMapLayerProxyModel

    POLYGON_LAYER_FILTER = getattr(
        QgsMapLayerProxyModel,
        "PolygonLayer",
        getattr(getattr(QgsMapLayerProxyModel, "Filter", object), "PolygonLayer", 0),
    )
except ImportError:  # pragma: no cover
    POLYGON_LAYER_FILTER = 0

# QgsField accepted QMetaType.Type starting in QGIS 3.38 (required in Qt6 / QGIS 4).
# Earlier QGIS 3.22-3.36 builds require QVariant types.
if getattr(Qgis, "QGIS_VERSION_INT", 0) >= 33800:
    from qgis.PyQt.QtCore import QMetaType

    QVARIANT_INT = QMetaType.Type.Int
    QVARIANT_LONGLONG = QMetaType.Type.LongLong
    QVARIANT_DOUBLE = QMetaType.Type.Double
    QVARIANT_STRING = QMetaType.Type.QString
else:
    try:
        from qgis.PyQt.QtCore import QVariant

        QVARIANT_INT = QVariant.Int
        QVARIANT_LONGLONG = QVariant.LongLong
        QVARIANT_DOUBLE = QVariant.Double
        QVARIANT_STRING = QVariant.String
    except (ImportError, AttributeError):
        from qgis.PyQt.QtCore import QMetaType

        QVARIANT_INT = QMetaType.Type.Int
        QVARIANT_LONGLONG = QMetaType.Type.LongLong
        QVARIANT_DOUBLE = QMetaType.Type.Double
        QVARIANT_STRING = QMetaType.Type.QString

try:
    from qgis.core import QgsProcessingParameterNumber

    PROC_TYPE_INT = _scoped_enum(QgsProcessingParameterNumber, "Type", "Integer")
    PROC_TYPE_DOUBLE = _scoped_enum(QgsProcessingParameterNumber, "Type", "Double")
except (ImportError, AttributeError):  # pragma: no cover
    PROC_TYPE_INT = 0
    PROC_TYPE_DOUBLE = 1

try:
    from qgis.core import QgsProcessing

    PROC_TYPE_POLYGON = [_scoped_enum(QgsProcessing, "SourceType", "TypeVectorPolygon")]
except (ImportError, AttributeError):  # pragma: no cover
    PROC_TYPE_POLYGON = []

__all__ = [
    "QAction",
    "plugin_icon",
    "GEOM_POLYGON",
    "WKB_MULTIPOLYGON",
    "WKB_GEOMETRY_COLLECTION",
    "DIST_METERS",
    "DIST_DEGREES",
    "DIST_UNKNOWN",
    "AREA_SQ_METERS",
    "TRANSFORM_REVERSE",
    "MSG_WARNING",
    "TASK_CAN_CANCEL",
    "SINK_FAST_INSERT",
    "WRITER_NO_ERROR",
    "WRITER_OVERWRITE_FILE",
    "WRITER_OVERWRITE_LAYER",
    "log_message",
    "SYMBOL_PROP_ENABLED",
    "SYMBOL_PROP_FILL_COLOR",
    "SYMBOL_PROP_SECONDARY_COLOR",
    "SYMBOL_PROP_STROKE_COLOR",
    "SYMBOL_PROP_STROKE_WIDTH",
    "LABEL_PROP_SIZE",
    "LABEL_PROP_SHOW",
    "LABEL_OVER_POINT",
    "PARAM_FLAG_ADVANCED",
    "POLYGON_LAYER_FILTER",
    "QVARIANT_INT",
    "QVARIANT_LONGLONG",
    "QVARIANT_DOUBLE",
    "QVARIANT_STRING",
    "PROC_TYPE_INT",
    "PROC_TYPE_DOUBLE",
    "PROC_TYPE_POLYGON",
]
