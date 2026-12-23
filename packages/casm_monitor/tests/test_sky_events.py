"""Sky events for the Visibilities elevation strip: times and 5 min elevations against an independent astropy
search, Cas A never setting, span checks, the day cache, day boundaries and DST dates, and the route off the
event loop."""
import gzip
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from fastapi.testclient import TestClient

pytest.importorskip("casm_vis_analysis")

from casm_monitor.web import sky_events
from casm_monitor.web.app import create_app

DAY = 86400


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc).timestamp()


@pytest.fixture(autouse=True)
def fresh_cache():
    sky_events._DAYS.clear()
    yield
    sky_events._DAYS.clear()


def independent_alt(t):
    """Elevations (deg) at Unix times ``t`` from astropy alone: own site, own coordinates."""
    from astropy import units as u
    from astropy.coordinates import AltAz, EarthLocation, SkyCoord, get_body
    from astropy.time import Time
    from astropy.utils import iers
    site = EarthLocation(lat=37.2339 * u.deg, lon=-118.2821 * u.deg, height=1222. * u.m)
    when = Time(t, format='unix')
    frame = AltAz(obstime=when, location=site)
    with iers.conf.set_temp('auto_download', False), iers.conf.set_temp('auto_max_age', None):
        coords = {'sun': get_body('sun', when, site), 'cyg-a': SkyCoord(299.868167 * u.deg, 40.733917 * u.deg),
                  'cas-a': SkyCoord(350.85 * u.deg, 58.815 * u.deg),
                  'tau-a': SkyCoord(83.6330833333 * u.deg, 22.0145 * u.deg)}
        return {s: c.transform_to(frame).alt.deg for s, c in coords.items()}


def independent(day0):
    """Rise, set and transit times of the UTC day starting at ``day0`` from astropy alone: 20 s samples,
    linear crossings and the sample maximum or minimum."""
    t = np.arange(day0 - 3600, day0 + DAY + 3600, 20.)
    alt = independent_alt(t)
    out = []
    for s, a in alt.items():
        up = a >= 0
        for k in np.flatnonzero(up[1:] != up[:-1]):
            out.append((s, 'rise' if up[k + 1] else 'set', t[k] + 20. * a[k] / (a[k] - a[k + 1])))
        inner = np.arange(1, len(a) - 1)
        for k in inner[(a[inner] > a[inner - 1]) & (a[inner] >= a[inner + 1])]:
            out.append((s, 'transit', t[k]))
        for k in inner[(a[inner] < a[inner - 1]) & (a[inner] <= a[inner + 1])]:
            out.append((s, 'lower_transit', t[k]))
    return [e for e in out if day0 <= e[2] < day0 + DAY]


@pytest.mark.parametrize('date', ['2026-12-21', '2027-06-21', '2027-03-20'])
def test_event_times_match_an_independent_astropy_search(date):
    day0 = datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp()
    got = sky_events.events(day0, day0 + DAY)['events']
    want = [e for e in independent(day0) if not (e[1] == 'lower_transit' and e[0] in ('sun', 'cyg-a', 'tau-a'))]
    assert sorted((e['source'], e['kind']) for e in got) == sorted((s, k) for s, k, _ in want)
    worst = 0.
    for s, k, t in want:
        match = min((e for e in got if (e['source'], e['kind']) == (s, k)), key=lambda e: abs(e['time'] - t))
        worst = max(worst, abs(match['time'] - t))
    # The independent search resolves 20 s for extrema; the server refines to well under that.
    assert worst < 60., worst
    assert worst < 15., worst


@pytest.mark.parametrize('date', ['2026-12-21', '2027-06-21', '2027-03-20'])
def test_elevation_samples_match_an_independent_astropy_computation(date):
    """Every 5 min, from the last sample at or before the start to the first at or after the end, across a UTC
    day boundary, within 0.05 deg of astropy."""
    day0 = datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp()
    r = sky_events.events(day0 + 1234.5, day0 + DAY + 600)
    e = r['elevation']
    assert e['step_s'] == 300 and e['start'] == day0 + 1200 and set(e['deg']) == {'sun', 'cyg-a', 'cas-a', 'tau-a'}
    n = {len(v) for v in e['deg'].values()}
    assert n == {int((DAY + 600 - 1200) / 300) + 1}
    t = e['start'] + 300. * np.arange(n.pop())
    assert t[0] <= r['start'] and t[-1] >= r['end']
    want = independent_alt(t)
    for s, values in e['deg'].items():
        worst = float(np.max(np.abs(np.asarray(values) - want[s])))
        assert worst < .05, (s, worst)
    # A one-day request gives the same samples where the spans overlap.
    one = sky_events.events(day0 + DAY, day0 + DAY + 600)['elevation']
    assert one['start'] == day0 + DAY and one['deg']['sun'] == e['deg']['sun'][-3:]


