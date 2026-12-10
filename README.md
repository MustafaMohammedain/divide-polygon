<p align="center">
  <img src="assets/icon.svg" alt="Divide Polygon icon" width="96" height="96" />
</p>

<h1 align="center">Divide Polygon</h1>

<p align="center">
  <b>Divide/Split polygons into equal-area compact 2D blocks, segments, or 1D parallel strips in QGIS 3 &amp; QGIS 4</b><br/>
  Auto-optimal orientation · Concave bend zones · Interior holes · True ground areas in any CRS · Processing Toolbox · Zero dependencies
</p>

<p align="center">
  <img src="https://img.shields.io/badge/QGIS-3.22%2B%20%7C%204.x-589632?style=flat-square&logo=qgis&logoColor=white" alt="QGIS 3.22+ | 4.x" />
  <img src="https://img.shields.io/badge/Qt-Qt5%20%7C%20Qt6-41CD52?style=flat-square&logo=qt&logoColor=white" alt="Qt5 | Qt6" />
  <img src="https://img.shields.io/badge/Dependencies-Pure%20Python-3776AB?style=flat-square&logo=python&logoColor=white" alt="Pure Python" />
  <img src="https://img.shields.io/badge/License-GPL--3.0--or--later-b91c1c?style=flat-square" alt="GPL-3.0-or-later" />
</p>

---

## Why Divide Polygon?

Existing QGIS polygon-splitting plugins each come with trade-offs:

- **1D parallel-strip tools** (`SplitPolygon`, `Smart Geometry Splitter`, `Equalyzer`) cut along a single direction — producing thin strips at higher part counts, rejecting concave shapes or failing singlepart constraints on branched shapes, or taking tens of seconds on complex geometries.
- **Existing 2D grid tools** (`RFCL-PolygonDivider`) rely on iterative GEOS `splitGeometry()` calls with a user-supplied manual cutline rotation angle and sweep direction (no automatic per-polygon orientation or concave bend-zone decomposition) — which at default `0°` alignment can produce large area errors on rotated corridors or extra slivers on dog-leg bends, and requires pre-projected planar layers.

**Divide Polygon** uses a **pure-Python analytical Green's-theorem geometry engine** with exact strip balancing, concave bend-chord balancing, and both 2D compact grid and 1D parallel strip layouts.

---

## Benchmark vs. Existing QGIS Plugins

All five tools were tested in **QGIS 4.0.3** on the same five **EPSG:32640** test polygons (rotated L-corridor, deep concave C-bay, irregular parcel with 3 interior holes, 140-vertex coastal AOI, and a double-bend dog-leg corridor, `N = 10` to `22` equal-area parts).

<p align="center">
  <img src="assets/benchmark_comparison.png" alt="5-Way QGIS Equal-Area Polygon Splitter Visual Comparison" width="100%" />
</p>

<p align="center">
  <img src="assets/benchmark_metrics.png" alt="Performance, Shape Quality and Reliability Breakdown" width="100%" />
</p>

### Head-to-Head Metrics Summary

| Test Case (*N*) | `SplitPolygon` *(uilic, 2.x)* | `Smart Geom Splitter v2.0` *(1D)* | `Equalyzer v1.6.0` *(1D, 0° / 90°)* | `RFCL-PolygonDivider v1.0` *(2D, 0°)* | **Divide Polygon v1.0** *(2D Auto + Zones)* |
|---|---|---|---|---|---|
| **01. Rotated L-Corridor (28°)** *(10)* | ❌ Rejected *(convex only)* | ❌ 0° failed *(MP: 5 split)* · 90° OK (`PP 0.501`) | ⚠️ **19.8 s** (`0°`, `PP 0.419`) · 36 ms (`90°`) | ⚠️ 155 ms · **33.1% err** · `PP 0.603` | ✅ **83 ms** *(0°: 1.3 ms)* · **0.00% err** · **`PP 0.730`** |
| **02. Deep Concave C-Bay** *(11)* | ❌ Rejected *(convex only)* | ⚠️ 0° OK (`PP 0.300`) · ❌ 90° failed | ✅ 32 ms (`PP 0.350`) · 122 ms (`PP 0.370`) | ✅ 63 ms · 0.0% err · `PP 0.714` | ✅ **71 ms** *(0°: 1.1 ms)* · **0.00% err** · **`PP 0.734`** |
| **03. Parcel with 3 Holes** *(13)* | ❌ Rejected *(drops holes)* | ❌ **Both 0° & 90° failed** *(MP: 2–3 split)* | ✅ 377 ms (`PP 0.188`) · 323 ms (`PP 0.312`) | ✅ 73 ms · 0.0% err · `PP 0.621` | ✅ **118 ms** *(0°: 1.9 ms)* · **0.00% err** · **`PP 0.647`** |
| **04. Complex 140-Vertex AOI** *(22)* | ❌ Rejected *(convex only)* | ❌ **Both 0° & 90° failed** *(MP: 1–6 split)* | ⚠️ 994 ms (`PP 0.134`) · ❌ **90° TIMEOUT (37.4 s)** | ✅ 100 ms · 0.0% err · `PP 0.705` | ✅ **975 ms** *(0°: 6.7 ms)* · **0.00% err** · **`PP 0.754`** *(2 zones)* |
| **05. Dog-Leg Corridor** *(16)* | ❌ Rejected *(convex only)* | ❌ **Both 0° & 90° failed** *(MP: 1–5 split)* | ⚠️ 281 ms (`PP 0.289`) · ❌ **90° TIMEOUT (52.7 s)** | ❌ 76 ms · **+1 sliver (99.2% err)** · `PP 0.618` | ✅ **354 ms** *(0°: 2.5 ms)* · **0.00% err** · **`PP 0.732`** *(3 zones)* |

