# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""Interactive Qt5/Qt6 dialog for Divide Polygon inside QGIS.

Layout
------
- **Basic tab**: input layer (loaded QGIS layer OR vector file from disk),
  division method (Equal parts N or Target area), layout (2D Grid or 1D Strips),
  and output destination (temporary layer or file).
- **Advanced tab**: cut orientation (auto or fixed angle), target-area sizing
  rule, concave bend zones & exact balancing, 4-way grid alignment, block
  overlap, and output attribute options (source attributes + optional
  diagnostic fields).
- **Bottom bar**: live summary readout, progress bar, map canvas preview via
  QgsRubberBand, background QgsTask execution with cancellation.
"""

import contextlib
import os
import time
import traceback

from qgis.core import (
    QgsApplication,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsFeature,
    QgsGeometry,
    QgsProject,
    QgsProviderRegistry,
    QgsTask,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgsMapLayerComboBox, QgsRubberBand
from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import APP_NAME, __version__
from ..core.engine import CancelledError, DivideOptions
from ..core.qgis_adapter import (
    BatchSummary,
    build_output_fields,
    describe_crs,
    divide_features,
    measure_feature_area_m2,
    output_attributes,
)
from ..core.styling import apply_output_style
from ..core.units import AREA_UNIT_KEYS, AREA_UNIT_LABELS, DEFAULT_AREA_UNIT, format_area
from .compat import (
    GEOM_POLYGON,
    POLYGON_LAYER_FILTER,
    TASK_CAN_CANCEL,
    WRITER_NO_ERROR,
    WRITER_OVERWRITE_FILE,
    WRITER_OVERWRITE_LAYER,
    log_message,
)

MAX_PREVIEW_PARTS = 1000
_INPUT_FILE_FILTER = (
    "Vector polygon files (*.gpkg *.shp *.geojson *.json *.kml *.gml *.fgb *.tab *.sqlite *.mif);;"
    "GeoPackage (*.gpkg);;ESRI Shapefile (*.shp);;GeoJSON (*.geojson *.json);;All files (*.*)"
)


class _DivideTask(QgsTask):
    """Background QGIS task executing analytical polygon partitioning."""

    taskDone = pyqtSignal(object, float, bool)
    taskFailed = pyqtSignal(str)
    progressUpdated = pyqtSignal(int)

    def __init__(self, features, crs, transform_context, options, area_unit, overlap_m, is_preview):
        super().__init__(
            f"{APP_NAME}: {'Preview' if is_preview else 'Divide polygons'}",
            TASK_CAN_CANCEL,
        )
        self._features = features
        self._crs = crs
        self._transform_context = QgsCoordinateTransformContext(transform_context)
        self._options = options
        self._area_unit = area_unit
        self._overlap_m = overlap_m
        self._is_preview = is_preview
        self._summary = None
        self._elapsed_ms = 0.0
        self._error = None

    def run(self):
        t0 = time.perf_counter()
        try:
            def _on_progress(pct):
                self.setProgress(pct)
                self.progressUpdated.emit(int(round(pct)))

            self._summary = divide_features(
                self._features,
                self._crs,
                self._options,
                target_area_unit=self._area_unit,
                overlap_metres=self._overlap_m,
                cancelled=self.isCanceled,
                progress=_on_progress,
                transform_context=self._transform_context,
            )
            self._elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return True
        except CancelledError:
            self._error = "Cancelled by user."
            return False
        except Exception as exc:  # noqa: BLE001 - worker must never crash QGIS
            log_message(f"Division task failed:\n{traceback.format_exc()}")
            self._error = str(exc)
            return False

    def finished(self, result):
        if result and self._summary is not None:
            self.taskDone.emit(self._summary, self._elapsed_ms, self._is_preview)
        else:
            self.taskFailed.emit(self._error or "Division did not complete.")


class DividePolygonDialog(QDialog):
    """Main interactive dialog for Divide Polygon."""

    def __init__(self, iface, parent=None):
        super().__init__(parent or iface.mainWindow())
        self.iface = iface
        self._active_task = None
        self._rubber_bands = []
        self._external_layer = None
        self._external_label = ""
        self._watched_layer = None
        self._last_summary = None
        self._last_source_crs = None
        self._last_source_fields = None
        self._last_layer_name = ""

        self.setWindowTitle(f"{APP_NAME} v{__version__}")
        self.setMinimumWidth(520)
        self._build_ui()
        self._connect_signals()
        self._refresh_layer_info()

        with contextlib.suppress(RuntimeError, AttributeError):
            QgsProject.instance().cleared.connect(self.clear_preview)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_basic_tab(), "Basic")
        self.tabs.addTab(self._build_advanced_tab(), "Advanced")
        root.addWidget(self.tabs)

        # --- Live Summary & Progress ---
        self.summary_lbl = QLabel(
            "Click Preview to inspect cuts on the map canvas, or Run to create the output layer."
        )
        self.summary_lbl.setWordWrap(True)
        self.summary_lbl.setStyleSheet(
            "background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 5px; "
            "padding: 7px 10px; color: #1e293b; font-size: 11.5px;"
        )
        root.addWidget(self.summary_lbl)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)

        # --- Action Buttons ---
        btn_row = QHBoxLayout()
        self.preview_btn = QPushButton("Preview on Map")
        self.clear_btn = QPushButton("Clear Preview")
        self.clear_btn.setEnabled(False)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setVisible(False)
        self.run_btn = QPushButton("Run & Create Layer")
        self.run_btn.setDefault(True)
        self.close_btn = QPushButton("Close")

        btn_row.addWidget(self.preview_btn)
        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.run_btn)
        btn_row.addWidget(self.close_btn)
        root.addLayout(btn_row)

        self._sync_control_states()

    def _build_basic_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(10)

        # --- 1. Input Layer ---
        in_group = QGroupBox("Input Polygon Layer")
        in_layout = QVBoxLayout(in_group)

        row_layer = QHBoxLayout()
        row_layer.addWidget(QLabel("Layer:"))
        self.layer_combo = QgsMapLayerComboBox()
        if POLYGON_LAYER_FILTER:
            self.layer_combo.setFilters(POLYGON_LAYER_FILTER)
        row_layer.addWidget(self.layer_combo, 1)

        self.in_browse_btn = QToolButton()
        self.in_browse_btn.setText("…")
        self.in_browse_btn.setToolTip(
            "Open a polygon file from disk (GeoPackage, Shapefile, GeoJSON, KML, …) "
            "without loading it into QGIS first"
        )
        row_layer.addWidget(self.in_browse_btn)
        in_layout.addLayout(row_layer)

        row_sel = QHBoxLayout()
        self.selected_only_chk = QCheckBox("Selected features only")
        row_sel.addWidget(self.selected_only_chk)
        row_sel.addStretch(1)
        self.layer_info_lbl = QLabel("No polygon layer selected.")
        self.layer_info_lbl.setStyleSheet("color: #475569; font-size: 11px;")
        row_sel.addWidget(self.layer_info_lbl)
        in_layout.addLayout(row_sel)

        layout.addWidget(in_group)

        # --- 2. Division Method ---
        mode_group = QGroupBox("Division Method")
        mode_form = QFormLayout(mode_group)
        mode_form.setSpacing(8)

        mode_row = QHBoxLayout()
        self.mode_count_radio = QRadioButton("Equal parts (N)")
        self.mode_area_radio = QRadioButton("Target area")
        self.mode_count_radio.setChecked(True)
        mode_row.addWidget(self.mode_count_radio)
        mode_row.addWidget(self.mode_area_radio)
        mode_row.addStretch(1)
        mode_form.addRow("Split by:", mode_row)

        # Stacked sizing input so the Basic tab stays compact
        self.size_label = QLabel("Number of parts:")
        self.size_stack = QStackedWidget()

        count_page = QWidget()
        count_layout = QHBoxLayout(count_page)
        count_layout.setContentsMargins(0, 0, 0, 0)
        self.parts_spin = QSpinBox()
        self.parts_spin.setRange(1, 10000)
        self.parts_spin.setValue(4)
        count_layout.addWidget(self.parts_spin, 1)
        self.size_stack.addWidget(count_page)

        area_page = QWidget()
        area_layout = QHBoxLayout(area_page)
        area_layout.setContentsMargins(0, 0, 0, 0)
        self.area_spin = QDoubleSpinBox()
        self.area_spin.setRange(0.0001, 1e12)
        self.area_spin.setDecimals(3)
        self.area_spin.setValue(10.0)
        self.unit_combo = QComboBox()
        for label in AREA_UNIT_LABELS:
            self.unit_combo.addItem(label)
        self.unit_combo.setCurrentIndex(AREA_UNIT_KEYS.index(DEFAULT_AREA_UNIT))
        area_layout.addWidget(self.area_spin, 2)
        area_layout.addWidget(self.unit_combo, 2)
        self.area_row_widget = area_page
        self.size_stack.addWidget(area_page)

        mode_form.addRow(self.size_label, self.size_stack)

        self.layout_combo = QComboBox()
        self.layout_combo.addItems([
            "2D Compact Grid (square-ish equal-area blocks)",
            "1D Parallel Strips (equal-area parallel slices)",
        ])
        mode_form.addRow("Layout:", self.layout_combo)

        layout.addWidget(mode_group)

        # --- 3. Output Destination ---
        out_group = QGroupBox("Output Layer")
        out_layout = QHBoxLayout(out_group)
        self.out_path_edit = QLineEdit()
        self.out_path_edit.setPlaceholderText("[Create temporary memory layer]")
        self.out_browse_btn = QPushButton("Browse…")
        self.add_to_map_chk = QCheckBox("Add to map")
        self.add_to_map_chk.setChecked(True)
        out_layout.addWidget(self.out_path_edit, 1)
        out_layout.addWidget(self.out_browse_btn)
        out_layout.addWidget(self.add_to_map_chk)
        layout.addWidget(out_group)

        layout.addStretch(1)
        return page

    def _build_advanced_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(10)

        # --- 1. Orientation & Sizing Rule ---
        orient_group = QGroupBox("Orientation & Sizing Rule")
        orient_form = QFormLayout(orient_group)
        orient_form.setSpacing(7)

        ang_row_widget = QWidget()
        ang_row = QHBoxLayout(ang_row_widget)
        ang_row.setContentsMargins(0, 0, 0, 0)
        self.auto_angle_chk = QCheckBox("Auto-optimal orientation")
        self.auto_angle_chk.setChecked(True)
        self.angle_spin = QDoubleSpinBox()
        self.angle_spin.setRange(0.0, 180.0)
        self.angle_spin.setDecimals(1)
        self.angle_spin.setSuffix("°")
        self.angle_spin.setValue(0.0)
        self.angle_spin.setEnabled(False)
        ang_row.addWidget(self.auto_angle_chk)
        ang_row.addWidget(QLabel("Fixed:"))
        ang_row.addWidget(self.angle_spin)
        ang_row.addStretch(1)
        orient_form.addRow("Cut angle:", ang_row_widget)

        self.rule_combo = QComboBox()
        self.rule_combo.addItems([
            "Target (closest equal-area count)",
            "Maximum (every part <= target area)",
            "Minimum (every part >= target area)",
        ])
        orient_form.addRow("Target area rule:", self.rule_combo)
        layout.addWidget(orient_group)

        # --- 2. Grid & Geometry Options ---
        geom_group = QGroupBox("2D Grid & Geometry Options")
        geom_layout = QVBoxLayout(geom_group)
        geom_layout.setSpacing(6)

        self.zones_chk = QCheckBox("Decompose bent concave corridors into zones (L / U / dog-leg)")
        self.zones_chk.setChecked(True)
        self.exact_zones_chk = QCheckBox("Balance zone bend cuts for exact equal area")
        self.exact_zones_chk.setChecked(True)
        self.align_chk = QCheckBox("Align staggered T-junctions into 4-way grid crossings")
        self.align_chk.setChecked(False)

        ov_row = QHBoxLayout()
        ov_row.addWidget(QLabel("Block overlap:"))
        self.overlap_spin = QDoubleSpinBox()
        self.overlap_spin.setRange(0.0, 10000.0)
        self.overlap_spin.setDecimals(1)
        self.overlap_spin.setSuffix(" m")
        self.overlap_spin.setValue(0.0)
        self.overlap_spin.setToolTip(
            "0 m = exact topological partition; > 0 m = overlapping blocks (e.g. drone flight planning)"
        )
        ov_row.addWidget(self.overlap_spin)
        ov_row.addStretch(1)

        geom_layout.addWidget(self.zones_chk)
        geom_layout.addWidget(self.exact_zones_chk)
        geom_layout.addWidget(self.align_chk)
        geom_layout.addLayout(ov_row)
        layout.addWidget(geom_group)

        # --- 3. Output Attributes ---
        attr_group = QGroupBox("Output Attributes")
        attr_layout = QVBoxLayout(attr_group)
        attr_layout.setSpacing(5)

        self.keep_attrs_chk = QCheckBox("Preserve source layer attributes")
        self.keep_attrs_chk.setChecked(True)
        self.diag_fields_chk = QCheckBox(
            "Add diagnostic fields (pd_src_fid, pd_zone, pd_targ_m2, pd_err_pct, pd_angle, pd_compact)"
        )
        self.diag_fields_chk.setChecked(False)
        note = QLabel("Output always includes pd_part (part number) and pd_area_m2 (ground area in m²).")
        note.setStyleSheet("color: #64748b; font-size: 10.5px;")
        note.setWordWrap(True)

        attr_layout.addWidget(self.keep_attrs_chk)
        attr_layout.addWidget(self.diag_fields_chk)
        attr_layout.addWidget(note)
        layout.addWidget(attr_group)

        reset_row = QHBoxLayout()
        reset_row.addStretch(1)
        self.reset_adv_btn = QPushButton("Reset Advanced to Defaults")
        reset_row.addWidget(self.reset_adv_btn)
        layout.addLayout(reset_row)

        layout.addStretch(1)
        return page

    def _connect_signals(self):
        self.layer_combo.layerChanged.connect(self._on_input_changed)
        self.layer_combo.currentIndexChanged.connect(self._on_input_changed)
        self.in_browse_btn.clicked.connect(self._browse_input_file)
        self.selected_only_chk.toggled.connect(self._refresh_layer_info)
        self.unit_combo.currentIndexChanged.connect(self._refresh_layer_info)

        self.mode_count_radio.toggled.connect(self._sync_control_states)
        self.layout_combo.currentIndexChanged.connect(self._sync_control_states)
        self.auto_angle_chk.toggled.connect(self._sync_control_states)
        self.angle_spin.valueChanged.connect(self._update_advanced_badge)
        self.rule_combo.currentIndexChanged.connect(self._update_advanced_badge)
        self.zones_chk.toggled.connect(self._sync_control_states)
        self.exact_zones_chk.toggled.connect(self._update_advanced_badge)
        self.align_chk.toggled.connect(self._update_advanced_badge)
        self.overlap_spin.valueChanged.connect(self._update_advanced_badge)
        self.keep_attrs_chk.toggled.connect(self._update_advanced_badge)
        self.diag_fields_chk.toggled.connect(self._update_advanced_badge)
        self.reset_adv_btn.clicked.connect(self._reset_advanced)

        self.out_browse_btn.clicked.connect(self._browse_output)
        self.preview_btn.clicked.connect(lambda: self._start_run(is_preview=True))
        self.clear_btn.clicked.connect(self.clear_preview)
        self.cancel_btn.clicked.connect(self._cancel_run)
        self.run_btn.clicked.connect(lambda: self._start_run(is_preview=False))
        self.close_btn.clicked.connect(self.close)

    # ------------------------------------------------------------------
    # Input Layer (Loaded QGIS Layer OR External File on Disk)
    # ------------------------------------------------------------------

    def _current_layer(self):
        """Return ``(QgsVectorLayer | None, is_loaded_in_project: bool)``."""
        loaded = self.layer_combo.currentLayer()
        if isinstance(loaded, QgsVectorLayer):
            return loaded, True
        if self._external_layer is not None and self.layer_combo.currentText() == self._external_label:
            return self._external_layer, False
        return None, False

    def _unwatch_layer(self):
        if self._watched_layer is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                self._watched_layer.selectionChanged.disconnect(self._refresh_layer_info)
            self._watched_layer = None

    def _on_input_changed(self, *_):
        layer, is_loaded = self._current_layer()
        self._unwatch_layer()
        if is_loaded and layer is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                layer.selectionChanged.connect(self._refresh_layer_info)
                self._watched_layer = layer
        self._sync_control_states()
        self._refresh_layer_info()

    def _open_polygon_file(self, path):
        """Open a vector polygon layer from disk, prompting if multiple polygon sublayers exist."""
        base_name = os.path.splitext(os.path.basename(path))[0]
        poly_sublayers = []
        with contextlib.suppress(Exception):
            sublayers = QgsProviderRegistry.instance().querySublayers(path)
            for sl in sublayers:
                if QgsWkbTypes.geometryType(sl.wkbType()) == GEOM_POLYGON:
                    poly_sublayers.append((sl.name() or base_name, sl.uri(), sl.providerKey() or "ogr"))

        if len(poly_sublayers) > 1:
            names = [item[0] for item in poly_sublayers]
            chosen, ok = QInputDialog.getItem(
                self,
                APP_NAME,
                "This file contains multiple polygon layers. Choose one:",
                names,
                0,
                False,
            )
            if not ok:
                return None
            idx = names.index(chosen)
            name, uri, provider = poly_sublayers[idx]
            vl = QgsVectorLayer(uri, name, provider)
        elif len(poly_sublayers) == 1:
            name, uri, provider = poly_sublayers[0]
            vl = QgsVectorLayer(uri, name, provider)
        else:
            vl = QgsVectorLayer(path, base_name, "ogr")

        if not vl.isValid():
            QMessageBox.warning(self, APP_NAME, f"Could not open vector file:\n{path}")
            return None
        if vl.geometryType() != GEOM_POLYGON:
            QMessageBox.warning(
                self,
                APP_NAME,
                f"The chosen file does not contain polygon features:\n{path}",
            )
            return None
        return vl

    def _browse_input_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Polygon File",
            "",
            _INPUT_FILE_FILTER,
        )
        if not path:
            return
        vl = self._open_polygon_file(path)
        if vl is None:
            return
        self._external_layer = vl
        fname = os.path.basename(path)
        label = f"{fname} [{vl.name()}] (file)" if vl.name() and vl.name() != os.path.splitext(fname)[0] else f"{fname} (file)"
        self._external_label = label
        self.layer_combo.setAdditionalItems([label])
        self.layer_combo.setCurrentText(label)
        self._on_input_changed()

    # ------------------------------------------------------------------
    # Control State & Layer Info
    # ------------------------------------------------------------------

    def _sync_control_states(self):
        _, is_loaded = self._current_layer()
        self.selected_only_chk.setEnabled(is_loaded)
        if not is_loaded:
            self.selected_only_chk.setChecked(False)
            self.selected_only_chk.setToolTip(
                "Selection is only available for layers loaded in the current QGIS project."
            )
        else:
            self.selected_only_chk.setToolTip("")

        by_count = self.mode_count_radio.isChecked()
        self.size_label.setText("Number of parts:" if by_count else "Target area:")
        self.size_stack.setCurrentIndex(0 if by_count else 1)
        self.parts_spin.setEnabled(by_count)
        self.area_row_widget.setEnabled(not by_count)
        self.rule_combo.setEnabled(not by_count)

        is_grid = self.layout_combo.currentIndex() == 0
        auto_ang = self.auto_angle_chk.isChecked()
        self.angle_spin.setEnabled(not auto_ang)
        self.zones_chk.setEnabled(is_grid and auto_ang)
        self.exact_zones_chk.setEnabled(is_grid and auto_ang and self.zones_chk.isChecked())
        self.align_chk.setEnabled(is_grid)
        self.overlap_spin.setEnabled(is_grid)
        self._update_advanced_badge()

    def _has_custom_advanced(self):
        return (
            not self.auto_angle_chk.isChecked()
            or self.rule_combo.currentIndex() != 0
            or not self.zones_chk.isChecked()
            or not self.exact_zones_chk.isChecked()
            or self.align_chk.isChecked()
            or self.overlap_spin.value() > 0.0
            or not self.keep_attrs_chk.isChecked()
            or self.diag_fields_chk.isChecked()
        )

    def _update_advanced_badge(self, *_):
        self.tabs.setTabText(1, "Advanced •" if self._has_custom_advanced() else "Advanced")

    def _reset_advanced(self):
        self.auto_angle_chk.setChecked(True)
        self.angle_spin.setValue(0.0)
        self.rule_combo.setCurrentIndex(0)
        self.zones_chk.setChecked(True)
        self.exact_zones_chk.setChecked(True)
        self.align_chk.setChecked(False)
        self.overlap_spin.setValue(0.0)
        self.keep_attrs_chk.setChecked(True)
        self.diag_fields_chk.setChecked(False)
        self._sync_control_states()

    def _current_unit_key(self):
        idx = self.unit_combo.currentIndex()
        if 0 <= idx < len(AREA_UNIT_KEYS):
            return AREA_UNIT_KEYS[idx]
        return DEFAULT_AREA_UNIT

    def _selected_layer_features(self):
        layer, is_loaded = self._current_layer()
        if layer is None:
            return None, []
        if is_loaded and self.selected_only_chk.isChecked():
            feats = list(layer.getSelectedFeatures())
        else:
            feats = list(layer.getFeatures())
        return layer, feats

    def _refresh_layer_info(self, *_):
        layer, is_loaded = self._current_layer()
        if layer is None:
            self.layer_info_lbl.setText("No polygon layer selected — click … to open a file.")
            return
        use_sel = is_loaded and self.selected_only_chk.isChecked()
        cnt = layer.selectedFeatureCount() if use_sel else layer.featureCount()
        crs = layer.crs()
        crs_tag = describe_crs(crs)
        ctx = QgsProject.instance().transformContext()

        area_note = ""
        if 0 < cnt <= 200:
            feats = list(layer.getSelectedFeatures() if use_sel else layer.getFeatures())
            total_m2 = sum(measure_feature_area_m2(f.geometry(), crs, ctx) for f in feats)
            area_note = f"  |  Total: {format_area(total_m2, self._current_unit_key())}"
        self.layer_info_lbl.setText(f"{cnt} feature(s)  |  {crs_tag}{area_note}")

    def _browse_output(self):
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Divided Polygons",
            "",
            "GeoPackage (*.gpkg);;GeoJSON (*.geojson);;ESRI Shapefile (*.shp)",
        )
        if path:
            self.out_path_edit.setText(path)

    def _collect_options(self):
        mode = "count" if self.mode_count_radio.isChecked() else "area"
        rule = ("target", "max", "min")[self.rule_combo.currentIndex()]
        layout = "grid" if self.layout_combo.currentIndex() == 0 else "strips"
        ang = None if self.auto_angle_chk.isChecked() else float(self.angle_spin.value())
        return DivideOptions(
            mode=mode,
            parts=int(self.parts_spin.value()),
            target_area=float(self.area_spin.value()),
            size_rule=rule,
            layout=layout,
            angle_deg=ang,
            zones=bool(self.zones_chk.isChecked()),
            exact_zones=bool(self.exact_zones_chk.isChecked()),
            align_cuts=bool(self.align_chk.isChecked()),
            overlap=0.0,
        )

    # ------------------------------------------------------------------
    # Execution & Live Preview
    # ------------------------------------------------------------------

    def _set_busy(self, busy):
        self.preview_btn.setEnabled(not busy)
        self.run_btn.setEnabled(not busy)
        self.tabs.setEnabled(not busy)
        self.cancel_btn.setVisible(busy)
        self.progress_bar.setVisible(busy)
        if busy:
            self.progress_bar.setValue(0)

    def _start_run(self, is_preview):
        if self._active_task is not None:
            return
        layer, feats = self._selected_layer_features()
        if layer is None:
            QMessageBox.warning(
                self,
                APP_NAME,
                "Please select a loaded polygon layer or click … to browse for a polygon file.",
            )
            return
        if not feats:
            msg = (
                "No selected features in the chosen layer."
                if self.selected_only_chk.isChecked()
                else "The selected layer contains no features."
            )
            QMessageBox.warning(self, APP_NAME, msg)
            return

        # Clone features safely before passing to worker thread
        cloned = [QgsFeature(f) for f in feats]

        self._last_source_crs = layer.crs()
        self._last_source_fields = layer.fields()
        self._last_layer_name = layer.name()

        opts = self._collect_options()
        unit_key = self._current_unit_key()
        overlap_m = float(self.overlap_spin.value()) if opts.layout == "grid" else 0.0

        self._set_busy(True)
        self.summary_lbl.setText("Computing analytical equal-area partition…")

        task = _DivideTask(
            cloned,
            layer.crs(),
            QgsProject.instance().transformContext(),
            opts,
            unit_key,
            overlap_m,
            is_preview,
        )
        task.progressUpdated.connect(self.progress_bar.setValue)
        task.taskDone.connect(self._on_task_done)
        task.taskFailed.connect(self._on_task_failed)
        self._active_task = task
        QgsApplication.taskManager().addTask(task)

    def _cancel_run(self):
        if self._active_task is not None:
            self._active_task.cancel()

    def _detach_active_task(self):
        task = self._active_task
        self._active_task = None
        if task is not None:
            for sig, slot in (
                (task.progressUpdated, self.progress_bar.setValue),
                (task.taskDone, self._on_task_done),
                (task.taskFailed, self._on_task_failed),
            ):
                with contextlib.suppress(RuntimeError, TypeError):
                    sig.disconnect(slot)
            with contextlib.suppress(RuntimeError):
                task.cancel()

    def _on_task_done(self, summary: BatchSummary, elapsed_ms: float, is_preview: bool):
        self._active_task = None
        self._set_busy(False)
        self._last_summary = summary

        unit_key = self._current_unit_key()
        areas = [p.area_m2 for p in summary.parts]
        area_span = (
            f"{format_area(min(areas), unit_key)} – {format_area(max(areas), unit_key)}"
            if areas
            else "—"
        )
        notes = []
        if summary.failed_features:
            notes.append(f"{summary.failed_features} failed")
        if summary.warnings:
            notes.append(f"{len(summary.warnings)} warning(s)")
            for w in summary.warnings[:10]:
                log_message(w)
        if is_preview and len(summary.parts) > MAX_PREVIEW_PARTS:
            notes.append(f"preview shows first {MAX_PREVIEW_PARTS:,} parts")
        note_txt = f"  |  {', '.join(notes)}" if notes else ""

        self.summary_lbl.setText(
            f"<b>{len(summary.parts)} parts</b> from {summary.input_features} feature(s) in "
            f"<b>{elapsed_ms:.1f} ms</b><br>"
            f"Area: {area_span}  |  Max err: <b>{summary.max_error_pct:.3f}%</b>  |  "
            f"Compactness (PP): <b>{summary.mean_compactness_pp:.3f}</b>  |  "
            f"Zones: {summary.zones_total}  |  Slivers: {summary.slivers}{note_txt}"
        )

        if is_preview:
            self._render_preview(summary)
        else:
            self.clear_preview()
            self._write_output(summary)

    def _on_task_failed(self, message: str):
        self._active_task = None
        self._set_busy(False)
        self.summary_lbl.setText(f"Stopped: {message}")
        if "Cancelled" not in message:
            QMessageBox.warning(self, APP_NAME, message)

    def _render_preview(self, summary: BatchSummary):
        self.clear_preview()
        canvas = self.iface.mapCanvas()
        if canvas is None or not summary.parts:
            return

        dest_crs = canvas.mapSettings().destinationCrs()
        xform = None
        if (
            self._last_source_crs is not None
            and self._last_source_crs.isValid()
            and dest_crs.isValid()
            and self._last_source_crs != dest_crs
        ):
            xform = QgsCoordinateTransform(self._last_source_crs, dest_crs, QgsProject.instance())

        geoms = []
        for part in summary.parts[:MAX_PREVIEW_PARTS]:
            g = QgsGeometry(part.geometry)
            if xform is not None:
                with contextlib.suppress(Exception):
                    g.transform(xform)
            geoms.append(g)

        combined = QgsGeometry.collectGeometry(geoms)
        rb = QgsRubberBand(canvas, GEOM_POLYGON)
        rb.setStrokeColor(QColor("#fa1228"))
        rb.setFillColor(QColor(182, 192, 203, 70))
        rb.setWidth(2)
        rb.setToGeometry(combined, None)
        rb.show()
        self._rubber_bands.append(rb)
        self.clear_btn.setEnabled(True)

        # If previewing an external file on an empty canvas, zoom to the preview
        if canvas.layerCount() == 0 and not combined.isEmpty():
            ext = combined.boundingBox()
            if not ext.isEmpty():
                ext.scale(1.1)
                canvas.setExtent(ext)
        canvas.refresh()

    def clear_preview(self):
        canvas = self.iface.mapCanvas() if self.iface is not None else None
        for rb in self._rubber_bands:
            with contextlib.suppress(RuntimeError):
                if canvas is not None and rb.scene() is not None:
                    canvas.scene().removeItem(rb)
                rb.reset(GEOM_POLYGON)
        self._rubber_bands.clear()
        self.clear_btn.setEnabled(False)
        if canvas is not None:
            with contextlib.suppress(RuntimeError):
                canvas.refresh()

    def _write_output(self, summary: BatchSummary):
        if not summary.parts:
            QMessageBox.information(self, APP_NAME, "No output polygons were produced.")
            return

        keep_attrs = self.keep_attrs_chk.isChecked()
        diagnostics = self.diag_fields_chk.isChecked()
        fields, added_fields = build_output_fields(
            self._last_source_fields,
            keep_source_attrs=keep_attrs,
            diagnostics=diagnostics,
        )
        crs_str = self._last_source_crs.authid() if self._last_source_crs and self._last_source_crs.isValid() else ""
        uri = f"MultiPolygon?crs={crs_str}" if crs_str else "MultiPolygon"
        layer_name = f"{self._last_layer_name or 'polygons'}_divided"
        mem_layer = QgsVectorLayer(uri, layer_name, "memory")
        if self._last_source_crs is not None and self._last_source_crs.isValid():
            mem_layer.setCrs(self._last_source_crs)

        pr = mem_layer.dataProvider()
        pr.addAttributes(list(fields))
        mem_layer.updateFields()

        qfeats = []
        for part in summary.parts:
            f = QgsFeature(mem_layer.fields())
            f.setGeometry(part.geometry)
            f.setAttributes(output_attributes(part, keep_attrs, diagnostics))
            qfeats.append(f)

        pr.addFeatures(qfeats)
        mem_layer.updateExtents()

        out_path = self.out_path_edit.text().strip()
        if out_path:
            ext = os.path.splitext(out_path)[1].lower()
            driver = {
                ".gpkg": "GPKG",
                ".geojson": "GeoJSON",
                ".json": "GeoJSON",
                ".shp": "ESRI Shapefile",
            }.get(ext, "GPKG")
            save_opts = QgsVectorFileWriter.SaveVectorOptions()
            save_opts.driverName = driver
            save_opts.fileEncoding = "UTF-8"
            if driver == "GPKG":
                save_opts.layerName = layer_name
                if os.path.exists(out_path):
                    # Preserve other layers already stored in this GeoPackage
                    save_opts.actionOnExistingFile = WRITER_OVERWRITE_LAYER
                else:
                    save_opts.actionOnExistingFile = WRITER_OVERWRITE_FILE
            err, err_msg, new_path, new_layer_name = QgsVectorFileWriter.writeAsVectorFormatV3(
                mem_layer,
                out_path,
                QgsProject.instance().transformContext(),
                save_opts,
            )
            if err != WRITER_NO_ERROR:
                QMessageBox.critical(self, APP_NAME, f"Failed to save output file:\n{err_msg}")
                return
            if self.add_to_map_chk.isChecked():
                file_path = new_path or out_path
                if driver == "GPKG":
                    gpkg_layer = new_layer_name or layer_name
                    load_uri = f"{file_path}|layername={gpkg_layer}"
                    display_name = gpkg_layer
                else:
                    load_uri = file_path
                    display_name = os.path.splitext(os.path.basename(file_path))[0]
                saved_layer = QgsVectorLayer(load_uri, display_name, "ogr")
                if saved_layer.isValid():
                    apply_output_style(saved_layer, added_fields[0], added_fields[1])
                    QgsProject.instance().addMapLayer(saved_layer)
        else:
            if self.add_to_map_chk.isChecked():
                apply_output_style(mem_layer, added_fields[0], added_fields[1])
                QgsProject.instance().addMapLayer(mem_layer)

    def cancel_and_cleanup(self, release_external=False):
        """Cancel any active background task and release preview/layer hooks."""
        self._detach_active_task()
        self._unwatch_layer()
        self.clear_preview()
        if release_external:
            self._external_layer = None
            self._external_label = ""
            with contextlib.suppress(RuntimeError):
                self.layer_combo.setAdditionalItems([])
        self._set_busy(False)

    def showEvent(self, event):
        super().showEvent(event)
        self._on_input_changed()

    def closeEvent(self, event):
        self.cancel_and_cleanup()
        super().closeEvent(event)
