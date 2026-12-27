"""Night template subtraction: estimator, window choice, addresses and values."""
import hashlib
import json
import threading
from datetime import datetime
from urllib.parse import parse_qsl, urlsplit

import numpy as np
import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient

pytest.importorskip("casm_io")
pytest.importorskip("casm_vis_analysis")

from casm_monitor import vis_ops
from casm_monitor.collectors.vis import DT_S, STREAM_FULL
from casm_monitor.web import night_mean, night_window, science, science_array, visibility_playback as movie, visibility_strips as strips
from casm_monitor.web.calibration_planning import LOCAL
from casm_monitor.web.visibility_cache import manifest_identity
from test_visibility_strips import as_format, fetch, get

NCHAN = 16
POSITIONS = {2: [0, 0, 0], 8: [0, -5, 0], 18: [0, -10, 0]}
STORED = {2: 1, 8: 3, 18: 4}  # cross pair with reference 8 -> stored baseline index
NIGHT_LEN = 3600.  # 27 stamp slots, one missing: 26 integrations, 21 needed
RANGES = {'sun': [-30., -10.6], 'cyg-a': [-10.3, -0.5], 'cas-a': [6.2, 10.1], 'tau-a': [17.7, 41.4],
          'vir-a': [38.9, 59.3], 'galactic-centre': [-46.9, -23.6]}


def table_row(**extra):
    return dict(dict(short_night=False, dark_minutes=756, score_jy=420., minutes=120), **RANGES, **extra)


def fake_lookup(windows, calls=None):
    """night_window.lookup over ``windows`` {PT morning date: (start, end)}."""
    def lookup(morning):
        if calls is not None:
            calls.append(morning)
        return (*windows[morning], table_row()) if morning in windows else None
    return lookup


def make_night(monkeypatch, settings, store, shard_writer, night_inputs=(2, 8, 18)):
    """Native shards for inputs 2, 8, 18; the night window is the first 60 min
    (27 stamp slots, one missing; one channel without enough finite samples).
    ``night_inputs``: the inputs the night window's shards hold (an input wired
    after the night is absent from them)."""
    inputs = [dict(packet_idx=i, antenna=i+1, station=s, position_enu_m=POSITIONS[i], snap=k, slot='A', adc=0)
              for k, (i, s) in enumerate([(2, 'N21E1'), (8, 'N11E1'), (18, 'N01E1')])]
    monkeypatch.setattr(science, 'select_layout', lambda *a: dict(id='fixture', path='unused'))
    monkeypatch.setattr(science, 'geometry', lambda *a: (inputs, []))
    monkeypatch.setattr(movie, 'beamforming_membership', lambda *a: dict(status='complete', inputs=[8, 18]))
    monkeypatch.setattr(science_array, 'beamforming_membership', lambda *a: dict(status='complete', inputs=[8, 18]))
    monkeypatch.setattr(night_mean, 'TEMPLATES', night_mean.TemplateCache())
    times = np.delete(1790000000. + np.arange(40) * DT_S, 6)  # a gap inside the night window
    rng = np.random.default_rng(41)
    z = (rng.integers(-50, 50, size=(len(times), 6, NCHAN))
         + 1j * rng.integers(-50, 50, size=(len(times), 6, NCHAN))).astype('complex64')
    z[:, [1, 2, 4]] += (300 + 200j)  # a static term on every cross pair
    z[:, [0, 3, 5]] = np.abs(z[:, [0, 3, 5]]) * 1000  # autocorrelations: real and positive
    z[1, 1, 3] = complex(np.nan, np.nan)  # one missing sample: template still formed (25 of 21)
    z[[0, 2, 3, 4, 5, 7], 4, 5] = complex(np.nan, np.nan)  # 20 finite of 21 needed: no template
    z[30, 4, 7] = complex(np.nan, np.nan)  # missing in the display window stays missing
    window = (float(times[0]), float(times[0] + NIGHT_LEN))
    order = [(i, j) for k, i in enumerate((2, 8, 18)) for j in (2, 8, 18)[k:]]
    for k, t in enumerate(times):
        held = list(night_inputs) if t <= window[1] else [2, 8, 18]
        keep = [order.index((i, j)) for n, i in enumerate(held) for j in held[n:]]
        shard_writer.write(STREAM_FULL, z[k:k+1][:, keep], t0=t, t1=t, meta=dict(t=[float(t)], inputs=held, nchan=NCHAN,
                                                                               freq_top_mhz=484.25, chan_bw_mhz=1.953125))
    calls = []
    monkeypatch.setattr(night_window, 'lookup', fake_lookup({night_window.morning_of(window[1]): window}, calls))
    monkeypatch.setattr(night_window, 'explicit_altitudes', lambda w: dict(RANGES, sun=[-40., -35.]))
    science_array._PAIR_CACHE.clear()
    app = FastAPI()
    router = APIRouter(prefix='/api/science')
    playback = movie.register_routes(router, settings, store)
    strips.register_routes(router, playback)
    science_array.register_routes(router, settings, store)
    app.include_router(router)
    return TestClient(app), playback, z, times, window, calls


@pytest.fixture
def night(monkeypatch, settings, store, shard_writer):
    yield make_night(monkeypatch, settings, store, shard_writer)
    science_array._PAIR_CACHE.clear()


@pytest.fixture
def night_without_18(monkeypatch, settings, store, shard_writer):
    """As ``night``, with input 18 absent from every shard of the night window."""
    yield make_night(monkeypatch, settings, store, shard_writer, night_inputs=(2, 8))
    science_array._PAIR_CACHE.clear()


def table(client, mode='cross', inputs='2,8,18', **extra):
    r = client.get('/api/science/array/strips', params=dict(inputs=inputs, mode=mode, reference_input=8, **extra))
    assert r.status_code == 200, r.text
    return strips.full_axis(r.json())


def independent(z, times, window):
    """Template [stored pair, channel] by plain NumPy: per-component sums of finite samples over their count."""
    v = z[(times >= window[0]) & (times <= window[1])].astype(np.complex128)
    finite = np.isfinite(v)
    count = finite.sum(axis=0)
    with np.errstate(invalid='ignore', divide='ignore'):
        s = np.where(finite, v.real, 0).sum(axis=0) / count + 1j * (np.where(finite, v.imag, 0).sum(axis=0) / count)
    s[count < night_mean.minimum(window)] = complex(np.nan, np.nan)
    return s


def independent_median(z, times, window):
    """Median template by plain NumPy: medians of the finite real and imaginary parts."""
    v = z[(times >= window[0]) & (times <= window[1])].astype(np.complex128)
    s = np.full(v.shape[1:], complex(np.nan, np.nan))
    for p in range(v.shape[1]):
        for c in range(v.shape[2]):
            x = v[np.isfinite(v[:, p, c]), p, c]
            if len(x) >= night_mean.minimum(window):
                s[p, c] = complex(np.median(x.real), np.median(x.imag))
    return s


