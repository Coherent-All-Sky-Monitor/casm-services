"""Cached display predictions from deployed geometry, independent of retention."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import time

import numpy as np

from .cache import atomic_json


def passage(result, index, alt, az, day):
    """One contiguous daytime main-lobe interval above half beam-centre power."""
    from bf_weights_generator.plot_transit import _unit_enu
    t = np.asarray(result['times'].unix)
    power = np.asarray(result['response'][index])
    up = np.asarray(result['src_alt']) > 0
    if not up.any():
        return None
    peak = int(np.argmax(np.where(up, power, -np.inf)))
    separation = np.degrees(np.arccos(np.clip(
        _unit_enu(alt, az) @ _unit_enu(result['src_alt'][peak], result['src_az'][peak]), -1, 1)))
    if power[peak] < .5 or separation > 12:
        return None
    above = up & (power >= .5)
    lo = hi = peak
    while lo > 0 and above[lo-1]: lo -= 1
    while hi+1 < len(t) and above[hi+1]: hi += 1
    start, end = float(t[lo]), float(t[hi])
    if lo > 0 and up[lo-1]:
        start = float(t[lo-1]+(.5-power[lo-1])/(power[lo]-power[lo-1])*(t[lo]-t[lo-1]))
    if hi+1 < len(t) and up[hi+1]:
        end = float(t[hi]+(.5-power[hi])/(power[hi+1]-power[hi])*(t[hi+1]-t[hi]))
    return dict(start=start, end=end, peak=float(t[peak]), peak_response=float(power[peak]),
                local_date=day, basis='array_factor_half_power')


@lru_cache(maxsize=16)
def _predict(root, identity, h5_path, beams, day, retention_days):
    folder = Path(root)/'solar'
    path = folder/(hashlib.sha256(identity.encode()).hexdigest()+'.json')
    try:
        saved = json.loads(path.read_text())
        if saved['identity'] == identity:
            return saved['beams']
    except (OSError, ValueError, KeyError):
        pass
    from astropy.utils import iers
    from bf_weights_generator.plot_transit import array_factor_response, _load_array_from_hdf5, _halfpower_extents
    alt, az, positions, freqs = _load_array_from_hdf5(h5_path)
    with iers.conf.set_temp('auto_download', False), iers.conf.set_temp('auto_max_age', None):
        result = array_factor_response(h5_path, 'sun', date=day, time_tz='America/Los_Angeles',
                                       beams=beams, dt_minutes=1, n_freq=48)
    az_width, alt_width = _halfpower_extents(positions, freqs, alt[list(beams)], az[list(beams)],
                                            n_freq=48, step_deg=.1)
    output = {}
    for i, beam in enumerate(beams):
        window = passage(result, i, alt[beam], az[beam], day)
        # A cut that reaches the scan boundary has no measured full width.
        width = lambda v: float(v) if np.isfinite(v) and 0 < v < 79.8 else None
        output[str(beam)] = dict(solar_model_day=day, solar_passages=[window] if window else [],
                                fwhm_az_deg=width(az_width[i]) if alt[beam] < 85 else None,
                                fwhm_alt_deg=width(alt_width[i]))
    atomic_json(path, dict(identity=identity, beams=output))
    for old in folder.glob('*.json'):
        if old.stat().st_mtime < time.time()-retention_days*86400:
            old.unlink(missing_ok=True)
    return output


def predict_today(cfg, product, beams, day):
    """Cache per OVRO date, product, source signature and selected beam set."""
    path = Path(product['h5_path'])
    stat = path.stat()
    beams = tuple(sorted(set(map(int, beams))))
    identity = json.dumps([1, product['product_id'], str(path), stat.st_size, stat.st_mtime_ns, beams, day])
    return _predict(str(cfg.root), identity, str(path), beams, day, cfg.retention_days)
