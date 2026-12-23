"""
Source resolution and coordinate transforms for tracking beams.

Named sources resolve via ``bf_weights_generator.plot_transit.KNOWN_SOURCES``
(Sun, Tau-A, Crab, Cas-A, Cyg-A, Vir-A, B0329+54). RA/Dec -> alt/az uses astropy
(full precession/nutation/refraction-free apparent altaz) with a fast fallback to
``bf_weights_generator.coordinates`` when astropy is unavailable.

All times are Unix seconds (UTC). UTC strings use the beamformer convention
``%Y-%m-%d-%H:%M:%S`` (matching ``weights_deploy`` and ``UpdatingWeights``).
"""

from __future__ import annotations

import time as _time
import warnings
from datetime import datetime, timezone
from typing import Tuple

import numpy as np

from bf_weights_generator.config import OVRO_LAT_DEG, OVRO_LON_DEG, OVRO_ALT_M

UTC_FMT = "%Y-%m-%d-%H:%M:%S"


# ── time helpers ────────────────────────────────────────────────────────────

def parse_utc(s: str) -> float:
    """Parse a ``%Y-%m-%d-%H:%M:%S`` UTC string (or 'now') to a Unix timestamp."""
    if s is None or str(s).strip().lower() == "now":
        return _time.time()
    dt = datetime.strptime(str(s), UTC_FMT).replace(tzinfo=timezone.utc)
    return dt.timestamp()


def format_utc(unix_time: float) -> str:
    """Format a Unix timestamp as a ``%Y-%m-%d-%H:%M:%S`` UTC string."""
    return datetime.fromtimestamp(float(unix_time), tz=timezone.utc).strftime(UTC_FMT)


# ── source resolution ───────────────────────────────────────────────────────

def resolve_source(name: str) -> Tuple[float, float]:
    """Resolve a named source to (ra_deg, dec_deg) in ICRS/J2000.

    Uses the same catalogue the transit plotter uses, so names stay consistent
    across tools. Raises KeyError-style ValueError on unknown names.
    """
    from bf_weights_generator.plot_transit import KNOWN_SOURCES

    key = str(name).strip().lower()
    if key not in KNOWN_SOURCES:
        known = ", ".join(sorted(KNOWN_SOURCES))
        raise ValueError(f"unknown source {name!r}; known sources: {known}")
    coord = KNOWN_SOURCES[key]
    if coord is None:
        # Some catalogue entries (e.g. the Sun) have no fixed ICRS position.
        raise ValueError(
            f"source {name!r} has no fixed RA/Dec (it is a moving/Solar-System body); "
            f"specify a tracking beam with explicit ra_deg/dec_deg instead"
        )
    return float(coord.ra.deg), float(coord.dec.deg)


# ── coordinate transform ────────────────────────────────────────────────────

def radec_to_altaz(ra_deg: float, dec_deg: float, unix_time: float) -> Tuple[float, float]:
    """Convert ICRS RA/Dec to OVRO horizontal alt/az (degrees) at ``unix_time``.

    Prefers astropy. Falls back to the simplified LST-based transform only when
    astropy is unavailable or an astropy call fails at runtime (e.g. a
    transient IERS fetch). The fallback is approximate (~0.5°). Emit a
    warning when a runtime failure triggers the fallback because an
    incorrect pointing can affect a live tracking beam.
    """
    try:
        from astropy.coordinates import SkyCoord, AltAz, EarthLocation
        from astropy.time import Time
        import astropy.units as u
    except ImportError:
        warnings.warn(
            "astropy not available; using approximate fallback for RA/Dec->alt/az",
            RuntimeWarning, stacklevel=2,
        )
        return _radec_to_altaz_fallback(ra_deg, dec_deg, unix_time)

    try:
        location = EarthLocation(
            lat=OVRO_LAT_DEG * u.deg, lon=OVRO_LON_DEG * u.deg, height=OVRO_ALT_M * u.m
        )
        src = SkyCoord(ra=ra_deg * u.deg, dec=dec_deg * u.deg, frame="icrs")
        frame = AltAz(obstime=Time(float(unix_time), format="unix"), location=location)
        altaz = src.transform_to(frame)
        return float(altaz.alt.deg), float(altaz.az.deg)
    except Exception as e:  # noqa: BLE001 - fail loud, then approximate
        warnings.warn(
            f"astropy alt/az transform failed ({e!r}); using approximate fallback",
            RuntimeWarning, stacklevel=2,
        )
        return _radec_to_altaz_fallback(ra_deg, dec_deg, unix_time)


def _radec_to_altaz_fallback(ra_deg: float, dec_deg: float, unix_time: float) -> Tuple[float, float]:
    """Astropy-free fallback via direction cosines (ENU: l=E, m=N, n=Up).

    ``bf_weights_generator.coordinates.radec_to_direction_cosines`` returns the
    East cosine with hour-angle increasing eastward; OVRO horizontal azimuth
    (0=N, 90=E) needs the East component negated so that a source west of the
    meridian reads az>180°. Negating ``l`` here makes the fallback agree with
    astropy to ~0.5° (the residual is precession/refraction the fallback omits).
    """
    from bf_weights_generator.coordinates import radec_to_direction_cosines

    times = np.atleast_1d(np.asarray([unix_time], dtype=float))
    l, m, n = radec_to_direction_cosines(ra_deg, dec_deg, times)
    l, m, n = float(l[0]), float(m[0]), float(n[0])
    alt = np.rad2deg(np.arcsin(np.clip(n, -1.0, 1.0)))
    az = np.rad2deg(np.arctan2(-l, m)) % 360.0
    return float(alt), float(az)