> *Note:* Area errors shown above are for the five benchmark polygons. On extremely irregular concave geometries with an unfavorable fixed angle, the engine repairs part counts and emits explicit warnings whenever any piece deviates by more than `0.1%` from the ideal equal share.

### Feature Matrix

| Capability | `SplitPolygon` | `Smart Geom Splitter v2` | `Equalyzer v1.6` | `RFCL-PolygonDivider` | **Divide Polygon v1.0** |
|---|:---:|:---:|:---:|:---:|:---:|
| **QGIS 3.22+ & QGIS 4.x (Qt5/Qt6)** | ❌ *(QGIS 2)* | ❌ *(QGIS 4 only)* | ✅ *(Experimental)* | ⚠️ *(v1.0: 3.40+ / 4.x)* | **✅ Stable (3.22+ & 4.x)** |
| **2D Compact Equal-Area Blocks** | ❌ | ❌ | ❌ | ✅ | **✅ Default** |
| **1D Parallel Strips Mode** | ⚠️ *(Convex only)* | ✅ | ✅ | ❌ | **✅ Built-in** |
| **Auto-Optimal Cut Orientation** | ❌ | ❌ | ❌ | ❌ | **✅ Rotating calipers + 1° refine** |
| **Concave Bend Decomposition** | ❌ | ❌ | ⚠️ *(1D local branches)* | ❌ | **✅ Reflex-corner exact zones** |
| **Interior Holes & MultiPolygons** | ❌ | ⚠️ *(Multipart splits)* | ✅ | ✅ | **✅ Exact preservation** |
| **True Ground Area in Any CRS (WGS 84, 3857, …)** | ❌ | ❌ | ❌ *(Rejected)* | ❌ | **✅ Ellipsoidal LAEA + QgsDistanceArea** |
| **Processing Toolbox & Modeler** | ❌ | ❌ | ❌ | ❌ | **✅ Native provider** |
| **Non-Destructive Output & Live Preview** | ⚠️ | ❌ *(In-place edit)* | ✅ | ⚠️ *(No preview)* | **✅ Map preview + Memory/File** |
| **Zero External Dependencies** | ❌ *(NumPy)* | ✅ | ✅ | ✅ | **✅ Pure Python** |

---

## Key Features