def server_template(z, times, window, estimator='mean'):
    v = z[(times >= window[0]) & (times <= window[1])]
    return night_mean.estimate(v, night_mean.minimum(window), estimator)


def ulps(a, b):
    """Largest difference in float32 units in the last place; NaN cells must agree."""
    a, b = np.asarray(a, np.float32), np.asarray(b, np.float32)
    assert np.array_equal(np.isnan(a), np.isnan(b))
    ok = ~np.isnan(a)
    scale = np.spacing(np.maximum(np.abs(a[ok]), np.abs(b[ok])).astype(np.float32))
    return float(np.max(np.abs(a[ok].astype(float) - b[ok].astype(float)) / scale, initial=0))


def subtracted(z, times, window, rows, target, template=server_template):
    """V(target, 8) - S over ``rows`` as the cached cube holds it (complex64), display-conjugated."""
    s = template(z, times, window)
    k = STORED[target]
    v = z[rows, k].astype(np.complex128) - (s[k] if target != 8 else 0)
    v = v.astype(np.complex64)
    return np.conj(v) if target > 8 else v


# Estimator and window rules.

def test_estimate_is_the_complex_mean_of_finite_samples_with_a_minimum():
    rng = np.random.default_rng(3)
    z = (rng.normal(size=(20, 3, 8)) + 1j * rng.normal(size=(20, 3, 8))).astype(np.complex64) * 1e3
    z[:4, 0, 1] = complex(np.nan, np.nan)
    z[5, 1, 2] = complex(np.inf, 0)
    z[:9, 2, 3] = complex(np.nan, 0)  # 11 finite
    s = night_mean.estimate(z, 12)
    assert s.dtype == np.complex128 and s.shape == (3, 8)
    finite = np.isfinite(z)
    for p in range(3):
        for c in range(8):
            values = z[finite[:, p, c], p, c].astype(np.complex128)
            if len(values) < 12:
                assert np.isnan(s[p, c].real) and np.isnan(s[p, c].imag)
            else:
                np.testing.assert_allclose(s[p, c], values.mean(), rtol=1e-14, atol=0)
    assert np.isnan(s[2, 3]) and np.isfinite(s[0, 1]) and np.isfinite(s[1, 2])
    assert np.isfinite(night_mean.estimate(z, 11)[2, 3])
    assert np.array_equal(night_mean.estimate(z, 12, 'mean'), s, equal_nan=True)  # mean is the default


def test_estimate_median_takes_real_and_imaginary_medians_of_finite_samples():
    rng = np.random.default_rng(5)
    z = (rng.normal(size=(21, 3, 8)) + 1j * rng.normal(size=(21, 3, 8))).astype(np.complex64) * 1e3
    z[3, 0, 0] = complex(1e9, -1e9)  # one burst sample: the median barely moves
    z[:4, 0, 1] = complex(np.nan, np.nan)
    z[5, 1, 2] = complex(np.inf, 0)
    z[:10, 2, 3] = complex(np.nan, 0)  # 11 finite
    s = night_mean.estimate(z, 12, 'median')
    assert s.dtype == np.complex128 and s.shape == (3, 8)
    for p in range(3):
        for c in range(8):
            x = z[np.isfinite(z[:, p, c]), p, c].astype(np.complex128)
            if len(x) < 12:
                assert np.isnan(s[p, c].real) and np.isnan(s[p, c].imag)
            else:
                assert s[p, c] == complex(np.median(x.real), np.median(x.imag))
    assert abs(s[0, 0]) < 1e4 < abs(night_mean.estimate(z, 12, 'mean')[0, 0])
    with pytest.raises(ValueError):
        night_mean.estimate(z, 12, 'clipped')


def test_estimator_names():
    assert night_mean.ESTIMATORS == ('mean', 'median') and night_mean.DEFAULT_ESTIMATOR == 'mean'
    assert [night_mean.parse_estimator(e) for e in ('mean', 'median')] == ['mean', 'median']
    for text in ('', 'Mean', 'clipped', None):
        with pytest.raises(HTTPException) as exc:
            night_mean.parse_estimator(text)
        assert exc.value.status_code == 400


def test_minimum_and_window_text():
    assert night_mean.minimum((0., 7200.)) == 42  # 120 min: 52.4 integrations, 80%
    assert night_mean.minimum((0., 3600.)) == 21
    assert night_mean.parse_window('100,3700') == (100., 3700.)
    assert night_mean.parse_window('0,10800') == (0., 10800.)
    for text in ('0,3599', '0,10801', '1000,100', 'a,b', 'nan,1000', '1,2,3', ''):
        with pytest.raises(HTTPException) as exc:
            night_mean.parse_window(text)
        assert exc.value.status_code == 400
    w = (1796477910.123456, 1796485110.5)
    assert night_mean.parse_window(night_mean.window_query(w)) == w


class Shards:
    def __init__(self, rows):
        self.rows = rows

    def list(self, stream, t0, t1):
        return [r for r in self.rows if r['t1'] >= t0 and r['t0'] <= t1]


def rows_at(stamps, inputs=(2, 8, 18)):
    return [dict(id=k, stream=STREAM_FULL, path=f'/s/{k}', t0=float(t), t1=float(t), shape=[1, 6, NCHAN],
                 dtype='complex64', meta=dict(t=[float(t)], inputs=list(inputs))) for k, t in enumerate(stamps)]


def nights_fixture(monkeypatch, days=3, length=7200.):
    """Table windows of ``length`` s ending 05:00 PT on each of ``days`` nights before 2026-12-07 11:00 PT."""
    end = datetime(2026, 12, 7, 11, 0, tzinfo=LOCAL).timestamp()
    windows = {}
    for back in range(days):
        stop = datetime(2026, 12, 7 - back, 5, 0, tzinfo=LOCAL).timestamp()
        windows[night_window.morning_of(stop)] = (stop - length, stop)
    asked = []
    monkeypatch.setattr(night_window, 'lookup', fake_lookup(windows, asked))
    return end, {m.isoformat(): w for m, w in windows.items()}, asked


def dates(asked):
    return [d.isoformat() for d in asked]


def full(window):
    return list(np.arange(window[0], window[1] + 1e-6, DT_S))


