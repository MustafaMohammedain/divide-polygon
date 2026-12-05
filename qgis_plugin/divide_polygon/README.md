# Divide Polygon (QGIS 3 & QGIS 4 Plugin)

Fast, analytical equal-area polygon dividing and splitting for **QGIS 3.22+ (Qt5)** and **QGIS 4.x (Qt6)** with zero external dependencies.

## Features

- **2D Compact Grid (default):** Partitions polygons into square-ish equal-area blocks with high Polsby–Popper compactness.
- **1D Parallel Strips:** Slices polygons into equal-area parallel strips at an automatic or user-specified angle.
- **Divide by Count or Area:** Split each feature into `N` equal parts, or by target area in `m²`, `ha`, `km²`, `acres`, `ft²`, or `mi²` (`Target`, `Max`, or `Min` rules under Advanced).
- **Loaded Layer or File from Disk:** Work on any polygon layer already in QGIS (all or selected features), or open a polygon file directly from disk (`.gpkg`, `.shp`, `.geojson`, `.kml`, etc.).
- **Auto-Optimal Angle & Concave Bend Zones:** Aligns cuts to rotated shapes and decomposes L-, U-, and dog-leg corridors with exact-area chord balancing.
- **True Ground Areas in Any CRS:** Handles projected layers (including Web Mercator `EPSG:3857`) and geographic layers (WGS 84, ETRS89, NAD83, etc.) using `QgsDistanceArea` and local ellipsoidal Lambert Azimuthal Equal-Area frames.
- **Live Preview & Processing Toolbox:** Inspect cuts interactively via the **Plugins toolbar** / **Vector → Divide Polygon**, or run **`Divide Polygons`** from the **Processing Toolbox**, Model Designer, Batch Processing, and PyQGIS.

## Output Attributes

By default, output preserves source attributes (optional) and adds two Shapefile-safe fields:

- `pd_part` — 1-based part number within the source feature
- `pd_area_m2` — True ellipsoidal ground area in `m²`

Enable **Add diagnostic fields** (in the **Advanced** tab or Processing **Advanced Parameters**) to also include:

- `pd_src_fid` — Source feature ID
- `pd_zone` — Orientation zone index (1-based)
- `pd_targ_m2` — Ideal equal-share area (`A / N`, in `m²`)
- `pd_err_pct` — Relative area deviation from the ideal equal share `A / N` (`%`)
- `pd_angle` — Cut orientation angle (`degrees`)
- `pd_compact` — Polsby–Popper compactness index (`0–1`)

## License & Notices

Released under the **GNU General Public License v3.0 or later** (`LICENSE`). See `THIRD_PARTY_NOTICES.md` for third-party license notices and scientific references.
