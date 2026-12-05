# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Mustafa Mohammedain
"""Geodesy helpers (pure Python standard library only).

- :class:`LocalEqualAreaFrame` -- ellipsoidal Lambert Azimuthal Equal-Area
  projection centred on a feature. Planar areas in this frame equal true
  ellipsoidal ground areas, which is exactly what an equal-area divider needs.
  Formulas: J. P. Snyder (1987), *Map Projections -- A Working Manual*,
  USGS Professional Paper 1395, pp. 182-190 (US Government work, public domain).
- :class:`TransverseMercator` -- Krueger n^6 series Transverse Mercator after
  C. F. F. Karney (2011), "Transverse Mercator with an accuracy of a few
  nanometers", J. Geodesy 85(8):475-485. The auxiliary-latitude helpers follow
  the published algorithm as also implemented in GeographicLib
  (MIT/X11 License, Copyright (c) Charles Karney); see THIRD_PARTY_NOTICES.md.
"""

from dataclasses import dataclass
import math
from typing import Tuple

D2R = math.pi / 180.0
R2D = 180.0 / math.pi


@dataclass(frozen=True)
class Ellipsoid:
    """Reference ellipsoid parameters."""

    a: float
    inv_f: float

    @property
    def f(self) -> float:
        return 1.0 / self.inv_f

    @property
    def b(self) -> float:
        return self.a * (1.0 - self.f)

    @property
    def e2(self) -> float:
        f = self.f
        return f * (2.0 - f)

    @property
    def e(self) -> float:
        return math.sqrt(self.e2)


WGS84 = Ellipsoid(6378137.0, 298.257223563)


