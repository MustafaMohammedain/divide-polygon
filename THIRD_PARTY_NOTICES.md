# Third-Party Notices & Attributions

**Divide Polygon** is licensed under the **GNU General Public License v3.0 or later**
(see `LICENSE`). All original code and vector icon artwork are Copyright (C) 2026
Mustafa Mohammedain.

This project bundles no third-party binary or Python packages. The notices below
document adapted mathematical/algorithmic routines, scientific references, runtime
platforms, and third-party names referenced in documentation.

---

## 1. Adapted Code & Mathematical Algorithms

### GeographicLib (Transverse Mercator — `core/geodesy.py`)

`TransverseMercator` in `qgis_plugin/divide_polygon/core/geodesy.py` implements the
6th-order Krüger series Transverse Mercator projection published in:

> C. F. F. Karney (2011), *"Transverse Mercator with an accuracy of a few nanometers"*,
> *Journal of Geodesy* 85(8): 475–485. https://doi.org/10.1007/s00190-011-0445-3

The conformal-latitude auxiliary helpers (`_tau_prime` and the Newton inverse loop in
`TransverseMercator.inv`) are adapted from the corresponding algorithms in
**GeographicLib** by Charles F. F. Karney, released under the MIT/X11 License (which is
compatible with GNU GPL v3.0 or later):

```text
Copyright (c) 2008-2025, Charles Karney

Permission is hereby granted, free of charge, to any person obtaining a copy of this
software and associated documentation files (the "Software"), to deal in the Software
without restriction, including without limitation the rights to use, copy, modify,
merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to the following
conditions:

The above copyright notice and this permission notice shall be included in all copies
or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED,
INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A
PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT
HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE
OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

---

## 2. Scientific & Public-Domain References

The following classical published mathematical formulas and algorithms are implemented
from scratch in pure Python:

- **Ellipsoidal Lambert Azimuthal Equal-Area (`LocalEqualAreaFrame` in `core/geodesy.py`):**
  J. P. Snyder (1987), *Map Projections — A Working Manual*, U.S. Geological Survey
  Professional Paper 1395, pp. 182–190 (U.S. Government publication, public domain).
- **Monotone Chain Convex Hull (`convex_hull` in `core/geometry.py`):**
  A. M. Andrew (1979), *"Another efficient algorithm for convex hulls in two dimensions"*,
  *Information Processing Letters* 9(5): 216–219.
- **Minimum-Area Enclosing Rectangle (`min_rect` in `core/geometry.py`):**
  H. Freeman & R. Shapira (1975), *"Determining the minimum-area encasing rectangle for
  an arbitrary closed curve"*, *Communications of the ACM* 18(7): 409–413.
- **Polsby–Popper Compactness Index (`polsby_popper` in `core/geometry.py`):**
  D. D. Polsby & R. D. Popper (1991), *"The Third Criterion: Compactness as a Procedural
  Safeguard Against Partisan Gerrymandering"*, *Yale Law & Policy Review* 9(2): 301–353.

---

## 3. Runtime Platforms (Not Bundled)

Divide Polygon integrates with the user's existing QGIS environment and uses its public
APIs without bundling any of these libraries:

- **QGIS / PyQGIS** — GNU General Public License v2.0 or later (QGIS Development Team)
- **Qt / PyQt5 / PyQt6**, **PROJ**, and **GEOS** — provided by the QGIS installation

---

## 4. Third-Party Plugin Names in Benchmarks

The benchmark tables and charts in `README.md` reference independent QGIS plugins
(`SplitPolygon`, `Smart Geometry Splitter`, `Equalyzer`, and `Polygon Divider` /
`RFCL-PolygonDivider`) solely for factual performance and accuracy comparison. All names
and trademarks belong to their respective authors; no code from those plugins is used in
Divide Polygon.
