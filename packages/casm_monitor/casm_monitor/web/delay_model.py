"""Delay model subtracted from fringe-stopped cross-correlations, on request.

The "Delay-subtracted" stage of the calibration notebooks
(``casm_vis_analysis.calibration_checks.phase_stages``): after fringe-stopping
toward a source, each stored cross pair's residual phase is fitted on its
complex time-mean over a fit window around that source's transit, and removed
from every integration shown.

* ``linear`` (``casm_vis_analysis.delay.linear_fit``): coherent-sum search over
  delay, |sum_f m(f) exp(-i 2 pi tau f)| on a 0.5 ns grid to +-1000 ns (capped at
  the channel Nyquist delay), quadratic refinement of the peak, then intercept =
  angle(sum_f m(f) exp(-i slope f)); the values are multiplied by exp(-i (slope f
  + intercept)) over every channel. The search uses the channels with a finite
  time-mean outside 420-430 MHz (``BAD_BAND``, the notebooks' freq_mask). On a
  uniform channel grid the coherence comes from one zero-padded FFT, the same
  sums as linear_fit's phasor matrix (tests compare them). Quality as
  linear_fit: r_squared, peak_to_secondary_ratio and low_quality (r_squared <
  0.7 or ratio < 2), plus ``at_edge`` when the delay is within one first null
  of the band's delay response (18.4 ns for CASM, whatever channels are
  missing) of the search limit. A pair with no finite non-zero channel has no
  fit, and its cells are missing.
* ``phasor`` (``phasor_fit``): phase_k = angle(m(f_k)); the values are
  multiplied by exp(-i phase_k). A channel whose mean is missing or zero has no
  phase, and its cells are missing, never left unchanged.

m(f) is the complex mean of the finite samples of the stored pair after the
night template (when subtracted) and fringe-stopping, missing where a channel
has fewer finite samples than ``night_mean.minimum`` of the window (80% of its
expected integrations). Per stored cross pair the order is night template,
fringe-stop, delay model, all before display conjugation; autocorrelations are
unchanged. A unit-modulus factor leaves |V| unchanged, so the page shows |V|
from the strips without the delay model.

Fit window: 60 min centred on the source's most recent upper transit
(:mod:`.sky_events`) whose window ends by the display window's end, lies in
retained data and holds ``night_mean.MIN_FRACTION`` of its expected
integrations; else the transit before, back ``LOOKBACK_DAYS``. A daytime Cyg A
or Cas A transit is dominated by the Sun; the operator line gives the Sun
elevation over the window.

Fits are held per stored pair, model, fit window and its shard identities,
fringe-stop source, positions and night template identity in a byte-bounded
LRU, computed once per key at a time. Nothing is written.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from collections import OrderedDict
from concurrent.futures import Future
from types import MappingProxyType

import numpy as np
from fastapi import HTTPException

from .. import vis_ops
from . import night_mean, sky_events

# Models (casm_vis_analysis.delay names, phasor for per_freq_phasor); the name
# enters URLs, validators, source hashes and cache keys.
MODELS = ('linear', 'phasor')
FIT_S = 3600.  # fit window length, centred on a transit
LOOKBACK_DAYS = 8  # transits tried back from the display window's end
TAU_MAX_NS, TAU_STEP_NS = 1000., .5  # linear_fit's search range and grid
R_SQUARED_MIN, PEAK_RATIO_MIN = .7, 2.  # linear_fit's low_quality thresholds
BAD_BAND = (420., 430.)  # MHz, left out of the linear fit's channels
# Corrections: 48 KiB per stored pair (3072 complex128 channels); 64 MiB holds
# 1,300 pair fits, All pairs of 15 antennas (105 crosses) for 12 fit identities.
FIT_BYTES = 64 * 1024**2
SUN_MEMO = 64  # fit windows whose Sun elevation range is held
UNAVAILABLE = 'Delay model unavailable'
LAYOUT_CHANGED = 'antenna layout changed after the fit window'
OTHER_CHANNELS = 'the fit window was recorded with other frequency channels'
GONE = 'Saved integrations of the delay model fit window are no longer retained; reload'
NEEDS_SOURCE = 'The delay model needs a fringe-stop source'
LABELS = {'sun': 'Sun', 'cyg-a': 'Cyg A', 'cas-a': 'Cas A'}


class Fit:
    """One stored pair's fit: ``correction`` (complex128 over every stored
    channel, NaN where it has none) and ``quality`` (what the table reports)."""
    __slots__ = ('correction', 'quality')

    def __init__(self, correction, quality):
        self.correction, self.quality = correction, quality

    @property
    def nbytes(self):
        return self.correction.nbytes + 512

    @classmethod
    def frozen(cls, fit):
        """The held copy: read-only correction and quality."""
        return cls(night_mean.frozen_copy(fit.correction), MappingProxyType(dict(fit.quality)))


FITS = night_mean.TemplateCache(FIT_BYTES, copy=Fit.frozen)
_SUN_LOCK = threading.Lock()  # guards _SUN and _SUN_FLIGHTS; never held across the ephemeris
_SUN: OrderedDict[tuple, list] = OrderedDict()
_SUN_FLIGHTS: dict[tuple, Future] = {}


def parse_model(text):
    """``linear`` or ``phasor``; 400 otherwise."""
    if text not in MODELS:
        raise HTTPException(400, 'The delay model is off, linear or phasor')
    return text


def requested(text):
    """The model a request asks for: None for absent or ``off``, else parse_model's."""
    return None if text is None or text == 'off' else parse_model(text)


