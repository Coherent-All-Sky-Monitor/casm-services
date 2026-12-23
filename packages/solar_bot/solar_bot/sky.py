"""Beam and Sun coordinates for the figure header, in the casm-candidate format."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

DEG = "\N{DEGREE SIGN}"


@lru_cache(maxsize=4)
def _h5_pointings(path: str):
    import h5py
    with h5py.File(path, "r") as f:
        return f["pointings/alt_deg"][()], f["pointings/az_deg"][()]


def _from_h5(path: str, utc: datetime, beam: int, w) -> dict:
    alt, az = _h5_pointings(path)
    ra, dec = w.altaz_to_radec(float(alt[beam]), float(az[beam]), utc)
    return {"weights_id": Path(path).name, "alt_deg": float(alt[beam]), "az_deg": float(az[beam]),
            "ra_deg": ra, "dec_deg": dec}


def coord_line(t: float, stream: str, response: float | None = None,
               weights_h5: str | None = None) -> tuple[str, dict]:
    """('beam 183: alt 36.0°  az 199.2°', sky): the figure line; sky also holds RA/Dec.

    For the IB the line gives the Sun's alt/az. The sky dict also carries the Sun's
    position and the beam response for the record.

    The beam pointing comes from the weights live at t (casm_t2 weights registry), else
    from weights_h5 when given (offline runs over data older than the registry);
    'pointing unknown' otherwise. Never raises.
    """
    utc = datetime.fromtimestamp(t, timezone.utc)
    try:
        from casm_t2 import weights_registry as w
    except ImportError:
        return "pointing unavailable (casm_t2 not installed)", {}
    sky: dict = {}
    try:
        sky["sun_alt_deg"], sky["sun_az_deg"] = w.sun_altaz(utc)
        sun = f"Sun: alt {sky['sun_alt_deg']:.1f}{DEG}  az {sky['sun_az_deg']:.1f}{DEG}"
    except Exception:
        sun = "Sun position unavailable"
    if response is not None:
        sky["sun_response"] = round(float(response), 3)
    if stream == "IB":
        return f"incoherent beam   {sun}", sky
    else:
        beam = int(stream.split()[1])
        try:
            s = w.default_registry().sky_for(utc, beam)
        except Exception:
            s = None
        if not s and weights_h5:
            try:
                s = _from_h5(weights_h5, utc, beam, w)
            except Exception:
                s = None
        if not s:
            line = f"beam {beam}: pointing unknown (no weights registered for the event time)"
        else:
            sky.update(beam=beam, weights_id=s["weights_id"], alt_deg=s["alt_deg"], az_deg=s["az_deg"],
                       ra_deg=s.get("ra_deg"), dec_deg=s.get("dec_deg"))
            line = f"beam {beam}: alt {s['alt_deg']:.1f}{DEG}  az {s['az_deg']:.1f}{DEG}"     # RA/Dec stay in sky
    return line, sky
