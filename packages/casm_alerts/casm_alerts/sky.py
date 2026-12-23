"""Where an alert was in the CASM sky: altitude, nearest live beam, sky-map fraction."""
from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from importlib import resources

import numpy as np
from astropy.utils import iers
from casm_t2 import weights_registry as wr

logger = logging.getLogger(__name__)
# The service must not depend on an IERS download; the packaged table is good to far
# better than a beam width.
iers.conf.auto_download = False
iers.conf.auto_max_age = None


@dataclass
class View:
    alt_deg: float | None = None
    az_deg: float | None = None
    beam: int | None = None              # nearest pointing of the weights live at the event time
    beam_sep_deg: float | None = None
    sky_fraction: float | None = None    # gravitational waves: probability above the altitude limit
    area90_deg2: float | None = None


def separation_deg(lon1, lat1, lon2, lat2):
    """Great-circle distance, degrees in and out; arrays broadcast."""
    a1, b1, a2, b2 = (np.radians(np.asarray(x, float)) for x in (lon1, lat1, lon2, lat2))
    h = np.sin((b2 - b1) / 2) ** 2 + np.cos(b1) * np.cos(b2) * np.sin((a2 - a1) / 2) ** 2
    return np.degrees(2 * np.arcsin(np.sqrt(np.clip(h, 0, 1))))


def locate(ra_deg: float, dec_deg: float, utc: datetime, registry=None) -> View:
    alt, az = wr.radec_to_altaz(ra_deg, dec_deg, utc)
    v = View(alt_deg=float(alt), az_deg=float(az))
    try:
        p = (registry or wr.default_registry()).pointings_for(utc)
        if p:
            sep = separation_deg(p["az_deg"], p["alt_deg"], az, alt)
            v.beam = int(np.argmin(sep))
            v.beam_sep_deg = float(sep[v.beam])
    except Exception as exc:  # noqa: BLE001 - the beam is a courtesy, the altitude decides
        logger.warning("no beam pointings at %s: %s", utc, exc)
    return v


def skymap_view(fits_bytes: bytes, utc: datetime, min_alt_deg: float) -> View:
    """Probability above ``min_alt_deg`` at ``utc``, and the 90% area, of a
    multi-order HEALPix sky map (columns UNIQ, PROBDENSITY per steradian)."""
    import astropy.units as u
    from astropy.coordinates import AltAz, EarthLocation, SkyCoord
    from astropy.io import fits
    from astropy.time import Time
    from astropy_healpix import healpix_to_lonlat, level_to_nside, uniq_to_level_ipix
    with fits.open(io.BytesIO(fits_bytes)) as h:
        uniq = np.asarray(h[1].data["UNIQ"]).astype(np.int64)
        dens = np.asarray(h[1].data["PROBDENSITY"]).astype(float)
    level, ipix = uniq_to_level_ipix(uniq)
    nside = level_to_nside(level)
    area = 4 * np.pi / (12.0 * nside.astype(float) ** 2)
    prob = dens * area
    total = prob.sum()
    if not np.isfinite(total) or total <= 0:
        raise ValueError("sky map carries no probability")
    lon, lat = healpix_to_lonlat(ipix, nside, order="nested")
    loc = EarthLocation(lat=wr.OVRO_LAT_DEG * u.deg, lon=wr.OVRO_LON_DEG * u.deg, height=wr.OVRO_ALT_M * u.m)
    t = Time(utc.astimezone(timezone.utc).replace(tzinfo=None))
    alt = SkyCoord(lon, lat).transform_to(AltAz(obstime=t, location=loc)).alt.deg
    order = np.argsort(dens)[::-1]
    k = int(np.searchsorted(np.cumsum(prob[order]) / total, 0.9)) + 1
    return View(sky_fraction=float(prob[alt >= min_alt_deg].sum() / total),
                area90_deg2=float(area[order][:k].sum() * np.degrees(1.0) ** 2))


@lru_cache(maxsize=1)
def magnetars() -> list[tuple[str, float, float]]:
    text = resources.files("casm_alerts").joinpath("data/magnetars.csv").read_text()
    rows = csv.DictReader(line for line in text.splitlines() if not line.startswith("#"))
    return [(r["name"], float(r["ra_deg"]), float(r["dec_deg"])) for r in rows]


def match_magnetar(ra_deg: float, dec_deg: float, err_deg: float | None,
                   max_sep_deg: float, max_err_deg: float) -> str | None:
    err = err_deg or 0.0
    if err > max_err_deg:
        return None
    cat = magnetars()
    sep = separation_deg([m[1] for m in cat], [m[2] for m in cat], ra_deg, dec_deg)
    i = int(np.argmin(sep))
    return cat[i][0] if sep[i] <= max(max_sep_deg, 2 * err) else None