def test_choose_takes_the_latest_night_with_enough_integrations(monkeypatch):
    end, windows, asked = nights_fixture(monkeypatch)
    latest, before = windows['2026-12-07'], windows['2026-12-06']
    shards = Shards(rows_at(full(latest) + full(before)))
    chosen = night_mean.choose(shards, STREAM_FULL, [2, 8, 18], end, 0.)
    assert chosen['window'] == latest and dates(asked) == ['2026-12-07']
    public = chosen['public']
    assert public['integrations'] == 53 and public['minimum'] == 42 and public['expected'] == round(7200 / DT_S, 2)
    assert public['rule'] == 'table' and public['sun_limit_deg'] == -10 and public['minutes'] == 120
    assert public['altitude_range_deg'] == RANGES and public['estimator'] == 'mean' and chosen['estimator'] == 'mean'
    assert public['target_minutes'] == 120 and public['short_night'] is False and public['warnings'] == []
    assert public['dark_minutes'] == 756 and public['score_jy'] == 420. and public['inputs'] == [2, 8, 18]
    assert night_mean.choose(shards, STREAM_FULL, [2, 8, 18], end, 0., estimator='median')['public']['estimator'] == 'median'
    assert chosen['ids'] == [manifest_identity(r) for r in chosen['rows']]
    assert chosen['digest'] == night_mean.digest(chosen['ids'])


def test_choose_steps_back_past_short_nights_and_windows_after_the_end(monkeypatch):
    end, windows, asked = nights_fixture(monkeypatch)
    latest, before = windows['2026-12-07'], windows['2026-12-06']
    short = full(latest)[:41]  # 41 of 42 needed
    shards = Shards(rows_at(short + full(before)))
    assert night_mean.choose(shards, STREAM_FULL, [2, 8, 18], end, 0.)['window'] == before
    # A shard without one of the antennas does not count for them, when another shard of the window holds it.
    stamps = full(latest)
    partial = rows_at(stamps[:20], inputs=(2, 8)) + rows_at(stamps[20:]) + rows_at(full(before))
    assert night_mean.choose(Shards(partial), STREAM_FULL, [2, 8, 18], end, 0.)['window'] == before
    assert night_mean.choose(Shards(partial), STREAM_FULL, [2, 8], end, 0.)['window'] == latest
    # An antenna no shard of the window holds (wired after that night) is left out of the rule: the
    # latest night still qualifies, and the reply names the antenna (its baselines have no template).
    absent = rows_at(full(latest), inputs=(2, 8)) + rows_at(full(before))
    chosen = night_mean.choose(Shards(absent), STREAM_FULL, [2, 8, 18], end, 0.)
    assert chosen['window'] == latest and chosen['public']['unrecorded'] == [18]
    assert night_mean.choose(Shards(absent), STREAM_FULL, [2, 8], end, 0.)['public']['unrecorded'] == []
    with pytest.raises(HTTPException):  # no antenna of the view recorded: nothing qualifies
        night_mean.choose(Shards(rows_at(full(latest), inputs=(2,))), STREAM_FULL, [8, 18], end, 0.)
    # A display window ending before the latest night's window ends uses the previous night.
    asked.clear()
    chosen = night_mean.choose(Shards(rows_at(full(latest) + full(before))), STREAM_FULL, [2, 8], latest[1] - 1, 0.)
    assert chosen['window'] == before and dates(asked) == ['2026-12-07', '2026-12-06']
    # A coverage gap in the latest night's window: the night before, at any time of that day.
    gap = [t for t in full(latest) if not latest[0] + 1200 < t < latest[0] + 3000]
    asked.clear()
    assert night_mean.choose(Shards(rows_at(gap + full(before))), STREAM_FULL, [2, 8], end + 6 * 3600, 0.)['window'] == before
    assert dates(asked) == ['2026-12-08', '2026-12-07', '2026-12-06']  # the evening of Dec 7 is the night of Dec 8


def test_choose_stops_at_retained_data_and_states_why(monkeypatch):
    end, windows, asked = nights_fixture(monkeypatch)
    latest, before = windows['2026-12-07'], windows['2026-12-06']
    shards = Shards(rows_at(full(latest)[:10] + full(before)))
    with pytest.raises(HTTPException) as exc:
        night_mean.choose(shards, STREAM_FULL, [2, 8, 18], end, latest[0] - 60)  # the night before is not retained
    assert exc.value.status_code == 404 and exc.value.detail.startswith(night_mean.UNAVAILABLE)
    assert '80%' in exc.value.detail
    assert dates(asked) == ['2026-12-07', '2026-12-06']
    # Nights without a table window (no dark stretch of 60 min) are skipped.
    monkeypatch.setattr(night_window, 'lookup', lambda m: None)
    with pytest.raises(HTTPException) as exc:
        night_mean.choose(Shards(rows_at(full(latest))), STREAM_FULL, [2, 8, 18], end, 0.)
    assert exc.value.status_code == 404


def test_explicit_window_checks_and_warnings(monkeypatch):
    end, windows, _ = nights_fixture(monkeypatch)
    altitude = dict(RANGES, sun=[-15., -4.], **{'cyg-a': [10., 24.]})
    monkeypatch.setattr(night_window, 'explicit_altitudes', lambda w: altitude)
    window = (windows['2026-12-06'][0], windows['2026-12-06'][0] + 3600.)
    shards = Shards(rows_at(full(windows['2026-12-06'])))
    chosen = night_mean.choose(shards, STREAM_FULL, [2, 8], end, 0., window, 'median')
    public = chosen['public']
    assert chosen['window'] == window and public['rule'] == 'explicit' and public['estimator'] == 'median'
    assert public['minutes'] == 60 and public['minimum'] == 21 and public['altitude_range_deg'] == altitude
    assert public['warnings'] == ['Sun up to -4.0 deg, above -10 deg', 'Cyg A up to 24 deg, above the Calibration tab cap of 20 deg']
    assert public['target_minutes'] is None and public['score_jy'] is None
    for args, text in (((Shards(rows_at(full(window)[:5])), window, 0., end), 'holds 5 of the 21 integrations'),
                       ((shards, window, window[0] + 1, end), 'starts before the oldest retained data (Dec 6 '),
                       ((shards, window, 0., window[1] - 1), 'ends after the newest data (Dec 6 ')):
        shards_, window_, start, end_ = args
        with pytest.raises(HTTPException) as exc:
            night_mean.choose(shards_, STREAM_FULL, [2, 8], end_, start, window_)
        assert exc.value.status_code == 404 and text in exc.value.detail, exc.value.detail
    # Dark and below the caps: no warnings.
    assert night_window.warnings_of(dict(RANGES)) == []
    assert night_window.warnings_of(dict(RANGES, **{'cas-a': [6., 16.]})) == ['Cas A up to 16 deg, above the Calibration tab cap of 15 deg']


# Template cache.