- **Analytical $O(V)$ Green's-Theorem Engine:** Evaluates exact half-plane polygon area directly along edges without allocating intermediate GEOS geometries, paired with safeguarded secant/bisection + active-slab edge pruning (`1e-12` relative convergence) and local origin centring so large UTM coordinates keep full floating-point precision.
- **Exact Strip Balancing & Vertex Snapping:** When concave shapes break a strip into multiple pieces, surplus slabs are handed across strips to preserve exact equal area and exact part counts, and output vertices are snapped onto source and shared vertices (including across bend zones) to avoid sub-nanometre seams.
- **Exact-Area Concave Bend Zones:** Detects reflex corners on bent corridors (L-, U-, and dog-leg shapes) and shifts bend chords parallel via bisection so orientation zones hold integer multiples of the ideal piece area.
- **True Ground Areas in Any CRS:** Projected layers with uniform scale compute directly in source coordinates while scaling target and reported areas to true ellipsoidal ground `m²` (`QgsDistanceArea`); geographic layers (WGS 84, ETRS89, NAD83, etc.) and high-distortion projected features (such as large polygons in Web Mercator `EPSG:3857`) automatically project into a feature-centred ellipsoidal Lambert Azimuthal Equal-Area frame.
- **Clean Basic / Advanced Interface:**
  - **Basic tab** (**Plugins toolbar** icon & **Vector → Divide Polygon**): Pick a loaded polygon layer **or open a polygon file directly from disk (`…`)**, choose **Equal parts (`N`)** or **Target area**, choose **2D Compact Grid** or **1D Parallel Strips**, preview on the map canvas, and write to a temporary layer or file (existing multi-layer GeoPackages keep their other layers intact).
  - **Advanced tab:** Fixed cut angle, target-area sizing rule (`Target` / `Max` / `Min`), concave bend zones, 4-way grid alignment, metric block overlap, and output attribute options.
  - **Processing Toolbox** (**Divide Polygon → Divide Polygons**): Mirrors the same Basic and collapsible Advanced parameter layout for Model Designer, Batch Processing, and PyQGIS.

---

## Output Attributes

By default, output layers stay clean and minimal — preserving source attributes (optional) plus two Shapefile-safe (`<= 10` char) fields:

| Field | Always Added | Description |
|---|:---:|---|
| `pd_part` | ✅ | 1-based part number within the source polygon |
| `pd_area_m2` | ✅ | True ellipsoidal ground area of the output part (`m²`) |
| `pd_src_fid` | Optional *(Advanced)* | Source feature ID |
| `pd_zone` | Optional *(Advanced)* | Orientation zone index (1-based) |
| `pd_targ_m2` | Optional *(Advanced)* | Ideal equal-share area (`A / N`, in `m²`) |
| `pd_err_pct` | Optional *(Advanced)* | Relative deviation from the ideal equal share `A / N` (`%`) |
| `pd_angle` | Optional *(Advanced)* | Cut orientation angle (`degrees`) |
| `pd_compact` | Optional *(Advanced)* | Polsby–Popper compactness index (`0–1`) |

---

## Output Style

Output layers added to the map (from the dialog or the Processing Toolbox) are drawn with the built-in **Edge Tint** style. It's an unfilled, cadastral-plan look based on the coloured boundary ribbons of hand-tinted maps, so imagery stays visible inside every part.

![Edge Tint output style on light and dark imagery](assets/output_style.png)

- **Edge ribbon:** each part has a band of its own colour drawn *inside* its boundary, so neighbouring parts sit side by side and never overprint each other.
- **Edge wash:** a soft tint of the part colour that fades out about 3.5 mm into the cell.
- **Cased cut lines:** a fine dark line over a translucent white casing, readable on dark and bright imagery.
- **Part labels:** `pd_part` in one neutral slate with a white halo (7.5–11 pt), skipped when they don't fit.
- **Corner nodes:** small survey-style vertex dots in close-up views.
- **Colour:** the first nine colours of the lightness-balanced Tableau 10 palette (as in d3 `schemeTableau10`, grey omitted), cycled by `pd_part`. Consecutive parts always differ, and part *k* gets the same colour in every run.
- **Level of detail:** each part's on-screen size is computed from `pd_area_m2` and the map scale, so this works in any CRS. As cells shrink, the nodes, the wash, the labels and finally the ribbons drop out. A dense grid seen from far away reads as a clean single-tone mesh.

To keep the QGIS default style for a Processing run, untick **Style the loaded output layer** under *Advanced Parameters* (`"APPLY_STYLE": False` in PyQGIS). You can apply the style to any Divide Polygon output from the Python console:

```python
from divide_polygon.core.styling import apply_output_style
apply_output_style(iface.activeLayer())  # optional: part_field=, area_field=, labels=False
```

---

## Installation

### From QGIS Plugin Manager / ZIP (QGIS 3.22+ and QGIS 4.x)

1. Build the plugin package (or download the latest release ZIP):
   ```bash
   python tools/build_qgis_plugin.py
   ```
2. In QGIS, open **Plugins → Manage and Install Plugins… → Install from ZIP** and select `dist/divide_polygon.zip`.
3. Enable **Divide Polygon** in the **Installed** tab.

### Direct Local Install (Developers)

```bash
python tools/build_qgis_plugin.py --install
```

This copies `qgis_plugin/divide_polygon/` directly into your detected QGIS 3 / QGIS 4 user profile(s).