def test_cas_a_never_sets_at_ovro():
    """Over a year (one day per fortnight) Cas A has upper and lower transits, never a rise or set, and is up throughout."""
    start = utc(2027, 1, 1)
    lowest = 90.
    for k in range(26):
        d0 = start + 14 * k * DAY
        r = sky_events.events(d0, d0 + DAY)
        cas = [e for e in r['events'] if e['source'] == 'cas-a']
        assert {e['kind'] for e in cas} <= {'transit', 'lower_transit'} and cas
        assert r['up']['cas-a'] == [[d0, d0 + DAY]]
        lowest = min([lowest] + [e['elevation_deg'] for e in cas if e['kind'] == 'lower_transit'])
    assert 5. < lowest < 7., lowest  # lower culmination: 58.8 + 37.2 - 90 deg
    # Sun, Cyg A and Tau A rise and set every day.
    r = sky_events.events(start, start + DAY)
    for s in ('sun', 'cyg-a', 'tau-a'):
        assert {e['kind'] for e in r['events'] if e['source'] == s} == {'rise', 'transit', 'set'}


def test_transit_elevations_and_rise_set_at_the_horizon():
    d0 = utc(2026, 12, 7)
    events = {(e['source'], e['kind']): e for e in sky_events.events(d0, d0 + DAY)['events']}
    assert events[('sun', 'rise')]['elevation_deg'] == 0. and events[('sun', 'set')]['elevation_deg'] == 0.
    assert abs(events[('cyg-a', 'transit')]['elevation_deg'] - 86.5) < .2   # 90 - |37.23 - 40.73|
    assert abs(events[('cas-a', 'transit')]['elevation_deg'] - 68.4) < .2   # 90 - (58.8 - 37.2)
    assert 29. < events[('sun', 'transit')]['elevation_deg'] < 31.


def test_up_intervals_follow_rise_and_set_and_span_days():
    d0 = utc(2026, 12, 7)
    r = sky_events.events(d0 - 6 * 3600, d0 + 30 * 3600)
    for s in ('sun', 'cyg-a', 'tau-a'):
        ev = [e for e in r['events'] if e['source'] == s and e['kind'] in ('rise', 'set')]
        spans = r['up'][s]
        edges = [t for span in spans for t in span if r['start'] < t < r['end']]
        assert edges == [e['time'] for e in ev]
        for a, b in spans:
            assert r['start'] <= a < b <= r['end']
    # The Sun is up across no UTC midnight in December at OVRO, but the intervals ignore day buckets anyway:
    # one span of a two-day request equals the joined spans of its days.
    whole = sky_events.events(d0, d0 + 2 * DAY)
    parts = [sky_events.events(d0, d0 + DAY), sky_events.events(d0 + DAY, d0 + 2 * DAY)]
    assert whole['events'] == parts[0]['events'] + [e for e in parts[1]['events'] if e['time'] > d0 + DAY]
    cyg = whole['up']['cyg-a']
    joined = parts[0]['up']['cyg-a'][:-1] + [[parts[0]['up']['cyg-a'][-1][0], parts[1]['up']['cyg-a'][0][1]]] + parts[1]['up']['cyg-a'][1:]
    assert parts[0]['up']['cyg-a'][-1][1] == d0 + DAY == parts[1]['up']['cyg-a'][0][0]  # Cyg A up at that midnight
    assert cyg == joined


@pytest.mark.parametrize('dst', ['2027-03-14', '2027-11-07'])
def test_events_are_utc_across_daylight_saving_dates(dst):
    """Sunrise in UTC moves by about a minute a day across a DST date; the clock change only affects display."""
    d = datetime.fromisoformat(dst).replace(tzinfo=timezone.utc)
    rises = []
    for k in (-1, 0, 1):
        d0 = (d + timedelta(days=k)).timestamp()
        rises += [e['time'] for e in sky_events.events(d0, d0 + DAY)['events'] if (e['source'], e['kind']) == ('sun', 'rise')]
    steps = np.diff(rises) - DAY
    assert len(rises) == 3 and np.all(np.abs(steps) < 120.), steps


def test_events_inside_the_span_only_and_reply_small():
    d0 = utc(2026, 12, 7, 5)
    r = sky_events.events(d0, d0 + DAY)
    assert all(d0 <= e['time'] <= d0 + DAY for e in r['events'])
    body = json.dumps(r, separators=(',', ':')).encode()
    # The app's gzip (level 3) carries the 24 h reply in under 12 kB.
    assert len(gzip.compress(body, compresslevel=3)) < 12 * 1024, len(body)
    assert set(r) == {'version', 'start', 'end', 'horizon_deg', 'refraction', 'events', 'up', 'elevation'}
    assert set(r['events'][0]) == {'source', 'kind', 'time', 'elevation_deg'}


@pytest.mark.parametrize('start,end', [(None, 1.8e9), (1.8e9, None), (1.8e9, 1.8e9), (1.8e9 + 10, 1.8e9),
                                       (float('nan'), 1.8e9), (1.8e9, float('inf')), (1.8e9, 1.8e9 + 8 * DAY + 1),
                                       (100., 200.), (4.2e9, 4.2e9 + 10)])
def test_span_checks(start, end):
    with pytest.raises(sky_events.HTTPException) as e:
        sky_events.check_span(start, end)
    assert e.value.status_code == 400