def test_template_cache_is_byte_bounded_and_least_recently_used():
    cache = night_mean.TemplateCache(limit=3 * (16 * 16 + night_mean.ENTRY_OVERHEAD))
    reads = []

    def read(batch):
        reads.append(list(batch))
        return {p: np.full(16, complex(*p)) for p in batch}
    cache.get(('a',), [(1, 2), (1, 3), (1, 4)], read)
    cache.get(('a',), [(1, 2)], read)  # a hit makes (1, 2) the newest
    cache.get(('a',), [(1, 5)], read)  # evicts (1, 3)
    assert reads == [[(1, 2), (1, 3), (1, 4)], [(1, 5)]]
    assert cache.stats()['entries'] == 3 and cache.stats()['bytes'] <= cache.limit
    assert (('a', (1, 3))) not in cache.entries and ('a', (1, 2)) in cache.entries
    got = cache.get(('b',), [(1, 2)], read)  # another window is another key
    assert reads[-1] == [(1, 2)] and not got[(1, 2)].flags.writeable
    many = [(0, k) for k in range(1, 40)]
    cache.get(('c',), many, read)
    assert [len(r) for r in reads[-3:]] == [16, 16, 7]  # TEMPLATE_BATCH pairs per read
    assert cache.stats()['bytes'] <= cache.limit and not cache.flights


def test_template_cache_computes_each_key_once_and_shares_errors():
    cache = night_mean.TemplateCache()
    gate, started, calls, results = threading.Event(), threading.Event(), [], []

    def slow(batch):
        calls.append(list(batch))
        started.set()
        gate.wait(5)
        return {p: np.zeros(4, complex) for p in batch}

    def worker():
        results.append(cache.get(('w',), [(1, 2)], slow))
    first = threading.Thread(target=worker)
    first.start()
    started.wait(5)
    second = threading.Thread(target=worker)
    second.start()
    threading.Event().wait(.1)
    gate.set()
    first.join(); second.join()
    assert calls == [[(1, 2)]] and len(results) == 2 and results[0][(1, 2)] is results[1][(1, 2)]

    gate.clear(); started.clear(); errors = []

    def failing(batch):
        started.set()
        gate.wait(5)
        raise HTTPException(410, 'gone')

    def failing_worker():
        try:
            cache.get(('x',), [(1, 2)], failing)
        except HTTPException as exc:
            errors.append(exc.status_code)
    a = threading.Thread(target=failing_worker)
    a.start()
    started.wait(5)
    b = threading.Thread(target=failing_worker)
    b.start()
    threading.Event().wait(.1)
    gate.set()
    a.join(); b.join()
    assert errors == [410, 410] and not cache.flights and ('x', (1, 2)) not in cache.entries
    assert cache.get(('x',), [(1, 2)], lambda batch: {p: np.ones(4, complex) for p in batch})[(1, 2)][0] == 1


# Strip tables and strips.

def test_night_table_names_its_window_and_changes_only_night_and_v(night):
    client, playback, z, times, window, calls = night
    plain, sub = table(client), table(client, night='auto')
    assert 'night' not in plain and all('night=' not in c['url'] for c in plain['chunks'])
    public = sub['night']
    assert (public['start'], public['end']) == window and public['integrations'] == 26 and public['minimum'] == 21
    assert public['rule'] == 'table' and public['estimator'] == 'mean'  # the default
    assert public['inputs'] == [2, 8, 18] and calls
    assert sub['id'] != plain['id'] and sub['times'] == plain['times'] and sub['pairs'] == plain['pairs']
    text = night_mean.window_query(window)
    for a, b in zip(plain['chunks'], sub['chunks']):
        assert a['v'] != b['v'] and a['source'] != b['source']
        assert b['url'] == a['url'].replace(f"&v={a['v']}", f"&night={text}&night_estimator=mean&v={b['v']}")
    assert table(client, night='auto', night_estimator='mean') == sub


def test_the_estimator_is_in_every_address_and_key(night):
    """A mean strip never serves a median request: URL, v, source, ETag, table id and template key all differ."""
    client, playback, z, times, window, _ = night
    mean, median = table(client, night='auto'), table(client, night='auto', night_estimator='median')
    assert median['night']['estimator'] == 'median' and median['id'] != mean['id']
    assert {k: v for k, v in median['night'].items() if k != 'estimator'} == {k: v for k, v in mean['night'].items() if k != 'estimator'}
    for a, b in zip(mean['chunks'], median['chunks']):
        assert a['v'] != b['v'] and a['source'] != b['source']
        assert b['url'] == a['url'].replace(f"&v={a['v']}", f"&v={b['v']}").replace('night_estimator=mean', 'night_estimator=median')
        ra, rb = get(client, a['url'], 'amp'), get(client, b['url'], 'amp')
        assert ra.headers['etag'] != rb.headers['etag']
        # Each address carries its own v: swapping the estimator name in a URL is refused, never served.
        swapped = a['url'].replace('night_estimator=mean', 'night_estimator=median')
        assert get(client, swapped, 'amp').status_code == 409
    keys = {k[-2] for k in night_mean.TEMPLATES.entries}
    assert keys == {'mean', 'median'}
    q = dict(parse_qsl(urlsplit(mean['chunks'][0]['url']).query))
    for change in (dict(night_estimator='clipped'), {'night_estimator': None}):
        params = {k: v for k, v in (q | dict(encoding='amp') | change).items() if v is not None}
        assert client.get('/api/science/array/strip', params=params).status_code == 400
    for extra in (dict(night='auto', night_estimator='trimmed'), dict(night_estimator='median')):
        r = client.get('/api/science/array/strips', params=dict(inputs='2,8,18', reference_input=8, **extra))
        assert r.status_code == 400


@pytest.mark.parametrize('target', [2, 18])
def test_median_strips_hold_v_minus_the_median_template(night, target):
    client, _, z, times, window, _ = night
    m = table(client, night='auto', night_estimator='median')
    k = [p[0] for p in m['pairs']].index(target)
    s = independent_median(z, times, window)
    assert np.array_equal(server_template(z, times, window, 'median'), s, equal_nan=True)
    for c in m['chunks']:
        rows = slice(c['first'], c['first'] + c['count'])
        expected = subtracted(z, times, window, rows, target, lambda *a: s).T
        loose = z[rows, STORED[target]].astype(np.complex128) - s[STORED[target]]
        loose = np.conj(loose) if target > 8 else loose
        for encoding, quantity in (('amp', np.abs), ('real', np.real), ('imag', np.imag)):
            meta, values = fetch(client, dict(c, url=as_format(c['url'], 1)), encoding)
            np.testing.assert_array_equal(values[k], quantity(expected).astype(np.float32))
        for view, quantity in (('amp', np.abs), ('real', np.real), ('phase', np.angle)):
            _, hover = fetch(client, c, 'hover', pair=k, view=view)
            assert ulps(hover, quantity(loose)) <= 1, view


