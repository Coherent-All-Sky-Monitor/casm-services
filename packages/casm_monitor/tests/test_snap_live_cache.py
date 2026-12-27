"""SNAP live-view caches and the manifest index: same rows and bytes as plain SQL."""
import json
import shutil
import time
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.responses import JSONResponse

from casm_monitor.web import json_parts
from casm_monitor.web.snap_read_index import SnapReadIndex, ip_from_prefix
from tests.test_snap_spectra import IP, NOW, fixture, module, save

SECOND = '192.0.2.9'
OUTRIGGER = '203.0.113.7'


def old_records(store, ip=None, start=None, end=None, *, last=False):
    """The manifest query the index replaces, verbatim."""
    sql = """SELECT id, t0, path, shape, dtype,
        json_extract(meta,'$.ip') ip,
        json_extract(meta,'$.eq_epoch') eq_epoch,
        json_extract(meta,'$.fft_shift') fft_shift,
        json_extract(meta,'$.acc_len') acc_len,
        json_extract(meta,'$.fs_hz') fs_hz
        FROM shards WHERE stream='snap_read'"""
    args = []
    for clause, value in [("json_extract(meta,'$.ip') = ?", ip), ('t0 >= ?', start), ('t0 <= ?', end)]:
        if value is not None:
            sql += ' AND ' + clause
            args.append(value)
    sql += ' ORDER BY t0 ' + ('DESC, id DESC LIMIT 1' if last else 'ASC, id ASC')
    return [r['id'] for r in store.query(sql, args)]


def old_days(store, ips):
    rows = store.query("SELECT date(t0,'unixepoch') day,COUNT(*) reads,MIN(t0) first,MAX(t0) last "
        "FROM shards WHERE stream='snap_read' AND json_extract(meta,'$.ip') IN (" +
        ','.join('?' for _ in ips) + ") GROUP BY day ORDER BY day DESC", ips)
    return [dict(r) for r in rows]


def seed_manifest(shards):
    """Three boards, a long outage, a pre-epoch archive, equal times and backfill."""
    rows = []
    small = np.ones((12, 4096), dtype='float32')
    for k in range(40):
        rows.append(save(shards, NOW - 400*86400 + k*900, small, ip=IP))
    for k in range(30):
        ts = NOW - 20*86400 + k*900
        rows += [save(shards, ts, small, ip=IP), save(shards, ts + 2, small, ip=SECOND)]
    rows.append(save(shards, NOW - 19*86400, small, ip=OUTRIGGER))  # then offline
    for k in range(25):
        rows.append(save(shards, NOW - 3000 + k*100, small, ip=[IP, SECOND][k % 2]))
    tie = NOW - 50
    rows += [save(shards, tie, small, ip=IP), save(shards, tie, small, ip=IP)]
    rows.append(save(shards, NOW - 86400*2 + 7, small, ip=SECOND))  # backfilled later
    rows.append(save(shards, 86400*3 - .0004, small, ip=IP))  # SQLite rounds to the next day
    shards.write('kafka_bp_full', np.ones((1, 1, 8)), t0=NOW - 10)
    return rows


def compare_all(store, index):
    snapshot = index.snapshot()
    bounds = [None, NOW - 400*86400, NOW - 19*86400 - 1, NOW - 19*86400, NOW - 3000, NOW - 50, NOW, NOW + 1]
    for ip in [None, IP, SECOND, OUTRIGGER, 'not-configured']:
        for start in bounds:
            for end in bounds:
                for last in (False, True):
                    got = [i for i, _ in snapshot.select(ip, start, end, last=last)]
                    assert got == old_records(store, ip, start, end, last=last), (ip, start, end, last)
    for ips in ([IP], [IP, SECOND, OUTRIGGER], [OUTRIGGER], ['not-configured']):
        assert snapshot.saved_days(ips) == old_days(store, ips)


def test_index_selects_the_rows_of_the_manifest_sql(fixture):
    _, store, shards, settings = fixture
    seed_manifest(shards)
    index = SnapReadIndex(settings.db_path)
    compare_all(store, index)
    assert index.rebuilds == 1
    # New reads extend the index without another full scan.
    save(shards, NOW + 5, ip=OUTRIGGER)
    save(shards, NOW - 10, ip=SECOND)
    compare_all(store, index)
    assert index.rebuilds == 1
    # A deleted row cannot be patched incrementally; the index rebuilds.
    newest = old_records(store, IP, last=True)[0]
    store.execute('DELETE FROM shards WHERE id=?', (newest,))
    compare_all(store, index)
    assert index.rebuilds == 2
    store.execute("DELETE FROM shards WHERE stream='snap_read'")
    compare_all(store, index)