def parse_window(text):
    """``start,end`` in Unix seconds, FIT_S long; 400 otherwise."""
    try:
        t0, t1 = (float(x) for x in str(text).split(','))
    except ValueError:
        raise HTTPException(400, 'Give the delay model fit window as start,end in Unix seconds')
    if not (math.isfinite(t0) and math.isfinite(t1) and abs(t1 - t0 - FIT_S) <= 1):
        raise HTTPException(400, 'A delay model fit window is 60 minutes long')
    return t0, t1


def parse_digest(text):
    if not re.fullmatch(r'[0-9a-f]{24}', text or ''):
        raise HTTPException(400, 'Invalid delay model fit window digest')
    return text


def positions_digest(positions):
    """Identity of the positions a fit fringe-stops with: {packet: ENU m}."""
    items = sorted([int(i), *map(float, p)] for i, p in positions.items() if p is not None)
    return hashlib.sha256(json.dumps(items, separators=(',', ':')).encode()).hexdigest()[:24]


def time_mean(z, minimum=1):
    """Complex mean [pair, channel] of the finite samples of ``z`` [time, pair,
    channel], summed in time order in complex128; NaN where a channel has fewer
    than ``minimum`` finite samples."""
    return night_mean.estimate(z, minimum, 'mean')


def fit_channels(f):
    """Channels the linear fit searches over: outside BAD_BAND."""
    return ~((f >= BAD_BAND[0]) & (f <= BAD_BAND[1]))


def coherence(v, f, tau, df):
    """|sum_k v_k exp(-i 2 pi tau f_k)| for each ``tau`` (ns), ``f`` in MHz.
    One zero-padded FFT when the channels sit on a grid of ``df`` and the tau
    grid is the FFT's (CASM: 65536 points, 0.5 ns); else the direct sums."""
    step = float(tau[1] - tau[0])
    size, shift = 1 / (step * 1e-3 * df), -float(tau[0]) / step
    n = (f - f.min()) / df
    N, M, index = int(round(size)), int(round(shift)), np.rint(n)
    if (abs(size - N) <= 1e-6 * N and abs(shift - M) <= 1e-6 and len(tau) == 2 * M + 1
            and np.max(np.abs(n - index), initial=0) <= 1e-6 and index.max() < N):
        w = np.zeros(N, np.complex128)
        w[index.astype(np.int64)] = v
        return np.abs(np.fft.fft(w)[(np.arange(len(tau)) - M) % N])
    out = np.empty(len(tau))
    for s in range(0, len(tau), 256):
        out[s:s + 256] = np.abs(np.exp(-1j * 2 * np.pi * tau[s:s + 256, None] * 1e-3 * f[None, :]) @ v)
    return out


def first_null_ns(good, df):
    """linear_fit's first null of the delay response (ns): of the longest run of good channels."""
    if good.any():
        edges = np.diff(good.astype(np.int8))
        starts, ends = np.where(edges == 1)[0] + 1, np.where(edges == -1)[0] + 1
        if good[0]:
            starts = np.concatenate([[0], starts])
        if good[-1]:
            ends = np.concatenate([ends, [len(good)]])
        dominant = float(((ends - starts) * df).max())
    else:
        dominant = 1.
    return 1e3 / dominant if dominant > 0 else TAU_STEP_NS