def test_option_off_addresses_keep_the_base_formulas(night):
    """Without night the validator and source hash the same parts as before the option existed."""
    client, playback, z, times, window, _ = night
    m = table(client)
    rows = movie.VisStore(playback.settings, playback.reader).shards.list(STREAM_FULL, t0=times[0], t1=times[-1])
    for c in m['chunks']:
        q = dict(parse_qsl(urlsplit(c['url']).query))
        assert list(q) == ['bucket', 't0', 't1', 'resolution', 'inputs', 'mode', 'reference_input', 'reference',
                           'fmin', 'fmax', 'v', 'format']
        spec = movie.parse_chunk(bucket=int(q['bucket']), t0=float(q['t0']), t1=float(q['t1']), inputs=q['inputs'],
                                 mode=q['mode'], reference_input=int(q['reference_input']), reference=q['reference'],
                                 resolution=q['resolution'], fmin=float(q['fmin']), fmax=float(q['fmax']), v=q['v'])
        assert spec.night is None and len(spec.params) == 10
        near = movie.overlapping(rows, spec.t0, spec.t1)
        ids = [manifest_identity(r) for r in near]
        base = hashlib.sha256(json.dumps([movie.FORMAT, spec.params, None, ids], separators=(',', ':')).encode())
        assert c['v'] == base.hexdigest()[:24]
        params = [p for k, p in enumerate(spec.params) if k != 4]
        stamps = m['times'][c['first']:c['first'] + c['count']]
        source = hashlib.sha256(json.dumps([movie.FORMAT, params, stamps, None, ids], separators=(',', ':')).encode())
        assert c['source'] == source.hexdigest()[:24]


@pytest.mark.parametrize('target', [2, 8, 18])
def test_strips_hold_v_minus_template_with_conjugation(night, target):
    client, _, z, times, window, _ = night
    m = table(client, night='auto')
    k = [p[0] for p in m['pairs']].index(target)
    for c in m['chunks']:
        rows = slice(c['first'], c['first'] + c['count'])
        expected = subtracted(z, times, window, rows, target).T  # [channel, time]
        loose = subtracted(z, times, window, rows, target, independent).T
        for encoding, quantity in (('amp', np.abs), ('real', np.real), ('imag', np.imag)):
            meta, values = fetch(client, dict(c, url=as_format(c['url'], 1)), encoding)
            np.testing.assert_array_equal(values[k], quantity(expected).astype(np.float32))
            assert ulps(values[k], quantity(loose)) <= 1
            meta, codes = fetch(client, c, encoding)
            factor, signed, *_ = strips.LOG_CODES[meta['version']][encoding]
            np.testing.assert_array_equal(codes[k], strips.log_codes(quantity(expected).astype(np.float32), factor,
                                                                     signed, meta['steps'][k]))
    if target == 18:  # 20 finite night samples in channel 5: missing in every row, never unsubtracted
        meta, values = fetch(client, dict(m['chunks'][0], url=as_format(m['chunks'][0]['url'], 1)), 'amp')
        assert np.isnan(values[k, 5]).all() and np.isfinite(values[k, 4]).all()
        assert all(n == NCHAN - 1 for n in meta['finite'][k])
    if target == 2:  # one missing night sample in channel 3: the template is formed
        assert np.isfinite(server_template(z, times, window)[STORED[2], 3])


def test_autocorrelations_are_never_changed(night):
    client, *_ = night
    plain, sub = table(client), table(client, night='auto')
    k = [p for p in plain['pairs']].index([8, 8])
    for a, b in zip(plain['chunks'], sub['chunks']):
        for encoding in ('amp', 'real', 'phase'):
            pa, va = fetch(client, a, encoding)
            pb, vb = fetch(client, b, encoding)
            np.testing.assert_array_equal(va[k], vb[k])
        _, ha = fetch(client, a, 'hover', pair=k, view='real')
        _, hb = fetch(client, b, 'hover', pair=k, view='real')
        assert ha.tobytes() == hb.tobytes()
    r = client.get('/api/science/array/strips', params=dict(inputs='2,8,18', mode='auto', reference_input=8, night='auto'))
    assert r.status_code == 400
    q = dict(parse_qsl(urlsplit(sub['chunks'][0]['url']).query))
    for change in (dict(mode='auto'), dict(resolution='avg8'), dict(night='1,2')):
        assert client.get('/api/science/array/strip', params=q | dict(encoding='amp') | change).status_code == 400


@pytest.mark.parametrize('source', ['sun', 'cyg-a', 'cas-a'])
def test_sun_reference_fringe_stops_after_the_subtraction(night, source):
    client, _, z, times, window, _ = night
    m = table(client, night='auto', reference=source)
    s = server_template(z, times, window)
    templates = np.stack([s[1], np.zeros(NCHAN), s[4]])
    stored = z[:, [1, 3, 4]].astype(np.complex128) - templates[None]
    pos, pairs = np.asarray([POSITIONS[i] for i in (2, 8, 18)]), [(0, 1), (1, 1), (1, 2)]
    freq = np.asarray(m['freq_mhz'])
    for c in m['chunks'][:3]:
        rows = slice(c['first'], c['first'] + c['count'])
        cube = np.asarray(vis_ops.fringe_stop_source(source, stored[rows], freq, pos, pairs, times[rows]), np.complex64)
        wrong = vis_ops.fringe_stop_source(source, z[rows][:, [1, 3, 4]], freq, pos, pairs, times[rows]) - templates[None]
        for k, target in enumerate((2, 8, 18)):
            v = np.conj(cube[:, k]) if target > 8 else cube[:, k]
            meta, values = fetch(client, dict(c, url=as_format(c['url'], 1)), 'real')
            np.testing.assert_array_equal(values[k], v.real.T.astype(np.float32))
            if target != 8:
                w = np.conj(wrong[:, k]) if target > 8 else wrong[:, k]
                assert np.nanmax(np.abs(values[k] - w.real.T)) > 1  # fringe-stop(V) - S is another quantity
            # Hover: complex128 throughout, then float32.
            whole = vis_ops.fringe_stop_source(source, stored[rows], freq, pos, pairs, times[rows])[:, k]
            for view, quantity in (('amp', np.abs), ('real', np.real), ('imag', np.imag)):
                _, hover = fetch(client, c, 'hover', pair=k, view=view)
                expected = quantity(np.conj(whole) if target > 8 else whole)
                assert ulps(hover, expected) <= 1, (target, view)


@pytest.mark.parametrize('target', [2, 18])
def test_raw_hover_equals_independent_numpy_within_one_ulp(night, target):
    client, _, z, times, window, _ = night
    m = table(client, night='auto')
    k = [p[0] for p in m['pairs']].index(target)
    s = independent(z, times, window)[STORED[target]]
    for c in m['chunks']:
        rows = slice(c['first'], c['first'] + c['count'])
        v = z[rows, STORED[target]].astype(np.complex128) - s
        v = np.conj(v) if target > 8 else v
        for view, quantity in (('amp', np.abs), ('real', np.real), ('imag', np.imag), ('phase', np.angle)):
            meta, hover = fetch(client, c, 'hover', pair=k, view=view)
            expected = quantity(v)
            if view == 'phase':
                expected = np.where(np.abs(v) == 0, np.nan, expected)
            assert ulps(hover, expected) <= 1, (view, c['first'])