def test_index_meta_prefix_falls_back_to_sql(fixture):
    _, store, shards, settings = fixture
    plain = save(shards, NOW - 30)
    # Key order, escapes and missing IPs use json_extract itself.
    store.execute("UPDATE shards SET meta=? WHERE id=?",
                  (json.dumps({'eq_epoch': 'e', 'ip': SECOND, 'eq_coeffs': [1] * 50}), plain['id']))
    escaped = save(shards, NOW - 20)
    store.execute("UPDATE shards SET meta=? WHERE id=?", ('{"ip": "192.0.2.\\u0031", "x": 1}', escaped['id']))
    missing = save(shards, NOW - 10)
    store.execute("UPDATE shards SET meta=NULL WHERE id=?", (missing['id'],))
    index = SnapReadIndex(settings.db_path)
    snapshot = index.snapshot()
    assert [i for i, _ in snapshot.select(SECOND)] == [plain['id']]
    assert [i for i, _ in snapshot.select(IP)] == [escaped['id']]
    assert snapshot.select(None, NOW - 11)[0][0] == missing['id']
    assert ip_from_prefix(b'{"ip": "1.2.3.4", "role"') == '1.2.3.4'
    assert ip_from_prefix(b'{"ip": "1.2\\"') is None and ip_from_prefix(b'{"role": "a"') is None
    assert ip_from_prefix(b'{"ip": "' + b'9' * 80) is None


@pytest.mark.parametrize('values', [
    [0.0, -0.0, 1e-5, -1e-5, 5e-5, -5e-5, 0.00015, 2.67465, -80.12345, 1e-300, 123456.78905],
    [np.nextafter(2.00005, 3), np.nextafter(2.00005, 0), -79.99995, 79.99995, 1e6, -2.5e7, 3e300],
    [np.nan, np.inf, -np.inf, 0.33333333333, -100.00004999999],
])
def test_spectra_json_matches_python_rounding(values):
    row = np.asarray(values, dtype=float)
    db = np.vstack([row, -row, row * 7.123])
    expected = json_parts.dumps([module.json_values(line) for line in db])
    assert module.spectra_json(db) == expected


def test_spectra_json_matches_on_random_spectra():
    rng = np.random.default_rng(7)
    raw = rng.lognormal(-18, 3, size=(12, 4096))
    raw[0, :8] = [0, np.nan, -1, np.inf, 1, 1e-10, 10**-.00005, 10**.00015]
    db = module.power_db(raw)
    assert module.spectra_json(db) == json_parts.dumps([module.json_values(line) for line in db])


def old_spectra_bytes(client, url):
    """Render the reply as FastAPI's JSONResponse would, from the decoded body."""
    return JSONResponse(client.get(url).json()).body


def test_live_reply_bytes_and_gzip_framing(fixture):
    client, _, shards, _ = fixture
    a = np.full((12, 4096), 1e-8, dtype='float32')
    a[3, :4] = [0, np.nan, -1, 2e-3]
    save(shards, values=a)
    plain = client.get('/api/snap-workspace/spectra', headers={'accept-encoding': 'identity'})
    zipped = client.get('/api/snap-workspace/spectra', headers={'accept-encoding': 'gzip'})
    assert plain.headers.get('content-encoding') is None and zipped.headers['content-encoding'] == 'gzip'
    assert 'accept-encoding' in zipped.headers['vary'].lower()
    assert plain.content == zipped.content == old_spectra_bytes(client, '/api/snap-workspace/spectra')
    body = plain.json()
    assert body['boards'][0]['spectra_db'][3][:4] == [None, None, None, -26.9897]
    assert body['boards'][0]['zero_channels'][3] == 1 and body['boards'][0]['invalid_channels'][3] == 2
    assert list(body) == ['boards', 'at', 'lst', 'freq_mhz', 'channels', 'units', 'configured_interval_s',
                          'selected_at', 'selected_ids']


