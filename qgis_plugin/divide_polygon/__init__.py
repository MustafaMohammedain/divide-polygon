# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""QGIS plugin entry point for Divide Polygon."""


def classFactory(iface):
    """Instantiate the QGIS plugin."""
    from .plugin import DividePolygonPlugin

    return DividePolygonPlugin(iface)