def test_a_changed_night_shard_changes_every_subtracted_address(night, store):
    client, _, z, times, window, _ = night
    hours = 0.2  # display strips after the night window
    plain, sub = table(client, hours=hours), table(client, hours=hours, night='auto')
    assert float(dict(parse_qsl(urlsplit(plain['chunks'][0]['url']).query))['t0']) > window[1]
    row = store.query('SELECT id, meta FROM shards WHERE stream=? ORDER BY t0 LIMIT 1 OFFSET 2', (STREAM_FULL,))[0]
    meta = json.loads(row['meta']); meta['flags'] = {'republished': True}
    store.execute('UPDATE shards SET meta=? WHERE id=?', (json.dumps(meta), row['id']))
    plain2, sub2 = table(client, hours=hours), table(client, hours=hours, night='auto')
    assert [(c['v'], c['source']) for c in plain2['chunks']] == [(c['v'], c['source']) for c in plain['chunks']]
    assert all(a['v'] != b['v'] and a['source'] != b['source'] for a, b in zip(sub['chunks'], sub2['chunks']))
    assert get(client, sub['chunks'][0]['url'], 'amp').status_code == 409


def test_tables_of_one_view_share_the_window_through_night_inputs(night, monkeypatch):
    client, _, z, times, window, _ = night
    whole = table(client, night='auto')
    one = table(client, inputs='2', night='auto', night_inputs='2,8,18')
    assert one['night'] == whole['night'] and one['night']['inputs'] == [2, 8, 18]
    assert [c['source'] for c in one['chunks']] == [c['source'] for c in whole['chunks']]
    r = client.get('/api/science/array/strips', params=dict(inputs='2', reference_input=8, night='auto', night_inputs='2'))
    assert r.status_code == 400  # must include the reference
    monkeypatch.setattr(night_window, 'lookup', lambda m: None)
    r = client.get('/api/science/array/strips', params=dict(inputs='2,8,18', reference_input=8, night='auto'))
    assert r.status_code == 404 and night_mean.UNAVAILABLE in r.json()['detail']


def test_explicit_window_through_the_table(night):
    client, _, z, times, window, _ = night
    explicit = (float(times[10]), float(times[10] + 3600.))  # 27 integrations, 21 needed
    m = table(client, night=night_mean.window_query(explicit), night_estimator='median')
    public = m['night']
    assert (public['start'], public['end']) == explicit and public['rule'] == 'explicit' and public['estimator'] == 'median'
    assert public['integrations'] == 27 and public['warnings'] == [] and public['altitude_range_deg']['sun'] == [-40., -35.]
    c = m['chunks'][-1]
    rows = slice(c['first'], c['first'] + c['count'])
    meta, values = fetch(client, dict(c, url=as_format(c['url'], 1)), 'real')
    expected = subtracted(z, times, explicit, rows, 2, lambda *a: server_template(*a, 'median')).real.T.astype(np.float32)
    np.testing.assert_array_equal(values[0], expected)
    for text, status in ((night_mean.window_query((explicit[0], explicit[0] + 1800.)), 400),  # under 60 min
                         (night_mean.window_query((float(times[-1]) - 1800., float(times[-1]) + 1800.)), 404)):  # after the newest data
        r = client.get('/api/science/array/strips', params=dict(inputs='2,8,18', reference_input=8, night=text))
        assert r.status_code == status, r.text


def test_pair_route_subtracts_the_same_template(night):
    client, _, z, times, window, _ = night
    # A display window after the night window, as on the page.
    params = dict(pairs='18:8,2:8', t0=times[20], t1=times[32], resolution='full', night='auto', night_inputs='2,8,18')
    r = client.get('/api/science/array/pairs', params=params | dict(quantity='real'))
    assert r.status_code == 200, r.text
    result = r.json()
    assert result['night'] == table(client, night='auto')['night']
    for k, target in enumerate((18, 2)):
        v = subtracted(z, times, window, slice(20, 33), target)
        expected = science_array.image_tile(science_array.preview_value(v[:, None], None, 'real')[:, 0], times[20:33], 'real')
        assert result['panels'][k]['tile'] == expected
    plain = client.get('/api/science/array/pairs', params={k: v for k, v in params.items() if not k.startswith('night')})
    assert 'night' not in plain.json() and plain.json()['panels'] != result['panels']
    assert client.get('/api/science/array/pairs', params=params | dict(resolution='avg8')).status_code == 400
    assert client.get('/api/science/array/pairs', params=params | dict(night_inputs='2,8')).status_code == 400
    median = client.get('/api/science/array/pairs', params=params | dict(quantity='real', night_estimator='median')).json()
    assert median['night']['estimator'] == 'median' and median['panels'] != result['panels']
    v = subtracted(z, times, window, slice(20, 33), 2, lambda *a: server_template(*a, 'median'))
    expected = science_array.image_tile(science_array.preview_value(v[:, None], None, 'real')[:, 0], times[20:33], 'real')
    assert median['panels'][1]['tile'] == expected
    assert client.get('/api/science/array/pairs', params=params | dict(night_estimator='clipped')).status_code == 400


# Review fixes: held copies, cached elevations, unrecorded antennas, layout and channel refusals.

def test_template_cache_holds_copies_not_the_batch_array():
    import gc
    import weakref
    cache, blocks = night_mean.TemplateCache(), []

    def read(batch):
        block = np.arange(len(batch) * 8, dtype=np.complex128).reshape(len(batch), 8)
        blocks.append(weakref.ref(block))
        return {p: block[k] for k, p in enumerate(batch)}  # views of one batch array, as the read closures give
    got = cache.get(('a',), [(1, 2), (1, 3)], read)
    gc.collect()
    assert blocks[0]() is None, 'the batch array is not retained'
    assert all(v.base is None and v.nbytes == 8 * 16 for v in cache.entries.values())
    assert cache.stats()['bytes'] == 2 * (8 * 16 + night_mean.ENTRY_OVERHEAD)
    assert got[(1, 3)][1] == 9 and got[(1, 3)] is cache.entries[('a', (1, 3))]