---

## Usage

### Interactive Dialog
1. Click the **Divide Polygon** icon on the upper **Plugins toolbar** (or **Vector → Divide Polygon**).
2. Choose a loaded polygon layer — or click **`…`** to select a polygon file directly from disk (`.gpkg`, `.shp`, `.geojson`, `.kml`, etc.).
3. Pick **Equal parts (`N`)** or **Target area** (`m²`, `ha`, `km²`, `ac`, `ft²`, `mi²`) and **2D Compact Grid** or **1D Parallel Strips**.
4. *(Optional)* Open the **Advanced** tab for fixed angle, sizing rule, bend zones, 4-way junction alignment, overlap, or diagnostic fields.
5. Click **Preview on Map** to inspect the cuts, then **Run & Create Layer**.

### PyQGIS / Processing Toolbox

```python
import processing

result = processing.run(
    "divide_polygon:divide_polygons",
    {
        "INPUT": "parcels.gpkg",
        "MODE": 0,                  # 0 = Equal parts (N), 1 = Target area
        "PARTS": 12,
        "LAYOUT": 0,                # 0 = 2D Compact Grid, 1 = 1D Parallel Strips
        "AUTO_ANGLE": True,
        "CONCAVE_ZONES": True,
        "EXACT_ZONES": True,
        "ALIGN_CUTS": False,
        "OVERLAP_M": 0.0,
        "KEEP_ATTRS": True,
        "INCLUDE_DIAGNOSTICS": False,
        "OUTPUT": "memory:",
    },
)
divided_layer = result["OUTPUT"]
```

---

## Project Structure

```text
Divide Polygon/
├── assets/                          # README icon, benchmark charts & output style preview
├── qgis_plugin/divide_polygon/      # Self-contained QGIS 3 & 4 plugin package
│   ├── core/
│   │   ├── geodesy.py               # Ellipsoidal LAEA & Karney n^6 Transverse Mercator
│   │   ├── geometry.py              # Green's-theorem area, split_axis, dissolve, snapping
│   │   ├── engine.py                # 2D grid, 1D strips, auto-angle, exact bend zones
│   │   ├── units.py                 # Metric & imperial area unit conversions
│   │   ├── qgis_adapter.py          # QgsGeometry/CRS bridge & attribute schema
│   │   └── styling.py               # "Edge Tint" output style (symbol, labels, level of detail)
│   ├── processing/                  # QgsProcessingProvider & DividePolygonsAlgorithm
│   ├── ui/                          # Qt5/Qt6 shims & Basic/Advanced preview dialog
│   ├── plugin.py                    # Toolbar, Vector menu & Processing registration
│   ├── metadata.txt                 # QGIS Plugin Repository metadata
│   ├── LICENSE                      # GNU GPL v3.0 text
│   └── THIRD_PARTY_NOTICES.md       # Third-party license & scientific attributions
├── tests/
│   ├── test_engine.py               # Pure-Python analytical engine unit & fuzz tests
│   └── test_qgis_plugin.py          # Live QGIS end-to-end plugin & Processing tests
├── tools/
│   └── build_qgis_plugin.py         # Validator, ZIP packager & QGIS profile installer
├── LICENSE                          # GNU GPL v3.0 text
├── THIRD_PARTY_NOTICES.md           # Third-party notices & references
└── requirements-dev.txt             # Dev dependencies (pytest)
```

---

## Development & Testing

```bash
# 1. Pure-Python analytical engine tests (no QGIS required)
pip install -r requirements-dev.txt
pytest tests/test_engine.py

# 2. Live QGIS end-to-end tests (Processing Toolbox, WGS 84, EPSG:3857, holes, MultiPolygons)
python-qgis tests/test_qgis_plugin.py

# 3. Validate and package dist/divide_polygon.zip (--strict checks publish readiness)
python tools/build_qgis_plugin.py --strict
```

---

## Credits & License

- Released under the **GNU General Public License v3.0 or later** — see [LICENSE](LICENSE).
- Third-party license notices (including the MIT/X11 notice for GeographicLib's adapted Transverse Mercator auxiliary helpers) and scientific references (Snyder 1987, Karney 2011, Andrew 1979, Freeman & Shapira 1975, Polsby & Popper 1991) are documented in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Plugin names referenced in the benchmark section (`SplitPolygon`, `Smart Geometry Splitter`, `Equalyzer`, and `Polygon Divider` / `RFCL-PolygonDivider`) belong to their respective authors and are cited solely for factual comparison.