def test_coded_spectra_reply_is_the_full_one_with_the_same_channels_in_steps(fixture):
    from tests.test_spectrum_codes import decode
    client, _, shards, _ = fixture
    a = np.random.default_rng(3).uniform(1e-9, 1e-3, size=(12, 4096)).astype('float32')
    a[3, :3] = [0, np.nan, -1]
    save(shards, values=a)
    full, coded = (client.get('/api/snap-workspace/spectra' + q).json() for q in ('', '?codes=true'))
    assert coded.pop('spectrum_step_db') == .01
    for old, new in zip(full['boards'], coded['boards']):
        texts = new.pop('spectra_codes')
        for row, text in zip(old.pop('spectra_db'), texts):
            out = decode(text, dict(kind='linear', step=.01))
            want = np.array(row, dtype=float)
            assert out.shape == (4096,) and np.array_equal(np.isnan(out), np.isnan(want))
            assert np.nanmax(np.abs(out - want)) <= .005 + 1e-4
    assert coded == full
    assert client.get('/api/snap-workspace/spectra').json()['boards'][0]['spectra_db'][3][:3] == [None] * 3


def test_spectra_cache_hit_and_new_read_invalidation(fixture, monkeypatch):
    client, _, shards, _ = fixture
    first = save(shards, NOW - 900, np.full((12, 4096), 1e-8, dtype='float32'))
    calls = []
    original = module.spectra_json
    monkeypatch.setattr(module, 'spectra_json', lambda db: calls.append(1) or original(db))
    url = '/api/snap-workspace/spectra'
    one = client.get(url).json()
    two = client.get(url).json()
    assert one == two and len(calls) == 1  # Second request reuses the encoded spectra.
    second = save(shards, NOW - 100, np.full((12, 4096), 1e-6, dtype='float32'))
    three = client.get(url).json()
    assert len(calls) == 2
    assert three['boards'][0]['shard_id'] == second['id'] != first['id']
    assert three['boards'][0]['spectra_db'][0][0] == -60


def test_status_fields_are_never_cached(fixture, monkeypatch):
    client, _, shards, _ = fixture
    save(shards, NOW - 100)
    url = '/api/snap-workspace/spectra'
    monkeypatch.setattr(module, 'latest_reads', lambda _: {IP: dict(ts=NOW - 50, errors={})})
    before = client.get(url).json()['boards'][0]
    monkeypatch.setattr(module, 'latest_reads', lambda _: {IP: dict(ts=NOW - 10, errors={'connect': 'refused'})})
    monkeypatch.setattr(module, 'time', clock(wall=NOW + 2000))
    after = client.get(url).json()['boards'][0]
    assert before['spectra_db'] == after['spectra_db']
    assert before['stale'] is False and after['stale'] is True
    assert before['latest_errors'] == {} and after['latest_errors'] == {'connect': 'refused'}
    assert before['control_status'] != after['control_status'] == 'unavailable'


def clock(wall=None, steady=None):
    """A fixed clock for the module under test only; the event loop keeps the real one."""
    return SimpleNamespace(time=time.time if wall is None else (lambda: wall),
                           monotonic=time.monotonic if steady is None else (lambda: steady))


def own_client(settings):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from casm_monitor.store import Store
    reader = Store(settings.db_path, store_root=settings.store_root, read_only=True)
    router = module.build_router(settings, reader)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), router, reader


def test_spectra_cache_byte_bound(fixture, monkeypatch):
    _, _, shards, settings = fixture
    budget = 2 * 1024 * 1024  # each random read charges ~0.85 MB
    monkeypatch.setattr(module, 'SPECTRA_CACHE_BYTES', budget)
    rng = np.random.default_rng(5)
    ids = [save(shards, NOW - 5000 + k*10, rng.lognormal(-18, 3, (12, 4096)).astype('float32'))['id'] for k in range(6)]
    client, router, reader = own_client(settings)
    try:
        for key in ids:
            assert client.get(f'/api/snap-workspace/spectra?ids={key}').status_code == 200
        keys, charged = router.spectra_cache()
        assert 0 < len(keys) < len(ids) and charged <= budget
        assert [k[0] for k in keys] == ids[-len(keys):]  # Least recently used leave first.
        # Charged bytes bound the true size of the cached text and segments.
        assert client.get(f'/api/snap-workspace/spectra?ids={ids[-1]}').status_code == 200
        assert router.spectra_cache()[0][-1][0] == ids[-1]
    finally:
        reader.close()


