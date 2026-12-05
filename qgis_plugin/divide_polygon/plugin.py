# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""Main QGIS plugin class registering the Plugins toolbar icon, Vector menu, and Processing provider."""

import contextlib

from qgis.core import QgsApplication

from .core import APP_NAME
from .processing.provider import DividePolygonProvider
from .ui.compat import QAction, plugin_icon


class DividePolygonPlugin:
    """QGIS plugin controller for Divide Polygon."""

    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.dialog = None
        self.provider = None

    def initProcessing(self):
        self.provider = DividePolygonProvider()
        QgsApplication.processingRegistry().addProvider(self.provider)

    def initGui(self):
        self.initProcessing()

        self.action = QAction(plugin_icon(), APP_NAME, self.iface.mainWindow())
        self.action.setToolTip(
            f"{APP_NAME} — Divide polygons into equal-area 2D blocks or parallel strips"
        )
        self.action.setStatusTip(
            "Divide polygons into equal-area compact 2D grids or 1D parallel strips "
            "with auto-orientation, hole & concave bend support, and native WGS 84."
        )
        self.action.triggered.connect(self.run)

        # Plugins toolbar is visible by default in the upper QGIS toolbar region
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToVectorMenu(APP_NAME, self.action)

    def unload(self):
        if self.dialog is not None:
            with contextlib.suppress(RuntimeError):
                self.dialog.cancel_and_cleanup(release_external=True)
                self.dialog.close()
                self.dialog.deleteLater()
            self.dialog = None

        if self.action is not None:
            self.iface.removeToolBarIcon(self.action)
            self.iface.removePluginVectorMenu(APP_NAME, self.action)
            with contextlib.suppress(RuntimeError):
                self.action.deleteLater()
            self.action = None

        if self.provider is not None:
            QgsApplication.processingRegistry().removeProvider(self.provider)
            self.provider = None

    def run(self):
        from .ui.dialog import DividePolygonDialog

        if self.dialog is None:
            self.dialog = DividePolygonDialog(self.iface, parent=self.iface.mainWindow())
        if self.dialog.isMinimized():
            self.dialog.showNormal()
        else:
            self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