class TransverseMercator:
    """Krueger series Transverse Mercator accurate to sub-nanometre precision."""

    def __init__(
        self,
        ell: Ellipsoid = WGS84,
        lon0: float = 0.0,
        k0: float = 1.0,
        fe: float = 0.0,
        fn: float = 0.0,
    ) -> None:
        self.ell = ell
        self.lon0 = float(lon0)
        self.k0 = float(k0)
        self.fe = float(fe)
        self.fn = float(fn)

        f = ell.f
        n = f / (2.0 - f)
        n2 = n * n
        n3 = n2 * n
        n4 = n3 * n
        n5 = n4 * n
        n6 = n5 * n

        A = ell.a / (1.0 + n) * (1.0 + n2 / 4.0 + n4 / 64.0 + n6 / 256.0)
        self._k0A = self.k0 * A
        self._e = ell.e
        self._e2m = 1.0 - ell.e2

        self._alpha = (
            n / 2.0 - 2.0 * n2 / 3.0 + 5.0 * n3 / 16.0 + 41.0 * n4 / 180.0 - 127.0 * n5 / 288.0 + 7891.0 * n6 / 37800.0,
            13.0 * n2 / 48.0 - 3.0 * n3 / 5.0 + 557.0 * n4 / 1440.0 + 281.0 * n5 / 630.0 - 1983433.0 * n6 / 1935360.0,
            61.0 * n3 / 240.0 - 103.0 * n4 / 140.0 + 15061.0 * n5 / 26880.0 + 167603.0 * n6 / 181440.0,
            49561.0 * n4 / 161280.0 - 179.0 * n5 / 168.0 + 6601661.0 * n6 / 7257600.0,
            34729.0 * n5 / 80640.0 - 3418889.0 * n6 / 1995840.0,
            212378941.0 * n6 / 319334400.0,
        )
        self._beta = (
            n / 2.0 - 2.0 * n2 / 3.0 + 37.0 * n3 / 96.0 - n4 / 360.0 - 81.0 * n5 / 512.0 + 96199.0 * n6 / 604800.0,
            n2 / 48.0 + n3 / 15.0 - 437.0 * n4 / 1440.0 + 46.0 * n5 / 105.0 - 1118711.0 * n6 / 3870720.0,
            17.0 * n3 / 480.0 - 37.0 * n4 / 840.0 - 209.0 * n5 / 4480.0 + 5569.0 * n6 / 90720.0,
            4397.0 * n4 / 161280.0 - 11.0 * n5 / 504.0 - 830251.0 * n6 / 7257600.0,
            4583.0 * n5 / 161280.0 - 108847.0 * n6 / 3991680.0,
            20648693.0 * n6 / 638668800.0,
        )

    def _tau_prime(self, tau: float) -> float:
        tau1 = math.hypot(1.0, tau)
        arg = max(-0.999999999999, min(0.999999999999, self._e * tau / tau1))
        sig = math.sinh(self._e * math.atanh(arg))
        return math.hypot(1.0, sig) * tau - sig * tau1

    def fwd(self, lon: float, lat: float) -> Tuple[float, float]:
        """Project geographic (lon, lat) degrees to (easting, northing) metres."""
        lam = (lon - self.lon0) * D2R
        lat_clamped = max(-89.999999, min(89.999999, lat))
        tau = math.tan(lat_clamped * D2R)
        taup = self._tau_prime(tau)
        cos_lam = math.cos(lam)
        xip = math.atan2(taup, cos_lam)
        etap = math.asinh(math.sin(lam) / math.hypot(taup, cos_lam))
        xi = xip
        eta = etap
        for idx, a_j in enumerate(self._alpha, 1):
            two_j = 2 * idx
            xi += a_j * math.sin(two_j * xip) * math.cosh(two_j * etap)
            eta += a_j * math.cos(two_j * xip) * math.sinh(two_j * etap)
        return (self.fe + self._k0A * eta, self.fn + self._k0A * xi)

    def inv(self, easting: float, northing: float) -> Tuple[float, float]:
        """Unproject (easting, northing) metres to geographic (lon, lat) degrees."""
        xi = (northing - self.fn) / self._k0A
        eta = (easting - self.fe) / self._k0A
        xip = xi
        etap = eta
        for idx, b_j in enumerate(self._beta, 1):
            two_j = 2 * idx
            xip -= b_j * math.sin(two_j * xi) * math.cosh(two_j * eta)
            etap -= b_j * math.cos(two_j * xi) * math.sinh(two_j * eta)
        sinh_etap = math.sinh(etap)
        cos_xip = math.cos(xip)
        taup = math.sin(xip) / math.hypot(sinh_etap, cos_xip)
        lam = math.atan2(sinh_etap, cos_xip)
        tau = taup / self._e2m
        for _ in range(6):
            tp = self._tau_prime(tau)
            dt = (
                (taup - tp)
                * (1.0 + self._e2m * tau * tau)
                / (self._e2m * math.hypot(1.0, tau) * math.hypot(1.0, tp))
            )
            tau += dt
            if abs(dt) < 1.5e-9 * max(1.0, abs(taup)):
                break
        return (self.lon0 + lam * R2D, math.atan(tau) * R2D)


def _wrap180(deg: float) -> float:
    """Wrap an angle difference into [-180, 180)."""
    return (deg + 180.0) % 360.0 - 180.0