def test_explicit_altitudes_are_computed_once_per_window(monkeypatch):
    calls = []

    def info(times):
        calls.append(len(times))
        threading.Event().wait(.05)  # an ephemeris call takes time; concurrent tables must not repeat it
        return {s: np.linspace(-20., -12., len(times)) for s in night_window.RANGES}
    monkeypatch.setattr(night_window, 'info_altitudes', info)
    night_window._explicit_altitudes.cache_clear()
    try:
        window, results = (1796600000., 1796603600.), []
        workers = [threading.Thread(target=lambda: results.append(night_window.explicit_altitudes(window))) for _ in range(15)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        assert calls == [61] and len(results) == 15 and all(r == results[0] for r in results)
        results[0]['sun'][1] = 99.  # each caller has its own lists
        assert night_window.explicit_altitudes(window)['sun'] == [-20., -12.] and calls == [61]
        night_window.explicit_altitudes((window[0], window[1] + 60.))
        assert calls == [61, 62]
    finally:
        night_window._explicit_altitudes.cache_clear()


def test_an_antenna_absent_from_the_night_is_missing_only_on_its_baselines(night_without_18):
    client, _, z, times, window, _ = night_without_18
    m = table(client, night='auto')
    assert (m['night']['start'], m['night']['end']) == window and m['night']['unrecorded'] == [18]
    s = server_template(z, times, window)
    for c in m['chunks']:
        rows = slice(c['first'], c['first'] + c['count'])
        meta, values = fetch(client, dict(c, url=as_format(c['url'], 1)), 'real')
        k2, k18 = [p[0] for p in m['pairs']].index(2), [p[0] for p in m['pairs']].index(18)
        expected = (z[rows, STORED[2]].astype(np.complex128) - s[STORED[2]]).astype(np.complex64).real.T
        np.testing.assert_array_equal(values[k2], expected.astype(np.float32))
        assert np.isnan(values[k18]).all(), 'no template for 18: its subtracted cells are missing'
    k8 = [p[0] for p in m['pairs']].index(8)
    plain = table(client)
    _, auto_plain = fetch(client, dict(plain['chunks'][-1], url=as_format(plain['chunks'][-1]['url'], 1)), 'amp')
    _, auto_sub = fetch(client, dict(m['chunks'][-1], url=as_format(m['chunks'][-1]['url'], 1)), 'amp')
    np.testing.assert_array_equal(auto_plain[k8], auto_sub[k8])


def test_tables_differing_only_in_night_inputs_are_held_apart(night_without_18, monkeypatch):
    client, *_ = night_without_18
    keys, original = [], strips.StripManifests.held

    def spy(self, **selection):
        key, public = original(self, **selection)
        keys.append(key)
        return key, public
    monkeypatch.setattr(strips.StripManifests, 'held', spy)
    plain = table(client, inputs='2,8')
    two = table(client, inputs='2,8', night='auto', night_inputs='2,8')
    three = table(client, inputs='2,8', night='auto', night_inputs='2,8,18')
    # One playback manifest, one window and shard digest: only night_inputs tells the tables apart.
    assert keys[0][0] == keys[1][0] == keys[2][0] and keys[1][1:4] == keys[2][1:4]
    assert keys[1][-1] == (2, 8) and keys[2][-1] == (2, 8, 18)
    assert (two['night']['start'], two['night']['end']) == (three['night']['start'], three['night']['end'])
    assert two['night']['inputs'] == [2, 8] and two['night']['unrecorded'] == []
    assert three['night']['inputs'] == [2, 8, 18] and three['night']['unrecorded'] == [18]
    assert table(client, inputs='2,8', night='auto', night_inputs='2,8')['night'] == two['night']
    # Without night the key and the table id are the base's: the playback manifest id and hours.
    assert keys[0] == (keys[0][0], 24.0)
    assert plain['id'] == hashlib.sha256(json.dumps([keys[0][0], 24.0, strips.STRIP_FORMAT]).encode()).hexdigest()[:24]


def layouts_by_time(boundary):
    """A dated layout per side of ``boundary`` (Unix s), chosen by the interval start as select_layout does."""
    return lambda t0, t1, *a: dict(id='new' if t0 >= boundary else 'old', path='unused')


def test_a_layout_change_after_the_night_refuses_the_subtraction_per_chunk(night, monkeypatch):
    client, _, z, times, window, calls = night
    boundary = float(times[30])
    monkeypatch.setattr(science, 'select_layout', layouts_by_time(boundary))
    explicit = night_mean.window_query((float(times[2]), float(times[2] + 3600.)))
    for night_param in ('auto', explicit):
        calls.clear()
        m = table(client, night=night_param)
        if night_param == 'auto':
            assert (m['night']['start'], m['night']['end']) == window and len(calls) == 1, 'no step back for this cause'
        for c in m['chunks']:
            t0 = float(dict(parse_qsl(urlsplit(c['url']).query))['t0'])
            r = get(client, c['url'], 'amp')
            if t0 >= boundary:
                assert r.status_code == 422 and r.json()['detail'] == f'{night_mean.UNAVAILABLE}: {night_mean.LAYOUT_CHANGED}'
                k = [p[0] for p in m['pairs']].index(2)
                assert client.get('/api/science/array/strip', params=dict(parse_qsl(urlsplit(c['url']).query))
                                  | dict(encoding='hover', pair=k, view='amp')).status_code == 422
            else:
                assert r.status_code == 200, r.text
    # Without the night template nothing changes.
    for c in table(client)['chunks']:
        assert get(client, c['url'], 'amp').status_code == 200
    params = dict(pairs='18:8,2:8', resolution='full', night='auto', night_inputs='2,8,18', quantity='real')
    after = client.get('/api/science/array/pairs', params=params | dict(t0=times[31], t1=times[36]))
    assert after.status_code == 422 and night_mean.LAYOUT_CHANGED in after.json()['detail']
    assert client.get('/api/science/array/pairs', params=params | dict(t0=times[20], t1=times[29])).status_code == 200


def test_check_layout_refuses_a_window_that_spans_a_layout_change(monkeypatch):
    boundary = 1796600000.

    def select(t0, t1, *a):
        if t0 < boundary <= t1:
            raise HTTPException(400, 'Split this selection at the dated layout boundary')
        return dict(id='new' if t0 >= boundary else 'old', path='unused')
    monkeypatch.setattr(science, 'select_layout', select)
    night_mean.check_layout((boundary + 10, boundary + 3610), boundary + 7200, boundary + 9000)  # same layout
    for window in ((boundary - 1800, boundary + 1800), (boundary - 7200, boundary - 3600)):
        with pytest.raises(HTTPException) as exc:
            night_mean.check_layout(window, boundary + 7200, boundary + 9000)
        assert exc.value.status_code == 422 and night_mean.LAYOUT_CHANGED in exc.value.detail


def test_other_frequency_channels_in_the_window_are_refused_plainly(night, monkeypatch):
    client, _, z, times, window, _ = night
    original = movie.row_axes

    def axes(rows, resolution, root, t0, t1):
        nchan, top, bw, stamps = original(rows, resolution, root, t0, t1)
        return (nchan, top + bw, bw, stamps) if (t0, t1) == window else (nchan, top, bw, stamps)
    monkeypatch.setattr(movie, 'row_axes', axes)
    m = table(client, night='auto')
    r = get(client, m['chunks'][-1]['url'], 'amp')
    assert r.status_code == 422 and r.json()['detail'] == f'{night_mean.UNAVAILABLE}: {night_mean.OTHER_CHANNELS}'
    r = client.get('/api/science/array/pairs', params=dict(pairs='2:8', t0=times[20], t1=times[32], resolution='full',
                                                           night='auto', night_inputs='2,8,18', quantity='real'))
    assert r.status_code == 422 and night_mean.OTHER_CHANNELS in r.json()['detail']


def test_expired_window_text_is_the_one_the_page_matches():
    from pathlib import Path
    page = Path(__file__).resolve().parents[1] / 'frontend/src/components/vis/nightTemplate.ts'
    assert f"'{night_mean.EXPIRED}'" in page.read_text()


@pytest.mark.parametrize('source', ['raw', 'cyg-a'])
def test_pair_route_reversed_pairs_and_a_fringe_reference(night, monkeypatch, source):
    """Imag and phase of a reversed pair are the conjugate's; with a source reference the pair is
    subtracted first, then fringe-stopped."""
    from casm_monitor.web import vis
    client, _, z, times, window, _ = night
    monkeypatch.setattr(vis, 'input_positions', lambda path: {i: np.asarray(p, float) for i, p in POSITIONS.items()})
    rows = slice(20, 33)
    params = dict(pairs='18:8,2:8', t0=times[20], t1=times[32], resolution='full', night='auto', night_inputs='2,8,18',
                  reference=source)
    s = server_template(z, times, window)
    stored = z[rows][:, [1, 4]].astype(np.complex128) - np.stack([s[1], s[4]])[None]  # (2, 8) and (8, 18)
    if source != 'raw':
        freq = 484.25 - np.arange(NCHAN) * 1.953125
        pos = np.asarray([POSITIONS[i] for i in (2, 8, 18)], float)
        stored = vis_ops.fringe_stop_source(source, stored, freq, pos, [(0, 1), (1, 2)], times[rows])
    stored = stored.astype(np.complex64)
    shown = {18: np.conj(stored[:, 1]), 2: stored[:, 0]}  # V(18, 8) = conj V(8, 18)
    for quantity in ('imag', 'phase', 'real'):
        r = client.get('/api/science/array/pairs', params=params | dict(quantity=quantity))
        assert r.status_code == 200, r.text
        for k, target in enumerate((18, 2)):
            expected = science_array.image_tile(science_array.preview_value(shown[target][:, None], None, quantity)[:, 0],
                                                times[rows], quantity)
            assert r.json()['panels'][k]['tile'] == expected, (quantity, target)


# The real night-window table (no monkeypatch): display ends across noon, midnight and both DST changes.
def pt_time(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=LOCAL).timestamp()


@pytest.mark.parametrize('end, morning', [
    ((2026, 12, 7, 11, 59), '2026-12-07'), ((2026, 12, 7, 12, 1), '2026-12-07'),
    ((2026, 12, 7, 23, 59), '2026-12-07'), ((2026, 12, 8, 0, 1), '2026-12-07'),
    ((2026, 12, 8, 9, 0), '2026-12-08'),
    # March windows are in the evening: the night of Mar 14 is Mar 13 21:55 to 23:55 PST, of Mar 15 Mar 14 22:50 PDT
    # to 00:50 PDT (05:55 and 05:50 UTC). November: 04:35 PDT on Nov 6, 03:35 PST on Nov 7 (11:35 UTC both).
    ((2027, 3, 14, 1, 30), '2027-03-14'), ((2027, 3, 14, 11, 0), '2027-03-14'), ((2027, 3, 14, 23, 0), '2027-03-14'),
    ((2027, 3, 15, 1, 0), '2027-03-15'), ((2027, 3, 15, 11, 0), '2027-03-15'),
    ((2027, 11, 7, 1, 30), '2027-11-06'), ((2027, 11, 7, 11, 0), '2027-11-07'), ((2027, 11, 8, 11, 0), '2027-11-08'),
])
def test_choose_on_the_real_table(end, morning):
    from datetime import date as calendar_date, timedelta, timezone
    end = pt_time(*end)
    nights = [calendar_date.fromisoformat(morning) + timedelta(days=d) for d in (-1, 0, 1)]
    windows = {m: night_window.lookup(m) for m in nights}
    rows = rows_at([t for m in nights for t in full(windows[m][:2])])
    chosen = night_mean.choose(Shards(rows), STREAM_FULL, [2, 8, 18], end, 0.)
    m = calendar_date.fromisoformat(morning)
    start, stop, row = windows[m]
    assert chosen['window'] == (start, stop) and stop <= end
    # The window is the row's UTC time of day inside that night (noon PT to noon PT), its length the row's.
    noon_before, noon = night_window.night_span(m)
    assert noon_before <= start < stop <= noon and stop - start == 60 * row['minutes']
    assert datetime.fromtimestamp(start, timezone.utc).strftime('%H:%M') == row['start_utc']


def test_the_real_table_keeps_utc_across_both_dst_changes():
    from datetime import date as calendar_date, timezone
    for before, after in (('2027-03-14', '2027-03-15'), ('2027-11-06', '2027-11-07')):
        a, b = (night_window.lookup(calendar_date.fromisoformat(d)) for d in (before, after))
        utc = [datetime.fromtimestamp(w[0], timezone.utc) for w in (a, b)]
        local = [datetime.fromtimestamp(w[0], LOCAL) for w in (a, b)]
        drift = (utc[1].hour * 60 + utc[1].minute) - (utc[0].hour * 60 + utc[0].minute)
        clock = (local[1].hour * 60 + local[1].minute) % 1440 - (local[0].hour * 60 + local[0].minute) % 1440
        assert abs(drift) <= 10 and abs(clock - drift) == 60, (before, drift, clock)


def test_every_night_table_refusal_is_a_404_naming_the_template(night_without_18, monkeypatch):
    """The page keeps these refusals until the URL or view changes or Refresh (useStripWaterfalls tableRefused)."""
    from pathlib import Path
    client, _, z, times, window, _ = night_without_18
    first, last = float(times[0]), float(times[-1])
    query = night_mean.window_query
    cases = [(query((first - 3600., first)), night_mean.EXPIRED),
             (query((last - 1800., last + 1800.)), 'the requested window ends after the newest data'),
             # Input 18 was wired after the night: 13 of the window's stamps hold it.
             (query((last - 3600., last)), 'the requested window holds 13 of the 21 integrations needed for these antennas')]
    for night_param, text in cases:
        r = client.get('/api/science/array/strips', params=dict(inputs='2,8,18', reference_input=8, night=night_param))
        assert r.status_code == 404 and r.json()['detail'].startswith(f'{night_mean.UNAVAILABLE}: ') and text in r.json()['detail'], r.text
    monkeypatch.setattr(night_window, 'lookup', lambda m: None)
    r = client.get('/api/science/array/strips', params=dict(inputs='2,8,18', reference_input=8, night='auto'))
    assert r.status_code == 404 and r.json()['detail'] == (f'{night_mean.UNAVAILABLE}: no night window in the retained data '
                                                          'holds 80% of its integrations for these antennas')
    page = (Path(__file__).resolve().parents[1] / 'frontend/src/components/vis/nightTemplate.ts').read_text()
    assert f"UNAVAILABLE='{night_mean.UNAVAILABLE}'" in page
