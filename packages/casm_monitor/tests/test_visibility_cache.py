"""Offline row-cache equivalence, invalidation, budgets and concurrency."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import time

import numpy as np
import pytest

pytest.importorskip("casm_io")

from casm_monitor.web import vis, science
from casm_monitor.web.visibility_cache import RowCache, shard_identity, row_cost
from casm_monitor.web.visibility_metrics import capture


@pytest.fixture
def cache(monkeypatch):
    value = RowCache(2 * 1024**2)
    monkeypatch.setattr(vis, 'ROW_CACHE', value)
    return value


def write(writer, start, inputs=(8, 18), times=None):
    times = [start, start+100] if times is None else times
    n = len(inputs) * (len(inputs)+1)//2
    cube = (np.arange(2*n*4).reshape(2,n,4) + 1j*start).astype('complex64')
    cube[0,0,0] = np.nan
    row = writer.write('vis_avg8', cube, t0=start, t1=start+100,
                       meta=dict(inputs=list(inputs), t=times, nchan=4,
                                 freq_top_mhz=440, chan_bw_mhz=10))
    return row


def series(settings, store, pairs=((8,8),(8,18)), start=0, end=2000, rows=None):
    return vis.VisStore(settings, store).series('vis_avg8', start, end, pairs,
                                               allow_full_fallback=False, rows=rows)


def same(a, b):
    for x, y in zip(a[:3], b[:3]):
        assert x.dtype == y.dtype and x.shape == y.shape
        assert x.tobytes() == y.tobytes()
    assert a[3] == b[3]


def test_warm_rolling_new_backfilled_and_deleted_shards(cache, settings, store, shard_writer):
    first = write(shard_writer, 100)
    write(shard_writer, 500)
    cold = series(settings, store)
    with capture() as profile:
        same(cold, series(settings, store, start=1, end=1999))
    assert profile.counts['row_hits'] == 4
    assert profile.counts.get('shard_opens', 0) == 0
    write(shard_writer, 300)  # Middle-of-window backfill, not an append watermark.
    with capture() as profile:
        backfill = series(settings, store)
    assert profile.counts['shard_opens'] == 1
    assert backfill[1].tolist() == [100,200,300,400,500,600]
    store.execute('DELETE FROM shards WHERE id=?', (first['id'],))
    assert series(settings, store)[1].tolist() == [300,400,500,600]


def test_input_growth_mutation_and_row_sharing(cache, settings, store, shard_writer):
    write(shard_writer, 100, inputs=(8,))
    write(shard_writer, 500)
    before = series(settings, store)
    assert np.isnan(before[0][:2,1]).all()
    before[0][:] = 12+7j
    with capture() as profile:
        after = series(settings, store, pairs=((8,18),(18,8),(8,8)))
    assert profile.counts.get('shard_opens', 0) == 0
    np.testing.assert_equal(after[0][:,0], after[0][:,1])
    assert np.isnan(after[0][:2,0]).all()
    assert not np.all(after[0][2:] == 12+7j)
    assert all(not item[0].flags.writeable and item[0].flags.owndata
               for item in cache._entries.values())


def test_exact_uncached_equivalence_and_timestamp_fallback(cache, settings, store, shard_writer, monkeypatch):
    write(shard_writer, 100, times=[100])
    with capture() as profile:
        cached = series(settings, store)
    assert profile.counts['timestamp_fallback_shards'] == 1
    with capture() as profile:
        same(cached, series(settings, store))
    assert profile.counts['timestamp_fallback_shards'] == 1
    monkeypatch.setattr(vis, 'ROW_CACHE', RowCache(0))
    same(cached, series(settings, store))


def test_metadata_revision_and_missing_file(cache, settings, store, shard_writer):
    row = write(shard_writer, 100)
    original = series(settings, store)
    changed = dict(row, meta=dict(row['meta'], chan_bw_mhz=5))
    with capture() as profile:
        updated = series(settings, store, rows=[changed])
    assert profile.counts['shard_opens'] == 1
    assert not np.array_equal(original[2], updated[2])
    meta = Path(row['path']) / 'data' / 'zarr.json'
    meta.rename(meta.with_suffix('.gone'))
    with pytest.raises(FileNotFoundError):
        series(settings, store)


def test_latest_matrix_does_not_evict_day_history(cache, settings, store, shard_writer):
    write(shard_writer, 100)
    write(shard_writer, 500)
    before = series(settings, store)
    series(settings, store, pairs=((8,8),(8,18),(18,18)),start=600,end=600)
    with capture() as profile:
        same(before, series(settings, store))
    assert profile.counts.get('shard_opens',0) == 0


def test_entry_overhead_covers_retained_python_objects(cache,settings,store,shard_writer):
    import sys
    for start in range(100,1100,200):
        write(shard_writer,start)
    series(settings,store)
    seen=set()
    def size(value):
        if id(value) in seen:
            return 0
        seen.add(id(value))
        total=sys.getsizeof(value)
        if isinstance(value,dict):
            total+=sum(size(k)+size(v) for k,v in value.items())
        elif isinstance(value,(tuple,list)):
            total+=sum(size(v) for v in value)
        return total
    assert size(cache._entries) <= cache.stats()['bytes']


def test_manifest_snapshot_only_once(cache, settings, store, shard_writer, monkeypatch):
    row = write(shard_writer, 100)
    vstore = vis.VisStore(settings, store)
    calls = []
    def listed(*a, **kw):
        calls.append(kw)
        assert len(calls) == 1
        return [row]
    monkeypatch.setattr(vstore.shards, 'list', listed)
    req = science.ScienceRequest(pairs=[(8,18)],t0=0,t1=1000,reference='raw',fmin=400,fmax=450)
    result = science.load_selection(vstore,req,0,1000,{'path':'unused'})
    assert len(calls) == 1 and result[3][0]['id'] == row['id']


def test_budget_bypass_preserves_hot_rows(settings, store, shard_writer, monkeypatch):
    row = write(shard_writer, 100)
    cache = RowCache(row_cost(row))
    monkeypatch.setattr(vis, 'ROW_CACHE', cache)
    hot = series(settings, store, pairs=((8,8),))
    for _ in range(3):
        with capture() as profile:
            series(settings, store, pairs=((8,8),(8,18),(18,18)))
        assert profile.counts['admission_bypass'] == 1
        assert cache.stats()['bytes'] <= cache.max_bytes and cache.stats()['entries'] == 1
    with capture() as profile:
        same(hot, series(settings, store, pairs=((8,8),)))
    assert profile.counts.get('shard_opens', 0) == 0


@pytest.mark.parametrize('fail', [False, True])
def test_single_flight_and_error_not_cached(cache, settings, store, shard_writer, monkeypatch, fail):
    row = write(shard_writer, 100)
    identity = shard_identity(row, str(settings.db_path.resolve()))
    entered, release = threading.Event(), threading.Event()
    calls = []
    def loader(*a, **kw):
        calls.append(1)
        entered.set()
        assert release.wait(5)
        if fail:
            raise OSError('fixture read failure')
        return vis.load_baseline_rows(*a, **kw)
    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(cache.read, row, identity, [0,1], loader, admit=True)]
        assert entered.wait(5)
        jobs += [pool.submit(cache.read, row, identity, [0,1], loader, admit=True) for _ in range(3)]
        # Waiters must join before the owner is allowed to complete.
        time.sleep(.1)
        release.set()
        if fail:
            for job in jobs:
                with pytest.raises(OSError, match='fixture read failure'):
                    job.result(timeout=5)
        else:
            outputs = [job.result(timeout=5) for job in jobs]
            for result in outputs[1:]:
                assert result.tobytes() == outputs[0].tobytes()
            outputs[0][:] = 0
            assert outputs[1].any()
    assert len(calls) == 1
    assert cache.stats()['reserved_bytes'] == cache.stats()['flights'] == 0
    if fail:
        assert cache.stats()['entries'] == 0
        cache.read(row, identity, [0,1], vis.load_baseline_rows, admit=True)
        assert cache.stats()['entries'] == 2


def test_unknown_shape_and_actual_allocation_are_not_admitted(cache, settings, store, shard_writer):
    row = write(shard_writer, 100)
    unknown = dict(row, shape=[])
    identity = shard_identity(unknown, 'fixture')
    assert not cache.prepare([(unknown, identity, [0])], 'fixture','vis_avg8',0)
    wrong = dict(row, shape=[1,3,1])
    cache.read(wrong, shard_identity(wrong,'fixture'), [0], vis.load_baseline_rows, admit=True)
    assert cache.stats()['entries'] == 0
    assert cache.stats()['reserved_bytes'] == 0


@pytest.mark.parametrize('reference', ['raw','sun'])
def test_reference_transform_cannot_change_cached_raw_rows(cache,settings,store,shard_writer,monkeypatch,reference):
    start=1789315200.
    write(shard_writer,start)
    monkeypatch.setattr(science,'input_positions',lambda path:{8:(0,0,0),18:(0,10,0)})
    req=science.ScienceRequest(pairs=[(8,18)],t0=start,t1=start+100,reference=reference,fmin=400,fmax=450)
    def read():
        return science.load_selection(vis.VisStore(settings,store),req,req.t0,req.t1,{'path':'fixture'})
    first=read()
    second=read()
    assert first[0].tobytes()==second[0].tobytes()
    first[0][:]=999+22j
    assert read()[0].tobytes()==second[0].tobytes()
    monkeypatch.setattr(vis,'ROW_CACHE',RowCache(0))
    uncached=read()
    for index in range(3):
        assert uncached[index].tobytes()==second[index].tobytes()
    assert uncached[3:]==second[3:]


@pytest.mark.parametrize('budget', [2 * 1024**2, 0], ids=['cached', 'uncached'])
def test_parallel_reads_equal_serial_and_propagate_errors(settings, store, shard_writer, monkeypatch, budget):
    from casm_monitor.web import work_pools
    monkeypatch.setattr(work_pools, 'READ_WORKERS', 4)
    for start in range(100, 1100, 200):
        write(shard_writer, start)
    write(shard_writer, 1300, inputs=(8,))  # a shard without input 18
    vstore = vis.VisStore(settings, store)
    rows = list(reversed(vstore.shards.list('vis_avg8', t0=0, t1=2000)))  # manifest not in time order

    def run(parallel):
        return vstore.series('vis_avg8', 0, 2000, ((8,8),(8,18)), allow_full_fallback=False,
                             rows=rows, parallel_reads=parallel)
    monkeypatch.setattr(vis, 'ROW_CACHE', RowCache(budget))
    serial = run(False)
    cache = RowCache(budget)
    monkeypatch.setattr(vis, 'ROW_CACHE', cache)
    cold = run(True)
    same(serial, cold)
    with capture() as profile:
        same(serial, run(True))
    assert profile.counts.get('shard_opens', 0) == (0 if budget else len(rows))
    failing = rows[2]['id']
    load = vis.load_baseline_rows

    def loader(shard, *a, **kw):
        if shard['id'] == failing:
            raise OSError('fixture read failure')
        return load(shard, *a, **kw)
    monkeypatch.setattr(vis, 'load_baseline_rows', loader)
    monkeypatch.setattr(vis, 'ROW_CACHE', RowCache(budget))
    for parallel in (False, True):
        with pytest.raises(OSError, match='fixture read failure'):
            run(parallel)
    assert vis.ROW_CACHE.stats()['flights'] == vis.ROW_CACHE.stats()['reserved_bytes'] == 0
