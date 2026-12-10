# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""End-to-end QGIS 3/4 integration tests for Divide Polygon.

Run with OSGeo4W QGIS Python, e.g.:
    C:\\OSGeo4W\\bin\\python-qgis.bat "D:\\PROJECTS & APPS\\03 GeoTools\\Divide Polygon\\tests\\test_qgis_plugin.py"
"""

import gc
import os
import sys
import tempfile
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "qgis_plugin"))

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsDistanceArea,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.PyQt.QtWidgets import QMainWindow

qgs = QgsApplication([], False)
qgs.initQgis()
sys.path.append(os.path.join(qgs.prefixPath(), "python", "plugins"))

import processing
from processing.core.Processing import Processing

Processing.initialize()

import divide_polygon
from divide_polygon.core.engine import DivideOptions
from divide_polygon.core.qgis_adapter import divide_feature, divide_features
from divide_polygon.ui.compat import AREA_SQ_METERS, QVARIANT_STRING, WRITER_NO_ERROR
from divide_polygon.ui.dialog import DividePolygonDialog


class _MockIface:
    def __init__(self):
        self._win = QMainWindow()
        self.toolbar_actions = []
        self.vector_menu_actions = []

    def mainWindow(self):
        return self._win

    def mapCanvas(self):
        return None

    def addToolBarIcon(self, action):
        self.toolbar_actions.append(action)

    def removeToolBarIcon(self, action):
        if action in self.toolbar_actions:
            self.toolbar_actions.remove(action)

    def addPluginToVectorMenu(self, name, action):
        self.vector_menu_actions.append((name, action))

    def removePluginVectorMenu(self, name, action):
        pair = (name, action)
        if pair in self.vector_menu_actions:
            self.vector_menu_actions.remove(pair)


def _make_memory_layer(crs_authid, qgeoms, attr_vals=None, name="test_poly"):
    vl = QgsVectorLayer(f"Polygon?crs={crs_authid}", name, "memory")
    pr = vl.dataProvider()
    pr.addAttributes([QgsField("parcel_code", QVARIANT_STRING)])
    vl.updateFields()
    feats = []
    for i, g in enumerate(qgeoms):
        f = QgsFeature(vl.fields())
        f.setGeometry(g)
        f.setAttributes([attr_vals[i] if attr_vals else f"P-{i + 1}"])
        feats.append(f)
    pr.addFeatures(feats)
    vl.updateExtents()
    return vl


def _ellipsoidal_m2(geom, crs):
    da = QgsDistanceArea()
    da.setSourceCrs(crs, QgsProject.instance().transformContext())
    da.setEllipsoid("EPSG:7030")
    return float(da.convertAreaMeasurement(da.measureArea(geom), AREA_SQ_METERS))


def _holed_utm_layer():
    outer = [
        QgsPointXY(x, y)
        for x, y in [
            (500000, 2600000), (504000, 2600000), (504200, 2602600),
            (502000, 2603600), (499800, 2602500), (500000, 2600000),
        ]
    ]
    hole = [
        QgsPointXY(x, y)
        for x, y in [
            (501200, 2600800), (501200, 2601800), (502400, 2601800),
            (502400, 2600800), (501200, 2600800),
        ]
    ]
    g_holed = QgsGeometry.fromPolygonXY([outer, hole])
    return _make_memory_layer("EPSG:32640", [g_holed], ["BLOCK-A"]), g_holed


def test_01_lifecycle_and_registration(state):
    iface = _MockIface()
    plug = divide_polygon.classFactory(iface)
    plug.initGui()
    assert len(iface.toolbar_actions) == 1, "Expected 1 Plugins toolbar action"
    assert len(iface.vector_menu_actions) == 1, "Expected 1 Vector menu action"
    reg = QgsApplication.processingRegistry()
    assert reg.providerById("divide_polygon") is not None, "Processing provider missing"
    alg = reg.algorithmById("divide_polygon:divide_polygons")
    assert alg is not None, "divide_polygons algorithm missing"
    assert alg.group() == "", "Algorithm should sit directly under provider"
    state["iface"] = iface
    state["plug"] = plug


def test_02_processing_grid_default_and_diagnostic_fields(_state):
    vl_proj, g_holed = _holed_utm_layer()
    in_area = g_holed.area()

    # Default run: only source attrs + pd_part + pd_area_m2
    res_basic = processing.run(
        "divide_polygon:divide_polygons",
        {
            "INPUT": vl_proj,
            "MODE": 0,
            "PARTS": 12,
            "LAYOUT": 0,
            "KEEP_ATTRS": True,
            "OUTPUT": "memory:",
        },
    )
    out_basic = res_basic["OUTPUT"]
    names = [f.name() for f in out_basic.fields()]
    assert names == ["parcel_code", "pd_part", "pd_area_m2"], f"Unexpected default fields: {names}"
    feats = list(out_basic.getFeatures())
    assert len(feats) == 12
    assert abs(sum(f.geometry().area() for f in feats) - in_area) / in_area < 1e-6
    assert all(f["parcel_code"] == "BLOCK-A" for f in feats)

    # Diagnostics enabled: includes all optional QA fields (all <= 10 chars)
    res_diag = processing.run(
        "divide_polygon:divide_polygons",
        {
            "INPUT": vl_proj,
            "MODE": 0,
            "PARTS": 12,
            "LAYOUT": 0,
            "KEEP_ATTRS": True,
            "INCLUDE_DIAGNOSTICS": True,
            "OUTPUT": "memory:",
        },
    )
    out_diag = res_diag["OUTPUT"]
    dnames = [f.name() for f in out_diag.fields()]
    assert all(len(n) <= 10 for n in dnames if n.startswith("pd_")), f"Field > 10 chars: {dnames}"
    for req in ("pd_part", "pd_area_m2", "pd_src_fid", "pd_zone", "pd_targ_m2", "pd_err_pct", "pd_angle", "pd_compact"):
        assert req in dnames, f"Missing diagnostic field {req}"
    dfeats = list(out_diag.getFeatures())
    assert max(f["pd_err_pct"] for f in dfeats) < 0.05


def test_03_processing_target_area_and_strips(_state):
    vl_proj, g_holed = _holed_utm_layer()
    in_m2 = _ellipsoidal_m2(g_holed, vl_proj.crs())
    res_area = processing.run(
        "divide_polygon:divide_polygons",
        {
            "INPUT": vl_proj,
            "MODE": 1,
            "TARGET_AREA": 1.0,
            "AREA_UNIT": 2,  # km^2
            "SIZE_RULE": 0,
            "LAYOUT": 0,
            "OUTPUT": "memory:",
        },
    )
    feats_a = list(res_area["OUTPUT"].getFeatures())
    assert len(feats_a) == round(in_m2 / 1e6)

    res_st = processing.run(
        "divide_polygon:divide_polygons",
        {
            "INPUT": vl_proj,
            "MODE": 0,
            "PARTS": 6,
            "LAYOUT": 1,  # 1D Strips
            "INCLUDE_DIAGNOSTICS": True,
            "OUTPUT": "memory:",
        },
    )
    feats_st = list(res_st["OUTPUT"].getFeatures())
    assert len(feats_st) == 6
    assert max(f["pd_err_pct"] for f in feats_st) < 0.05


def test_04_wgs84_independent_ellipsoidal_reference(_state):
    wgs_ring = [
        QgsPointXY(58.20, 23.50),
        QgsPointXY(58.26, 23.50),
        QgsPointXY(58.26, 23.55),
        QgsPointXY(58.20, 23.55),
        QgsPointXY(58.20, 23.50),
    ]
    g_wgs = QgsGeometry.fromPolygonXY([wgs_ring])
    vl_wgs = _make_memory_layer("EPSG:4326", [g_wgs], ["OMAN-AOI"])
    res = processing.run(
        "divide_polygon:divide_polygons",
        {
            "INPUT": vl_wgs,
            "MODE": 0,
            "PARTS": 8,
            "LAYOUT": 0,
            "INCLUDE_DIAGNOSTICS": True,
            "OUTPUT": "memory:",
        },
    )
    feats = list(res["OUTPUT"].getFeatures())
    assert len(feats) == 8
    crs_wgs = QgsCoordinateReferenceSystem("EPSG:4326")
    # Independent check with QGIS's own QgsDistanceArea
    ref_in = _ellipsoidal_m2(g_wgs, crs_wgs)
    ref_parts = [_ellipsoidal_m2(f.geometry(), crs_wgs) for f in feats]
    assert abs(sum(ref_parts) - ref_in) / ref_in < 1e-4
    ideal = ref_in / 8.0
    assert max(abs(a - ideal) / ideal for a in ref_parts) < 5e-4
    # Reported pd_area_m2 matches independent ellipsoidal area
    for f, a_ref in zip(feats, ref_parts):
        assert abs(f["pd_area_m2"] - a_ref) / a_ref < 5e-4


def test_05_web_mercator_3857_true_ground_area(_state):
    # Polygon at ~50 N in Web Mercator (EPSG:3857), where planar area is ~2.42x true ground area
    crs_4326 = QgsCoordinateReferenceSystem("EPSG:4326")
    crs_3857 = QgsCoordinateReferenceSystem("EPSG:3857")
    xf = QgsCoordinateTransform(crs_4326, crs_3857, QgsProject.instance())
    ring_ll = [
        QgsPointXY(10.0, 50.0), QgsPointXY(10.05, 50.0),
        QgsPointXY(10.05, 50.03), QgsPointXY(10.0, 50.03), QgsPointXY(10.0, 50.0),
    ]
    g_3857 = QgsGeometry.fromPolygonXY([ring_ll])
    g_3857.transform(xf)
    true_m2 = _ellipsoidal_m2(g_3857, crs_3857)
    assert g_3857.area() > true_m2 * 2.0, "Sanity check: 3857 planar area should be >2x true ground area at 50N"

    vl_3857 = _make_memory_layer("EPSG:3857", [g_3857], ["WM-50N"])
    res = processing.run(
        "divide_polygon:divide_polygons",
        {
            "INPUT": vl_3857,
            "MODE": 1,          # Target area mode: 2 km^2
            "TARGET_AREA": 2.0,
            "AREA_UNIT": 2,     # km^2
            "OUTPUT": "memory:",
        },
    )
    feats = list(res["OUTPUT"].getFeatures())
    expected_n = round(true_m2 / 2e6)
    assert len(feats) == expected_n, f"3857 target-area count wrong: got {len(feats)}, expected {expected_n}"
    reported_sum = sum(f["pd_area_m2"] for f in feats)
    assert abs(reported_sum - true_m2) / true_m2 < 1e-3, f"3857 pd_area_m2 inflated: {reported_sum} vs {true_m2}"
    ref_parts = [_ellipsoidal_m2(f.geometry(), crs_3857) for f in feats]
    ideal = true_m2 / expected_n
    assert max(abs(a - ideal) / ideal for a in ref_parts) < 5e-3


def test_06_repaired_geometry_collection_and_batch_isolation(_state):
    # Polygon with a dangling spike so makeValid() returns a GeometryCollection (Polygon + LineString)
    wkt_gc = "POLYGON((0 0, 1000 0, 1000 1000, 0 1000, 0 0, -500 -500, 0 0))"
    g_bad_spike = QgsGeometry.fromWkt(wkt_gc)
    g_empty = QgsGeometry()
    g_good = QgsGeometry.fromWkt("POLYGON((2000 0, 3000 0, 3000 1000, 2000 1000, 2000 0))")

    vl = _make_memory_layer("EPSG:32640", [g_empty, g_bad_spike, g_good], ["EMPTY", "SPIKE", "GOOD"])
    summary = divide_features(
        list(vl.getFeatures()),
        vl.crs(),
        DivideOptions(mode="count", parts=4),
        transform_context=QgsProject.instance().transformContext(),
    )
    # Both the repaired polygon (4 parts) and the valid polygon (4 parts) should succeed
    assert len(summary.parts) == 8, f"Expected 8 parts, got {len(summary.parts)} (warnings={summary.warnings})"
    assert summary.warnings, "Expected warning for empty/repaired features"


def test_07_multipolygon_proportional_islands(_state):
    i1 = [[QgsPointXY(0, 0), QgsPointXY(1000, 0), QgsPointXY(1000, 1000), QgsPointXY(0, 1000), QgsPointXY(0, 0)]]
    i2 = [[QgsPointXY(3000, 0), QgsPointXY(5000, 0), QgsPointXY(5000, 1000), QgsPointXY(3000, 1000), QgsPointXY(3000, 0)]]
    g_mp = QgsGeometry.fromMultiPolygonXY([i1, i2])
    f_mp = QgsFeature()
    f_mp.setGeometry(g_mp)
    mp_parts, _, _, _, _ = divide_feature(
        f_mp, QgsCoordinateReferenceSystem("EPSG:32640"), DivideOptions(mode="count", parts=6)
    )
    assert len(mp_parts) == 6
    assert max(p.error_pct for p in mp_parts) < 0.05


def test_08_dialog_basic_advanced_external_file_and_safe_gpkg(state):
    iface = state["iface"]
    vl_proj, g_holed = _holed_utm_layer()
    QgsProject.instance().addMapLayer(vl_proj)

    dlg = DividePolygonDialog(iface)
    assert dlg.tabs.count() == 2
    assert dlg.tabs.tabText(0) == "Basic"
    assert dlg.tabs.tabText(1) == "Advanced"

    # Mode switching toggles stack and target-area rule
    dlg.mode_area_radio.setChecked(True)
    assert dlg.size_stack.currentIndex() == 1
    assert dlg.rule_combo.isEnabled()
    dlg.mode_count_radio.setChecked(True)
    assert dlg.size_stack.currentIndex() == 0
    assert not dlg.rule_combo.isEnabled()

    # Layout switching disables grid-only advanced controls
    dlg.layout_combo.setCurrentIndex(1)
    assert not dlg.zones_chk.isEnabled()
    dlg.layout_combo.setCurrentIndex(0)
    assert dlg.zones_chk.isEnabled()

    # Advanced custom badge + reset
    dlg.diag_fields_chk.setChecked(True)
    assert "•" in dlg.tabs.tabText(1)
    dlg._reset_advanced()
    assert not dlg.diag_fields_chk.isChecked()
    assert dlg.tabs.tabText(1) == "Advanced"

    # Opening a polygon file from disk that is NOT loaded into QGIS
    with tempfile.TemporaryDirectory() as tmp:
        gpkg_path = os.path.join(tmp, "unloaded.gpkg")
        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = "GPKG"
        opts.layerName = "existing_keep_me"
        err, msg, _, _ = QgsVectorFileWriter.writeAsVectorFormatV3(
            vl_proj, gpkg_path, QgsProject.instance().transformContext(), opts
        )
        assert err == WRITER_NO_ERROR, f"Failed writing test gpkg: {msg}"

        ext_vl = dlg._open_polygon_file(gpkg_path)
        assert ext_vl is not None and ext_vl.isValid() and ext_vl.featureCount() == 1
        dlg._external_layer = ext_vl
        dlg._external_label = "unloaded.gpkg (file)"
        dlg.layer_combo.setAdditionalItems([dlg._external_label])
        dlg.layer_combo.setCurrentText(dlg._external_label)
        dlg._on_input_changed()
        assert not dlg.selected_only_chk.isEnabled(), "Selection toggle should disable for unloaded disk file"
        lyr, feats = dlg._selected_layer_features()
        assert lyr is ext_vl and len(feats) == 1

        # Writing divided output into the SAME existing GeoPackage must keep 'existing_keep_me' intact
        summary = divide_features(
            feats, ext_vl.crs(), DivideOptions(mode="count", parts=4),
            transform_context=QgsProject.instance().transformContext(),
        )
        dlg._last_source_crs = ext_vl.crs()
        dlg._last_source_fields = ext_vl.fields()
        dlg._last_layer_name = "divided_test"
        dlg.out_path_edit.setText(gpkg_path)
        dlg.add_to_map_chk.setChecked(False)
        dlg._write_output(summary)

        kept = QgsVectorLayer(f"{gpkg_path}|layername=existing_keep_me", "k", "ogr")
        added = QgsVectorLayer(f"{gpkg_path}|layername=divided_test_divided", "a", "ogr")
        assert kept.isValid() and kept.featureCount() == 1, "Existing GPKG layer was wiped!"
        assert added.isValid() and added.featureCount() == 4, "New GPKG layer missing!"

        # Release OGR/SQLite handles before Windows deletes the temp directory
        dlg.cancel_and_cleanup(release_external=True)
        del ext_vl, lyr, kept, added
        gc.collect()

    dlg.close()


def _loaded_layer(results):
    out = results["OUTPUT"]
    if isinstance(out, QgsVectorLayer):
        return out
    lyr = QgsProject.instance().mapLayer(out)
    assert lyr is not None, f"Output layer {out!r} not loaded into the project"
    return lyr


def test_08b_output_style(_state):
    from divide_polygon.core.styling import STYLE_NAME, apply_output_style

    vl_proj, _ = _holed_utm_layer()

    # 1. Loaded Processing output gets the built-in style via the layer post-processor
    res = processing.runAndLoadResults(
        "divide_polygon:divide_polygons",
        {"INPUT": vl_proj, "PARTS": 6, "OUTPUT": "TEMPORARY_OUTPUT"},
    )
    lyr = _loaded_layer(res)
    sym = lyr.renderer().symbol()
    kinds = [sym.symbolLayer(i).layerType() for i in range(sym.symbolLayerCount())]
    assert kinds == ["ShapeburstFill", "SimpleLine", "SimpleLine", "SimpleLine", "GeometryGenerator"], (
        f"{STYLE_NAME} symbol layers not applied: {kinds}"
    )
    assert sym.symbolLayer(1).drawInsidePolygon(), "Edge ribbon must be drawn inside the polygon"
    assert lyr.labelsEnabled() and lyr.labeling().settings().fieldName == "pd_part"

    # 2. APPLY_STYLE=False keeps the QGIS default (single simple fill)
    res_plain = processing.runAndLoadResults(
        "divide_polygon:divide_polygons",
        {"INPUT": vl_proj, "PARTS": 6, "APPLY_STYLE": False, "OUTPUT": "TEMPORARY_OUTPUT"},
    )
    plain = _loaded_layer(res_plain)
    assert plain.renderer().symbol().symbolLayerCount() == 1 and not plain.labelsEnabled()

    # 3. Renamed plugin fields (source already has pd_part) are followed by the style
    src = QgsVectorLayer("Polygon?crs=EPSG:32640&field=pd_part:string", "clash", "memory")
    f = QgsFeature(src.fields())
    f.setGeometry(QgsGeometry.fromWkt("POLYGON((500000 2600000,500400 2600000,500400 2600300,500000 2600300,500000 2600000))"))
    f.setAttributes(["X"])
    src.dataProvider().addFeatures([f])
    res_clash = processing.runAndLoadResults(
        "divide_polygon:divide_polygons",
        {"INPUT": src, "PARTS": 4, "OUTPUT": "TEMPORARY_OUTPUT"},
    )
    clash = _loaded_layer(res_clash)
    assert "pd_part_1" in clash.fields().names()
    assert clash.labeling().settings().fieldName == "pd_part_1"
    ribbon_color = clash.renderer().symbol().symbolLayer(1).dataDefinedProperties()
    assert any(
        '"pd_part_1"' in ribbon_color.property(k).expressionString() for k in ribbon_color.propertyKeys()
    ), "Style expressions should reference the renamed part field"

    # 4. A layer without the part field is left untouched
    assert apply_output_style(vl_proj) is False

    for lid in [lyr.id(), plain.id(), clash.id()]:
        QgsProject.instance().removeMapLayer(lid)


def test_09_clean_unload(state):
    plug = state["plug"]
    iface = state["iface"]
    plug.unload()
    assert len(iface.toolbar_actions) == 0
    assert len(iface.vector_menu_actions) == 0
    assert QgsApplication.processingRegistry().providerById("divide_polygon") is None


TESTS = (
    test_01_lifecycle_and_registration,
    test_02_processing_grid_default_and_diagnostic_fields,
    test_03_processing_target_area_and_strips,
    test_04_wgs84_independent_ellipsoidal_reference,
    test_05_web_mercator_3857_true_ground_area,
    test_06_repaired_geometry_collection_and_batch_isolation,
    test_07_multipolygon_proportional_islands,
    test_08_dialog_basic_advanced_external_file_and_safe_gpkg,
    test_08b_output_style,
    test_09_clean_unload,
)


def run_all():
    state = {}
    passed = 0
    failed = 0
    for fn in TESTS:
        try:
            fn(state)
            print(f"[PASS] {fn.__name__}")
            passed += 1
        except Exception:
            print(f"[FAIL] {fn.__name__}")
            traceback.print_exc()
            failed += 1
    print(f"\nQGIS INTEGRATION SUMMARY: {passed}/{len(TESTS)} passed, {failed} failed.")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        run_all()
    finally:
        QgsProject.instance().clear()
        qgs.exitQgis()
