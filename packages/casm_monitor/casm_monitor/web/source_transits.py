"""Read-only fixed transit beams from bounded, native cached visibilities.

Apply the current ledger calibration at native channels, one beam per
polarization. No solve, voltage/filterbank read, acquisition or persistent write.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import numpy as np
from fastapi import HTTPException

from ..collectors import rowmap
from ..collectors.vis import DT_S, STREAM_FULL
from ..observation import file_identity
from ..vis_ops import block_mean
from .science import select_layout
from .science_array import _LOCK, finite_list, image_tile
from .science_transit import calibration_catalog, native_inputs
from .vis import VisStore, _shard_meta_times

SOURCES = {'sun': 'Sun', 'cyg_a': 'Cyg A', 'cas_a': 'Cas A', 'tau_a': 'Tau A'}
HALF_WINDOW = 7200
MAX_DAYS = 7
MAX_TRANSITS = 3
MAX_ANTENNAS = 64  # one polarization of the correlator
# One read of a window. Each holds the display-cube lock shared with
# Visibilities, so a short read keeps that page from waiting.
READ_BYTES = 128 * 1024**2
FIGURE_VERSION = 'stationary-cross-power-v4-per-pol'
_CACHE: OrderedDict[tuple, dict] = OrderedDict()
_TRANSIT_LOCK = threading.Lock()


def source_key(query: str) -> str | None:
    name = query.strip().lower().replace('-', '').replace('_', '').replace(' ', '')
    return {'sun': 'sun', 'cyga': 'cyg_a', 'cygnusa': 'cyg_a',
            'casa': 'cas_a', 'cassiopeiaa': 'cas_a',
            'taua': 'tau_a', 'taurusa': 'tau_a'}.get(name)


@lru_cache(maxsize=128)
def transit_time(source: str, day: str) -> float:
    from casm_vis_analysis.calibration_checks import transit_center
    if source not in SOURCES:
        raise HTTPException(404, 'Unknown visibility source')
    try:
        parsed = datetime.strptime(day, '%Y-%m-%d')
        if parsed.strftime('%Y-%m-%d') != day:
            raise ValueError()
    except ValueError:
        raise HTTPException(400, 'Use a YYYY-MM-DD UTC transit date')
    return transit_center(source, day)


def calibration(settings):
    """The deployed calibration with its solution files, one per polarization.

    The ledger names one file. ``..._pol0.h5`` has its partner ``..._pol1.h5``
    beside it. A file without that ending is one solution for the array."""
    found = calibration_catalog(settings)
    if not found:
        return None
    item = {**found[0], 'name': Path(found[0]['path']).name}
    first = Path(item['path'])
    if not first.name.endswith('_pol0.h5'):
        return {**item, 'files': [dict(pol=None, **{k: item.get(k) for k in ('path', 'size', 'mtime_ns')})]}
    files = [dict(pol=1, **file_identity(first))]
    second = first.with_name(first.name.removesuffix('_pol0.h5') + '_pol1.h5')
    if second.is_file():
        files.append(dict(pol=2, **file_identity(second)))
        item['name'] += ' and _pol1.h5'
    return {**item, 'files': files}


def transit_layout(settings, t0, t1):
    """``(layout, refusal)`` of a window; one of them is None.

    Before the rebuild it is the dated layout. From the rebuild on it is the
    array layout: the provisional input map has no antenna names. The store
    names inputs by packet index, so ``cal.readers_use_corr_input``, which
    guards the readers of visibility files, does not apply here."""
    rebuilt = rowmap.rebuild_ts(settings)
    if rebuilt is None or t1 < rebuilt:
        return select_layout(t0, t1), None
    path = settings.layout_csv
    if not path.is_file() or not rowmap.layout_describes_rebuild(path, rebuilt):
        return None, rowmap.NO_LAYOUT
    path = path.resolve()
    date = re.search(r'\d{4}-\d{2}-\d{2}', path.name)[0]
    if t0 < max(rebuilt, datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp()):
        return None, f'The array layout is valid from {date} (UTC).'
    return dict(id=path.name, date=date, path=str(path)), None


def pol_mappings(layout, cal):
    """``[(pol, AntennaMapping, calibration file)]``, pol 1 and pol 2; one
    entry with pol None on a layout of one polarization."""
    from casm_io.correlator.mapping import AntennaMapping
    mapping = AntennaMapping.load(layout['path'])
    pols = {pol + 1: mapping.for_pol(pol) for pol in mapping.pols} or {None: mapping}
    files = {f['pol']: f for f in cal['files']}
    if set(pols) != set(files):
        def names(keys):
            return ' and '.join('one polarization' if p is None else f'pol {p}' for p in keys)
        raise HTTPException(409, f'The deployed calibration is for {names(files)}, the array layout has {names(pols)}.')
    return [(pol, pols[pol], files[pol]) for pol in pols]


def catalog(settings, reader, source: str) -> dict:
    if source not in SOURCES:
        raise HTTPException(404, 'Unknown visibility source')
    cal = calibration(settings)
    clause, args = rowmap.epoch_sql(settings)
    span = reader.query('SELECT MIN(t0) AS t0, MAX(t1) AS t1 FROM shards WHERE stream=?' + clause, (STREAM_FULL, *args))
    rows = []
    coverage = None
    refusals = []
    if span and span[0]['t0'] is not None:
        first, last = float(span[0]['t0']), float(span[0]['t1'])
        coverage = dict(t0=first, t1=last, stream=STREAM_FULL)
        day = datetime.fromtimestamp(last, timezone.utc).date()
        store = VisStore(settings, reader)
        for offset in range(MAX_DAYS):
            date = (day - timedelta(days=offset)).isoformat()
            peak = transit_time(source, date)
            if peak + HALF_WINDOW < first:
                break
            # Publish finished four-hour windows, not an ever-changing live beam.
            if peak + HALF_WINDOW > last:
                continue
            shards = store.shards.list(STREAM_FULL, t0=peak-HALF_WINDOW, t1=peak+HALF_WINDOW)
            times = sorted({t for r in shards for t in _shard_meta_times(r)
                            if peak-HALF_WINDOW <= t <= peak+HALF_WINDOW})
            # Without data at the transit the figure cannot show a crossing.
            if len(times) >= 3 and times[0] <= peak <= times[-1]:
                try:
                    layout, refusal = transit_layout(settings, peak-HALF_WINDOW, peak+HALF_WINDOW)
                except HTTPException:
                    continue  # window straddles a dated layout boundary
                if refusal:
                    refusals.append(refusal)
                    continue
                signature = json.dumps([FIGURE_VERSION, source, date, cal,
                                        file_identity(layout['path'])], sort_keys=True)
                rows.append(dict(date=date, transit_unix=peak, t0=times[0], t1=times[-1],
                                 cache_key=hashlib.sha256(signature.encode()).hexdigest(),
                                 samples=len(times), partial=times[0] > peak-HALF_WINDOW+DT_S
                                 or times[-1] < peak+HALF_WINDOW-DT_S))
                if len(rows) == MAX_TRANSITS:
                    break
    out = dict(kind='visibility_beam', state='ready' if rows and cal else 'unavailable',
               source=source, name=SOURCES[source], calibration=cal, transits=rows,
               coverage=coverage, window_hours=2*HALF_WINDOW/3600, max_days=MAX_DAYS,
               beam_mode='stationary_transit', max_transits=MAX_TRANSITS,
               completed_windows_only=True)
    if refusals:
        out['layout_note'] = f'{refusals[0]} {len(refusals)} transit(s) are not listed.'
    return out


def beam_spectrum(data, mapping, cal, pointing):
    """Native signed cross-power of a beam fixed at ``pointing`` (alt, az in
    degrees); flagged channels keep their frequency positions.

    ``2 Re sum_{i<j} w_i conj(w_j) V_ij exp(-2 pi i f b_ij.s / c)``, the sum of
    ``casm_vis_analysis.beam_power_vs_time`` for a fixed pointing. That
    function computes the phases again for every integration; those of a fixed
    beam do not change, and with 630 baselines they take longer than the read."""
    from casm_io.constants import C_LIGHT_M_S
    freq = np.asarray(data['freq_mhz'])
    cf = np.asarray(cal.frequencies_hz)/1e6
    good = np.asarray(cal.flags, dtype=bool)
    weights = np.asarray(cal.weights)
    if (freq.ndim != 1 or len(freq) < 2 or cf.shape != freq.shape
            or good.shape != freq.shape or weights.shape != (len(cal.ant_ids), len(freq))
            or not np.isfinite(cf).all()):
        raise HTTPException(409, 'Calibration requires matching native frequency, flag and antenna-weight arrays')
    if cf[0] < cf[-1]:
        cf, good, weights = cf[::-1], good[::-1], weights[:, ::-1]
    if not np.allclose(cf, freq, atol=1e-5, rtol=0):
        raise HTTPException(409, 'Calibration channels do not match the native visibility cache')
    good = good & np.isfinite(weights).all(axis=0)
    if np.count_nonzero(good) < 2:
        raise HTTPException(409, 'Calibration has fewer than two usable channels')
    # Antennas in the order of the stored triangle, so every pair is V_ij with i < j.
    order = np.argsort([mapping.vis_index(int(a)) for a in cal.ant_ids])
    table = mapping.dataframe.set_index('antenna_id')
    positions = table.loc[[int(cal.ant_ids[k]) for k in order], ['x_m', 'y_m', 'z_m']].to_numpy(float)
    alt, az = np.deg2rad(pointing)
    toward = np.array([np.sin(az)*np.cos(alt), np.cos(az)*np.cos(alt), np.sin(alt)])
    phase = 2*np.pi*np.outer(positions @ toward/C_LIGHT_M_S, freq*1e6)
    steer = np.where(good, weights[order], 0)*np.exp(1j*phase)
    first, second = np.triu_indices(len(order))
    cross = np.flatnonzero(first != second)
    pair = (steer[first[cross]]*steer[second[cross]].conj()).astype(np.complex64)
    vis = np.asarray(data['vis'])
    power = np.full((len(vis), len(freq)), np.nan)
    # Negative values are real measurements: no abs().
    for t in range(len(vis)):
        v = vis[t].T[cross]
        power[t] = 2*np.sum(pair.real*v.real - pair.imag*v.imag, axis=0, dtype=float)
    power[:, ~good] = np.nan
    return power, good


def window_spectrum(settings, reader, mapping, ants, cal, pointing, rows, t0, t1):
    """Stream a four-hour window in bounded native reads, retaining only power."""
    stamps = sorted({t for row in rows for t in _shard_meta_times(row) if t0 <= t <= t1})
    if not 3 <= len(stamps) <= 110:
        raise HTTPException(400, 'Transit requires 3–110 native integrations in the four-hour window')
    parts, times, used = [], [], {}
    total_bytes = 0
    freq = good = None
    # At most 26 integrations or READ_BYTES in one read, at least three.
    most = max(3, min(26, READ_BYTES // (3072*8*(len(ants)*(len(ants)+1)//2))))
    groups = min(int(np.ceil(len(stamps)/most)), len(stamps)//3)
    for group in np.array_split(stamps, groups):
        # The array-overview read lock: no simultaneous large display cubes.
        with _LOCK:
            data, compact, shards, size = native_inputs(reader, mapping, ants, float(group[0]), float(group[-1]),
                                                        settings, preserve_missing=True)
            if not np.isfinite(compact.dataframe[['x_m','y_m','z_m']].to_numpy()).all():
                raise HTTPException(409, 'Dated layout has missing antenna positions')
            power, mask = beam_spectrum(data, compact, cal, pointing)
            axis, stamped = np.asarray(data['freq_mhz']), np.asarray(data['time_unix'])
            del data, compact
        if freq is not None and (not np.array_equal(freq, axis) or not np.array_equal(good, mask)):
            raise HTTPException(409, 'Native channel axis or calibration mask changed across the window')
        freq, good = axis, mask
        parts.append(power)
        times.append(stamped)
        total_bytes += size
        used.update((r['id'],r) for r in shards)
        time.sleep(.005)  # a page that waits for the lock gets it before the next read
    times = np.concatenate(times)
    if np.any(np.diff(times) <= 0):
        raise HTTPException(409, 'Overlapping native integrations across transit chunks')
    return np.concatenate(parts), good, times, freq, list(used.values()), total_bytes


def snapshot(settings, reader, source: str, day: str, calibration_id: str) -> dict:
    from bf_weights_generator import load_calibration_weights
    from casm_vis_analysis.sources import source_altaz
    peak = transit_time(source, day)
    # Only allow the current catalogue, never user-supplied paths or a quiet
    # fallback to a different calibration after a deployment changes.
    item = calibration(settings)
    if item is None or item['id'] != calibration_id:
        raise HTTPException(409, 'Current calibration changed or is unavailable; refresh source history')
    if any(f['size'] > 32 * 1024**2 for f in item['files']):
        raise HTTPException(400, 'Calibration exceeds the 32 MiB metadata limit')
    t0, t1 = peak-HALF_WINDOW, peak+HALF_WINDOW
    layout, refusal = transit_layout(settings, t0, t1)
    if refusal:
        raise HTTPException(409, refusal)
    identity = file_identity(layout['path'])
    rows = VisStore(settings, reader).shards.list(STREAM_FULL, t0=t0, t1=t1)
    if not rows:
        raise HTTPException(404, 'Native visibility cache unavailable for this transit')
    key = (str(settings.store_root), source, day, json.dumps([item, identity], sort_keys=True),
           tuple((r['id'], r['t1']) for r in rows))
    if key in _CACHE:
        return _CACHE[key]
    # One transit at a time; a second request for it finds it in the cache.
    with _TRANSIT_LOCK:
        if key in _CACHE:
            return _CACHE[key]
        altitude, azimuth = source_altaz(source, np.array([peak]))
        pointing = (float(altitude[0]), float(azimuth[0]))
        pols, shard_ids, read_bytes = [], set(), 0
        for pol, mapping, solution in pol_mappings(layout, item):
            cal = load_calibration_weights(solution['path'])
            ants = list(map(int, cal.ant_ids))
            wired = set(mapping.dataframe.loc[mapping.dataframe.functional == 1, 'antenna_id'].astype(int))
            if not 2 <= len(ants) <= MAX_ANTENNAS or len(set(ants)) != len(ants) or not set(ants) <= wired:
                raise HTTPException(409, 'All calibration antennas must be distinct and wired in the dated layout; no silent subset')
            power, good, times, freq, used, size = window_spectrum(
                settings, reader, mapping, ants, cal, pointing, rows, t0, t1)
            if not np.isfinite(power).any():
                raise HTTPException(404, 'No complete calibrated cross-baseline samples for this transit')
            preview = block_mean(power, 128)
            # Same native-channel mean as the maintained beam API, not a mean of
            # display bins (which can contain different numbers of good channels).
            # A missing good-channel measurement leaves a gap, not a changed band.
            broadband = np.mean(power[:, good], axis=1)
            shard_ids.update(r['id'] for r in used)
            read_bytes += size
            pols.append(dict(pol=pol, antenna_ids=ants, samples=len(times), calibration=Path(solution['path']).name,
                             t0=float(times[0]), t1=float(times[-1]), integration_s=DT_S, freq_mhz=freq.tolist(),
                             tile=image_tile(preview, times, 'real'),
                             preview=dict(time_unix=times.tolist(), freq_mhz=block_mean(freq,128).tolist(),
                                          cross_power=finite_list(preview)),
                             light_curve=dict(time_unix=times.tolist(), cross_power=finite_list(broadband),
                                              channels=int(good.sum()),
                                              freq_range_mhz=[float(freq[good].min()), float(freq[good].max())])))
        unchanged = all(file_identity(f['path']) == {k: f[k] for k in ('path', 'size', 'mtime_ns')} for f in item['files'])
        if not unchanged or file_identity(layout['path']) != identity:
            raise HTTPException(409, 'Calibration or layout changed during the read; refresh source history')
        first, last = min(p['t0'] for p in pols), max(p['t1'] for p in pols)
        result = dict(source=source, name=SOURCES[source], date=day, transit_unix=peak, pols=pols,
                      beam_mode='stationary_transit', window_hours=2*HALF_WINDOW/3600,
                      pointing=dict(alt_deg=pointing[0], az_deg=pointing[1], time_unix=peak),
                      partial=bool(first > t0+DT_S or last < t1-DT_S), calibration=item,
                      details=dict(beam='Stationary at the source transit alt/az; signed cross-only power, autos excluded',
                                   units='Calibration-weighted correlator counts, not Jy',
                                   calibration_policy='Current ledger calibration applied to every displayed date, not the calibration deployed on that date',
                                   background='No static or off-source subtraction',
                                   averaging='Calibration and beamforming at native channels, then frequency-only display averaging to 128 bins',
                                   light_curve='Equal-weight mean over the fixed set of usable native channels; no time smoothing; missing good channels leave null samples',
                                   pointing='Fixed geometric phasing plus the current calibration; not a replay of uploaded quantized hardware weights',
                                   window='±2 hours around transit; native reads in groups of at most 26 integrations; no raw archive fallback',
                                   gaps='Missing baselines propagate to missing beam samples; no antenna substitution or file-boundary exclusion',
                                   native_channels=len(freq), layout={**layout, **identity},
                                   stream=STREAM_FULL, shard_ids=sorted(shard_ids), selected_read_bytes=read_bytes))
        _CACHE[key] = result
        while len(_CACHE) > 12:
            _CACHE.popitem(last=False)
        return result