def linear_params(mean, f, band=None):
    """linear_fit of one pair's time-mean over the finite channels of ``band``
    (default: outside BAD_BAND): dict(slope rad/MHz, intercept rad, delay_ns,
    r_squared, peak_to_secondary_ratio, low_quality, at_edge, channels), or None
    without a finite non-zero channel."""
    if band is None:
        band = fit_channels(f)
    good = np.isfinite(mean) & band
    v, fg = mean[good], f[good]
    if not v.size or not np.sum(np.abs(v)) > 0:
        return None
    df = float(np.abs(np.median(np.diff(f))))
    tau_max = float(min(TAU_MAX_NS, .5 / df * 1e3 if df > 0 else TAU_MAX_NS))
    tau = np.linspace(-tau_max, tau_max, max(int(2 * tau_max / TAU_STEP_NS) + 1, 11))
    c = coherence(v, fg, tau, df)
    peak = int(np.argmax(c))
    delay = tau[peak]
    if 0 < peak < len(tau) - 1:
        y0, y1, y2 = c[peak - 1:peak + 2]
        denom = y0 - 2.0 * y1 + y2
        if denom != 0:
            delay = tau[peak] + 0.5 * (y0 - y2) / denom * (tau[1] - tau[0])
    null = first_null_ns(good, df)
    ex = max(1, int(np.ceil(2. * null / TAU_STEP_NS)))  # linear_fit's bins left out around the peak
    # Search limit margin: the first null of the band, so missing channels do not widen it.
    edge = first_null_ns(np.asarray(band, bool), df)
    secondary = np.concatenate([c[:max(0, peak - ex)], c[min(len(tau), peak + ex + 1):]])
    second = float(secondary.max()) if secondary.size else 0.
    ratio = float(c[peak]) / second if second > 0 else math.inf
    slope = 2.0 * np.pi * delay * 1e-3
    rotated = v * np.exp(-1j * slope * fg)
    intercept = float(np.angle(np.sum(rotated)))
    after, total = float(np.abs(np.sum(rotated * np.exp(-1j * intercept)))), float(np.sum(np.abs(v)))
    r_squared = (after / total) ** 2 if total > 0 else 0.
    return dict(slope=float(slope), intercept=intercept, delay_ns=float(delay), r_squared=r_squared,
                peak_to_secondary_ratio=ratio, low_quality=bool(r_squared < R_SQUARED_MIN or ratio < PEAK_RATIO_MIN),
                at_edge=bool(abs(delay) >= tau_max - edge), channels=int(good.sum()))


def fit_pair(mean, f, model):
    """Fit of one pair's time-mean ``mean`` over the channels ``f``: the
    correction that removes the model and its quality."""
    if model == 'phasor':
        good = np.isfinite(mean) & (np.abs(np.nan_to_num(mean)) > 0)
        out = np.exp(-1j * np.angle(np.where(good, mean, 0)))
        out[~good] = complex(np.nan, np.nan)
        return Fit(out, dict(channels=int(good.sum()), missing=not good.any()))
    params = linear_params(mean, f)
    if params is None:  # no finite non-zero channel (an antenna absent from the fit window): missing
        return Fit(np.full(len(f), complex(np.nan, np.nan)), dict(channels=0, missing=True))
    quality = {k: params[k] for k in ('delay_ns', 'r_squared', 'peak_to_secondary_ratio', 'low_quality', 'at_edge', 'channels')}
    return Fit(np.exp(1j * -(params['slope'] * f + params['intercept'])), dict(quality, missing=False))


def correction(mean, f, model):
    """complex128 factor over every channel of ``f`` that removes the model fitted to ``mean``."""
    return fit_pair(mean, f, model).correction


def fit(z, t, f, pairs, model, reference, positions, templates=None, minimum=1):
    """{stored cross pair: Fit} from the fit window's ``z`` [time, pair,
    channel] at stamps ``t`` and frequencies ``f``: the night ``templates``
    subtracted (when given), fringe-stopped toward ``reference`` with
    ``positions`` {packet: ENU m}, the time-mean taken where a channel has
    ``minimum`` finite samples, then the model fitted."""
    if templates is not None:
        z = night_mean.subtract(z, pairs, templates, np.ones(len(f), bool))
    used = sorted({i for p in pairs for i in p})
    if any(positions.get(u) is None for u in used):  # an antenna the fit window's layout does not wire
        raise HTTPException(422, f'{UNAVAILABLE}: {LAYOUT_CHANGED}')
    rank = {u: k for k, u in enumerate(used)}
    z = vis_ops.fringe_stop_source(reference, z, f, np.asarray([positions[u] for u in used], float),
                                   [(rank[i], rank[j]) for i, j in pairs], t)
    mean = time_mean(z, minimum)
    return {p: fit_pair(mean[k], f, model) for k, p in enumerate(pairs)}


def apply(z, pairs, fits, mask):
    """complex128 copy of ``z`` [time, pair, channel] with each cross pair's
    correction (stored pair, over the stored channels; ``mask`` selects ``z``'s
    channels) applied; autocorrelations unchanged."""
    out = np.asarray(z, dtype=np.complex128).copy()
    for k, (i, j) in enumerate(pairs):
        if i != j:
            out[:, k] *= fits[(min(i, j), max(i, j))].correction[mask]
    return out


def _number(x, digits):
    return round(float(x), digits) if x is not None and math.isfinite(x) else None