def test_changed_shard_file_is_not_served_from_cache(fixture):
    client, _, shards, _ = fixture
    row = save(shards, NOW - 100, np.full((12, 4096), 1e-8, dtype='float32'))
    url = f'/api/snap-workspace/spectra?ids={row["id"]}'
    assert client.get(url).json()['boards'][0]['spectra_db'][0][0] == -80
    shutil.rmtree(row['path'])
    board = client.get(url).json()['boards'][0]
    assert board['spectra_db'] is None and board['error'].startswith('Saved spectrum unavailable')


def test_changes_cache_covers_every_board(fixture, monkeypatch):
    client, _, shards, settings = fixture
    with settings.snap_map_csv.open('a') as f:
        for n, ip in enumerate(['192.0.2.9', '192.0.2.4', '192.0.2.6', '192.0.2.8']):
            f.write(f'1,{"BCDE"[n]},{n+1},{ip}\n')
    for k in range(8):
        save(shards, NOW - 100 - (7-k)*900, np.ones((12, 4096), dtype='float32'))
    from casm_monitor.web import snap_changes
    calls = []
    original = snap_changes.assess
    monkeypatch.setattr(snap_changes, 'assess', lambda *a, **k: calls.append(1) or original(*a, **k))
    first = client.get('/api/snap-workspace/changes').json()
    computed = len(calls)
    assert computed == 5 * 12  # Five boards, twelve inputs each.
    monkeypatch.setattr(module, 'time', clock(wall=NOW + 600))  # past the old 120 s reuse window
    second = client.get('/api/snap-workspace/changes').json()
    assert len(calls) == computed
    assert [i['label'] for i in first['inputs']] == [i['label'] for i in second['inputs']]
    save(shards, NOW + 500, np.ones((12, 4096), dtype='float32'))
    client.get('/api/snap-workspace/changes')
    assert len(calls) == computed + 12  # Only the board with the new read is assessed again.


def test_changes_retry_a_read_that_failed_to_load(fixture, monkeypatch):
    client, store, shards, settings = fixture
    rows = [save(shards, NOW - 100 - (7-k)*900, np.ones((12, 4096), dtype='float32')) for k in range(8)]
    good = rows[-1]['path']
    store.execute('UPDATE shards SET path=? WHERE id=?', (str(settings.store_root / 'gone.zarr'), rows[-1]['id']))
    url = '/api/snap-workspace/changes'
    assert client.get(url).json()['inputs'][0]['label'] == 'Saved spectrum unavailable'
    store.execute('UPDATE shards SET path=? WHERE id=?', (good, rows[-1]['id']))
    assert client.get(url).json()['inputs'][0]['label'] == 'Saved spectrum unavailable'  # within 120 s
    monkeypatch.setattr(module, 'time', clock(steady=time.monotonic() + 121))
    assert client.get(url).json()['inputs'][0]['label'] != 'Saved spectrum unavailable'


def test_saved_days_follow_new_reads(fixture):
    client, store, shards, _ = fixture
    save(shards, NOW - 400*86400)
    first = client.get('/api/snap-workspace/spectra-days').json()['days']
    save(shards, NOW - 100)
    second = client.get('/api/snap-workspace/spectra-days').json()['days']
    assert len(first) == 1 and len(second) == 2
    assert second == old_days(store, [IP])


def test_prewarm_fills_live_caches_without_writes(fixture, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from casm_monitor.store import Store
    _, store, shards, settings = fixture
    save(shards, NOW - 100)
    reader = Store(settings.db_path, store_root=settings.store_root, read_only=True)
    try:
        router = module.build_router(settings, reader)
        calls = []
        original = module.spectrum_codes.db_text
        monkeypatch.setattr(module.spectrum_codes, 'db_text', lambda db: calls.append(1) or original(db))
        router.prewarm()
        assert len(calls) == 1
        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            assert client.get('/api/snap-workspace/spectra?codes=true').json()['boards'][0]['spectra_codes']
            assert client.get('/api/snap-workspace/changes').status_code == 200
        assert len(calls) == 1  # The first visit reused the prewarmed spectra.
        assert store.query('SELECT COUNT(*) n FROM jobs')[0]['n'] == 0
        assert store.query('SELECT COUNT(*) n FROM watermarks')[0]['n'] == 0
    finally:
        reader.close()