def test_eight_days_is_allowed():
    assert sky_events.check_span(1.8e9, 1.8e9 + 8 * DAY) == (1.8e9, 1.8e9 + 8 * DAY)


def stub_day():
    return {s: dict(up_at_start=False, events=[], samples=(0.,) * sky_events.SAMPLES) for s, _, _ in sky_events.SOURCES}


def test_one_computation_per_day_at_a_time_and_errors_are_not_kept(monkeypatch):
    gate, started, calls = threading.Event(), threading.Event(), []

    def slow(day):
        calls.append(day)
        started.set()
        gate.wait(5)
        return stub_day()
    monkeypatch.setattr(sky_events, '_compute_day', slow)
    results = []
    workers = [threading.Thread(target=lambda: results.append(sky_events.day_events(20000))) for _ in range(6)]
    workers[0].start()
    started.wait(5)
    for w in workers[1:]:
        w.start()
    time.sleep(.1)
    gate.set()
    for w in workers:
        w.join()
    assert calls == [20000] and len(results) == 6 and all(r is results[0] for r in results)
    assert not sky_events._FLIGHTS

    def failing(day):
        calls.append(day)
        raise RuntimeError('ephemeris unavailable')
    monkeypatch.setattr(sky_events, '_compute_day', failing)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            sky_events.day_events(20001)
    assert calls == [20000, 20001, 20001] and 20001 not in sky_events._DAYS and not sky_events._FLIGHTS


def test_day_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(sky_events, '_compute_day', lambda day: stub_day())
    for day in range(20000, 20000 + 3 * sky_events.DAYS):
        sky_events.day_events(day)
    assert len(sky_events._DAYS) == sky_events.DAYS
    assert list(sky_events._DAYS)[-1] == 20000 + 3 * sky_events.DAYS - 1


def test_compute_takes_only_the_shared_ephemeris_lock(monkeypatch):
    """The day computation holds calibration_planning's lock, never the cache lock (no lock-order inversion)."""
    from casm_monitor.web import calibration_planning
    seen = []
    real = sky_events._elevations

    def spy(name, times):
        seen.append((calibration_planning._LOCK.locked(), sky_events._LOCK.locked()))
        return real(name, times)
    monkeypatch.setattr(sky_events, '_elevations', spy)
    sky_events.day_events(20430)
    assert seen and all(s == (True, False) for s in seen)


@pytest.fixture
def client(settings, store, monkeypatch):
    monkeypatch.delenv('CASM_MONITOR_WORKSPACE', raising=False)
    with TestClient(create_app(settings, read_only=True)) as c:
        yield c


def test_route_reply_caching_and_refusals(client):
    d0 = utc(2026, 12, 7)
    r = client.get(f'/api/science/sky-events?start={d0}&end={d0 + 2 * DAY}', headers={'Accept-Encoding': 'gzip'})
    assert r.status_code == 200 and r.headers['content-type'] == 'application/json'
    assert r.headers['cache-control'] == 'private, max-age=86400' and r.headers['etag'].startswith('W/"sky3-')
    assert r.json() == json.loads(json.dumps(sky_events.events(d0, d0 + 2 * DAY)))
    old_tag = r.headers['etag'].replace('sky3-', 'sky2-')
    updated = client.get(f'/api/science/sky-events?start={d0}&end={d0 + 2 * DAY}', headers={'If-None-Match': old_tag})
    assert updated.status_code == 200 and 'tau-a' in updated.json()['elevation']['deg']
    # Two whole days (the page's usual request) gzipped on the wire.
    assert r.headers['content-encoding'] == 'gzip' and int(r.headers['content-length']) < 12 * 1024
    again = client.get(f'/api/science/sky-events?start={d0}&end={d0 + 2 * DAY}', headers={'If-None-Match': r.headers['etag']})
    assert again.status_code == 304 and again.headers['etag'] == r.headers['etag']
    other = client.get(f'/api/science/sky-events?start={d0}&end={d0 + DAY}')
    assert other.headers['etag'] != r.headers['etag']
    for query in ('', f'start={d0}', f'start={d0 + 10}&end={d0}', f'start=nan&end={d0}', f'start={d0}&end={d0 + 9 * DAY}', 'start=x&end=y'):
        refused = client.get('/api/science/sky-events?' + query)
        assert refused.status_code in (400, 422) and refused.status_code == (422 if 'x' in query else 400), (query, refused.status_code)


def test_route_does_not_block_the_event_loop(client, monkeypatch):
    """A slow day computation runs in a worker thread: another request is answered meanwhile."""
    gate, started = threading.Event(), threading.Event()

    def slow(day):
        started.set()
        gate.wait(10)
        return stub_day()
    monkeypatch.setattr(sky_events, '_compute_day', slow)
    replies = []
    worker = threading.Thread(target=lambda: replies.append(client.get('/api/science/sky-events?start=1800000000&end=1800086400')))
    worker.start()
    assert started.wait(5)
    t = time.monotonic()
    other = client.get('/api/instance')
    elapsed = time.monotonic() - t
    gate.set()
    worker.join(10)
    assert other.status_code == 200 and elapsed < 2., elapsed
    assert replies and replies[0].status_code == 200