class LocalEqualAreaFrame:
    """Ellipsoidal Lambert Azimuthal Equal-Area projection centred on (lon0, lat0).

    Areas measured in this planar frame are true ellipsoidal areas (in metres
    squared), so equal planar areas are equal ground areas. Distances and
    angles are only mildly distorted close to the centre, which keeps cut
    shapes natural for features up to several hundred kilometres across.
    """

    def __init__(
        self,
        lon0: float,
        lat0: float,
        ell: Ellipsoid = WGS84,
        wrap_output: bool = True,
    ) -> None:
        self.lon0 = float(lon0)
        # The oblique formulas are singular exactly at the poles.
        self.lat0 = max(-89.9999, min(89.9999, float(lat0)))
        self.wrap_output = wrap_output
        self._a = ell.a
        self._e2 = ell.e2
        self._e = ell.e
        self._qp = self._q(1.0)
        self._rq = self._a * math.sqrt(0.5 * self._qp)
        sin1 = math.sin(self.lat0 * D2R)
        beta1 = math.asin(max(-1.0, min(1.0, self._q(sin1) / self._qp)))
        self._sb1 = math.sin(beta1)
        self._cb1 = math.cos(beta1)
        m1 = math.cos(self.lat0 * D2R) / math.sqrt(1.0 - self._e2 * sin1 * sin1)
        self._d = self._a * m1 / (self._rq * self._cb1)

    def _q(self, sin_phi: float) -> float:
        e = self._e
        es = e * sin_phi
        return (1.0 - self._e2) * (
            sin_phi / (1.0 - es * es) - (0.5 / e) * math.log((1.0 - es) / (1.0 + es))
        )

    def fwd(self, lon: float, lat: float) -> Tuple[float, float]:
        """Geographic degrees -> local equal-area metres."""
        lam = _wrap180(lon - self.lon0) * D2R
        sin_phi = math.sin(max(-90.0, min(90.0, lat)) * D2R)
        sb = max(-1.0, min(1.0, self._q(sin_phi) / self._qp))
        cb = math.sqrt(max(0.0, 1.0 - sb * sb))
        cl = math.cos(lam)
        den = 1.0 + self._sb1 * sb + self._cb1 * cb * cl
        if den <= 1e-15:  # antipode of the centre: undefined
            raise ValueError("Point is antipodal to the local projection centre.")
        b = self._rq * math.sqrt(2.0 / den)
        x = b * self._d * cb * math.sin(lam)
        y = (b / self._d) * (self._cb1 * sb - self._sb1 * cb * cl)
        return (x, y)

    def inv(self, x: float, y: float) -> Tuple[float, float]:
        """Local equal-area metres -> geographic degrees."""
        d = self._d
        rho = math.hypot(x / d, d * y)
        if rho < 1e-12:
            return (self.lon0, self.lat0)
        ce = 2.0 * math.asin(min(1.0, rho / (2.0 * self._rq)))
        sce = math.sin(ce)
        cce = math.cos(ce)
        q = self._qp * (cce * self._sb1 + d * y * sce * self._cb1 / rho)
        lam = math.atan2(x * sce, d * rho * self._cb1 * cce - d * d * y * self._sb1 * sce)
        lat = self._lat_from_q(q)
        lon = self.lon0 + lam * R2D
        if self.wrap_output:
            lon = _wrap180(lon)
            if lon == -180.0 and self.lon0 > 0.0:
                lon = 180.0
        return (lon, lat)

    def _lat_from_q(self, q: float) -> float:
        """Invert q(phi) by Newton iteration (Snyder eq. 3-16) to full precision."""
        if abs(q) >= self._qp * (1.0 - 1e-15):
            return math.copysign(90.0, q)
        e = self._e
        e2 = self._e2
        phi = math.asin(max(-1.0, min(1.0, 0.5 * q)))
        for _ in range(25):
            s = math.sin(phi)
            c = math.cos(phi)
            es = e * s
            one = 1.0 - es * es
            dphi = (one * one) / (2.0 * c) * (
                q / (1.0 - e2) - s / one + (0.5 / e) * math.log((1.0 - es) / (1.0 + es))
            )
            phi += dphi
            if abs(dphi) < 1e-15:
                break
        return phi * R2D


def geodesic_ring_area_check(lon0: float, lat0: float, lon1: float, lat1: float, ell: Ellipsoid = WGS84) -> float:
    """Exact ellipsoidal area (m^2) of a lon/lat quadrangle (used by tests)."""
    frame = LocalEqualAreaFrame(0.5 * (lon0 + lon1), 0.5 * (lat0 + lat1), ell)
    q1 = frame._q(math.sin(lat0 * D2R))
    q2 = frame._q(math.sin(lat1 * D2R))
    return abs((lon1 - lon0) * D2R) * ell.a * ell.a * abs(q2 - q1) / 2.0