def baselines(fits):
    """Per stored pair quality for a reply, in pair order: delay (ns),
    r_squared, peak ratio (None for no secondary peak), flags."""
    out = []
    for (i, j), item in sorted(fits.items()):
        q = dict(item.quality)
        row = dict(pair=[int(i), int(j)], channels=q['channels'], missing=q['missing'])
        if 'delay_ns' in q:
            row.update(delay_ns=_number(q['delay_ns'], 2), r_squared=_number(q['r_squared'], 4),
                       peak_to_secondary_ratio=_number(q['peak_to_secondary_ratio'], 3),
                       low_quality=bool(q['low_quality']), at_edge=bool(q['at_edge']))
        out.append(row)
    return out


def transits(source, t0, t1):
    """Upper transit times (Unix s) of ``source`` in [t0, t1] (sky_events)."""
    out = []
    for day in range(int(t0 // sky_events.DAY_S), int(t1 // sky_events.DAY_S) + 1):
        out += [time for kind, time, _ in sky_events.day_events(day)[source]['events']
                if kind == 'transit' and t0 <= time <= t1]
    return sorted(out)


def sun_range(window):
    """[min, max] Sun elevation (deg, 0.1) over ``window``, one-minute samples; held per window."""
    key = (float(window[0]), float(window[1]))
    with _SUN_LOCK:
        held = _SUN.get(key)
        if held is not None:
            _SUN.move_to_end(key)
            return list(held)
        flight = _SUN_FLIGHTS.get(key)
        owner = flight is None
        if owner:
            flight = _SUN_FLIGHTS[key] = Future()
    if not owner:
        return list(flight.result())  # one computation per window; concurrent callers share it or its error
    try:
        from .calibration_planning import offline_ephemeris
        with offline_ephemeris():
            alt = sky_events._elevations('sun', np.arange(key[0], key[1] + 30., 60.))
        value = [round(float(alt.min()), 1), round(float(alt.max()), 1)]
    except BaseException as exc:
        with _SUN_LOCK:
            _SUN_FLIGHTS.pop(key, None)
        flight.set_exception(exc)
        raise
    with _SUN_LOCK:
        _SUN[key] = value
        while len(_SUN) > SUN_MEMO:
            _SUN.popitem(last=False)
        _SUN_FLIGHTS.pop(key, None)
    flight.set_result(value)
    return list(value)


def integrations(rows, window):
    """Distinct saved stamps in ``window``."""
    return len({float(t) for r in rows for t in ((r.get('meta') or {}).get('t') or [r['t0']])
                if window[0] <= float(t) <= window[1]})


def choose(shards, stream, source, end, start, model, inputs=()):
    """The fit window for ``source``: centred on its latest upper transit whose
    window ends by ``end``, lies after ``start`` (the oldest retained stamp)
    and holds MIN_FRACTION of its integrations, else the transit before.
    Returns the window, its shard rows and identities, the model and what the
    operator line states; 422 with the reason when no transit qualifies."""
    from .visibility_cache import manifest_identity
    label = LABELS.get(source, source)
    need = night_mean.minimum((0., FIT_S))
    for transit in reversed(transits(source, end - LOOKBACK_DAYS * sky_events.DAY_S, end)):
        centre = float(round(transit))
        window = (centre - FIT_S / 2, centre + FIT_S / 2)
        if window[1] > end:
            continue  # the latest transit's window has not ended
        if window[0] < start:
            break  # older transits are not retained either
        rows = shards.list(stream, t0=window[0], t1=window[1])
        count = integrations(rows, window)
        if count < need:
            continue
        ids = [manifest_identity(r) for r in rows]
        absent = sorted(set(inputs) - set(night_mean.recorded(rows, inputs, window)))
        public = dict(model=model, source=source, transit=centre, start=window[0], end=window[1], minutes=round(FIT_S / 60),
                      integrations=count, minimum=need, sun_elevation_deg=sun_range(window), unrecorded=absent,
                      **(dict(search_ns=TAU_MAX_NS, excluded_mhz=list(BAD_BAND)) if model == 'linear' else {}))
        return dict(window=window, rows=rows, ids=ids, digest=night_mean.digest(ids), model=model,
                    inputs=tuple(sorted(inputs)), public=public)
    raise HTTPException(422, f'{UNAVAILABLE}: no {label} transit in the retained data holds '
                             f'{round(100 * night_mean.MIN_FRACTION)}% of its integrations')


def check_layout(window, t0, t1):
    """422 unless the fit window and [t0, t1] share one dated layout: fits are
    keyed by stored packet pair, which a new layout can reassign."""
    from .science import select_layout
    try:
        fitted = select_layout(*window)['id']
    except HTTPException:
        fitted = None
    if fitted != select_layout(t0, t1)['id']:
        raise HTTPException(422, f'{UNAVAILABLE}: {LAYOUT_CHANGED}')
