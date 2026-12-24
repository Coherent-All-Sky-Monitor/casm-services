"""The one-off Visibilities re-backfill (scripts/rebackfill_vis.py).

A synthetic observation: one 128-input file of six integrations; in its first
32 channels the auto of file input k is k + 1000 n in integration n and every
cross carries its own baseline number. Integrations 0-3 are cached by the real
collector under the August layout (24 inputs, vis_avg8 grouped 0-1, 2, 3),
4-5 under a provisional one (58 inputs: the fixture map with board B up). The
script must make 0-3 equal to what the collector writes under the provisional
layout, keep the grouping, and leave 4-5, the watermark and the collector's
own files alone.
"""
import csv
import dataclasses
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("casm_io")

from casm_monitor.collectors import rowmap
from casm_monitor.collectors import vis as V
from casm_monitor.collectors.base import CollectorContext
from casm_monitor.config import load_settings
from casm_monitor.store import ShardReader, ShardWriter, Store, shards
from casm_monitor.web.local_array import local_rows
from casm_monitor.web.vis import VisStore
from casm_monitor.web.visibility_cache import RowCache
from casm_monitor.web.visibility_playback import row_axes

from tests.rebuild import maps

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'rebackfill_vis.py'
OBS = '2026-12-18-12:00:00'
T0 = V.obs_start_unix(OBS)
N_INT = 6
OLD_PASSES = [[0, 1], [2], [3]]  # collector passes under the August layout: vis_avg8 grouping
NEW_PASSES = [[4], [5]]
CHANNELS = 32
FULL = 58  # wired inputs of the provisional layout below


def load_script():
    spec = importlib.util.spec_from_file_location('rebackfill_vis', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


rb = load_script()


def write_raw(path, n_int=N_INT):
    """Sparse layout_64ant file: autos k + 1000 n, crosses baseline + 1 + 10000 n (imag -baseline)."""
    from casm_io.correlator.baselines import triu_flat_index

    nsig, nchan = 128, 3072
    nbl = nsig * (nsig + 1) // 2
    with open(path, 'wb') as fh:
        fh.truncate(n_int * nchan * nbl * 8)
    data = np.memmap(path, dtype=np.int32, mode='r+', shape=(n_int, nchan, nbl, 2))
    autos = [triu_flat_index(nsig, k, k) for k in range(nsig)]
    for n in range(n_int):
        view = data[n]
        view[:CHANNELS, :, 0] = (np.arange(nbl, dtype=np.int32) + 1 + 10000 * n)[None, :]
        view[:CHANNELS, :, 1] = -np.arange(nbl, dtype=np.int32)[None, :]
        view[:CHANNELS, autos, 0] = (np.arange(nsig, dtype=np.int32) + 1000 * n)[None, :]
        view[:CHANNELS, autos, 1] = 0
    data.flush()
    del data


def load(row):
    """A shard's array and meta: the web's own fast reader for vis_full, zarr otherwise."""
    array = local_rows(row) if len(row['shape']) == 2 else None
    if array is None:
        array, _ = ShardReader(None).load(row)
    return np.asarray(array), row['meta']


def publish(settings, passes):
    """The collector's pass: read each pass's integrations, then flush vis_avg8."""
    store = Store(settings.db_path, store_root=settings.store_root)
    try:
        ctx = CollectorContext(settings=settings, store=store, shards=ShardWriter(store, settings.shards_root))
        collector = V.VisCollector(settings)
        wired = V.input_sets(rowmap.array_layout(settings))['wired']
        for ks in passes:
            items = [V.PendingIntegration(0, k, V.integration_time(T0, 0, k), k == 0) for k in ks]
            for run in V.contiguous_runs(items, V.AVG_BUFFER):
                assert collector._process_run(ctx, OBS, run, wired) > 0
            collector._flush_buffer(ctx, force=True)
    finally:
        store.close()


def provisional_layout(directory):
    """The fixture's provisional map with board B (packet 12-23) up, so every
    August input is wired in it, as in the deployed map, and packets 96 and
    above on standby (fewer zarr chunks per shard; 66-71 still shift by two)."""
    rows = rowmap.read_layout(maps.old_inputs)
    for row in rows:
        if 12 <= int(row['packet_idx']) <= 23:
            row.update(state='up', functional='1', slot='B', plank='N32')
        if int(row['packet_idx']) >= 96:
            row.update(state='standby', functional='0')
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / maps.old_inputs.name
    with path.open('w', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return path


def worlds(root, layout=None):
    """(provisional settings, August settings) on a store and raw directory under ``root``."""
    vis_dir = root / 'vis'
    vis_dir.mkdir(parents=True)
    write_raw(vis_dir / f'{OBS}.dat.0')
    new = dataclasses.replace(load_settings(maps.config), store_root=root / 'store', vis_dir=vis_dir,
                              snap_layout_csv=maps.shared, snap_rewired_ts=T0,
                              snap_provisional_inputs_csv=layout or provisional_layout(root / 'layout'))
    return new, dataclasses.replace(new, snap_provisional_inputs_csv=None)


def stub_layout_and_fsync(monkeypatch):
    """August layout as the shared one; no fsync per zarr chunk (a full-input
    shard has thousands, and durability is not what these tests check)."""
    monkeypatch.setattr(rowmap, 'LAYOUT_CSV', maps.shared)
    monkeypatch.setattr(shards, '_fsync_tree', lambda root: None)
    monkeypatch.setattr(shards, '_fsync_dir', lambda path: None)


@pytest.fixture(autouse=True)
def august_layout(monkeypatch):
    stub_layout_and_fsync(monkeypatch)


@pytest.fixture
def quiet(monkeypatch, tmp_path):
    """No grace wait, no pause, no renice of the test process; scratch under tmp_path."""
    monkeypatch.setattr(rb, 'GRACE_S', 0.0)
    monkeypatch.setattr(rb, 'lower_priority', lambda nice: 'unchanged (test)')
    # tmp_path is under /tmp on many machines, which sink_parent refuses.
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    monkeypatch.setattr(rb, 'sink_parent', lambda: scratch)


def test_scratch_must_be_set_and_off_the_root_disk(monkeypatch):
    monkeypatch.delenv('TMPDIR', raising=False)
    with pytest.raises(rb.Refusal, match='Set TMPDIR'):
        rb.sink_parent()
    monkeypatch.setenv('TMPDIR', '/tmp/rebackfill-scratch')
    with pytest.raises(rb.Refusal, match='root disk'):
        rb.sink_parent()


@pytest.fixture
def world(tmp_path, quiet):
    new, old = worlds(tmp_path)
    publish(old, OLD_PASSES)
    publish(new, NEW_PASSES)
    return new, old


@pytest.fixture(scope='module')
def reference(tmp_path_factory):
    """What the collector writes for 0-3 under the provisional layout, same grouping."""
    with pytest.MonkeyPatch.context() as patch:
        stub_layout_and_fsync(patch)
        new, _ = worlds(tmp_path_factory.mktemp('reference'))
        publish(new, OLD_PASSES)
        store = Store(new.db_path, read_only=True, store_root=new.store_root)
        try:
            out = {}
            for stream in (V.STREAM_FULL, V.STREAM_AVG8):
                for row in store.list_shards(stream):
                    array, meta = load(row)
                    out[(stream, row['t0'])] = (array, meta, row)
            return out
        finally:
            store.close()


def cli(settings, *extra):
    return rb.main(['--config', str(maps.config), '--obs', OBS, '--since', '2026-12-18T12:00:00Z', *extra])


@pytest.fixture
def run(monkeypatch):
    """main() against a test settings object (the CLI loads ``--config`` otherwise)."""
    def call(settings, *extra):
        monkeypatch.setattr(rb, 'load_settings', lambda path: settings)
        return cli(settings, *extra)
    return call


def manifest(settings):
    store = Store(settings.db_path, read_only=True, store_root=settings.store_root)
    try:
        rows = {s: store.list_shards(s) for s in (V.STREAM_FULL, V.STREAM_AVG8)}
        marks = {r['stream']: json.loads(r['value']) for r in store.query('SELECT stream, value FROM watermarks')}
        return rows, marks
    finally:
        store.close()


def series(settings, stream, pairs):
    store = Store(settings.db_path, read_only=True, store_root=settings.store_root)
    try:
        return VisStore(settings, store).series(stream, T0 - 1, T0 + N_INT * V.DT_S, pairs,
                                                allow_full_fallback=False, row_cache=RowCache(0))
    finally:
        store.close()


def shard_dirs(settings, stream):
    return sorted(p.name for p in (Path(settings.store_root) / 'shards' / stream).iterdir()
                  if not p.name.startswith('.tmp-'))


def tree(root, *, database=True):
    """Every file under ``root`` with its content hash; the sqlite files only
    with ``database`` (an --execute run opens the store read-write)."""
    out = {}
    for path in sorted(Path(root).rglob('*')):
        if path.is_file() and not path.name.endswith('-shm') and (database or '.sqlite' not in path.name):
            out[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def assert_rebuilt(settings, reference, old_rows):
    """0-3 equal the reference collector output; 4-5 exactly as before; nothing left over."""
    rows, marks = manifest(settings)
    store = Store(settings.db_path, read_only=True, store_root=settings.store_root)
    wired = V.input_sets(rowmap.array_layout(settings))['wired']
    try:
        for stream in (V.STREAM_FULL, V.STREAM_AVG8):
            got = {r['t0']: r for r in rows[stream]}
            before = {r['t0']: r for r in old_rows[stream]}
            for (s, t0), (array, meta, _ref_row) in reference.items():
                if s != stream:
                    continue
                row = got[t0]
                new_array, new_meta = load(row)
                assert new_meta == meta and row['meta'] == meta
                np.testing.assert_array_equal(new_array, array)
                assert row['id'] != before[t0]['id'] and row['path'] != before[t0]['path']
            for t0, row in got.items():
                if t0 >= V.integration_time(T0, 0, 4):
                    assert row == before[t0]  # the join and after: same id, path, meta, committed_ts
            assert sorted(got) == sorted(before)
        # vis_avg8 keeps its grouping.
        assert [r['meta']['int_idx'] for r in rows[V.STREAM_AVG8]] == [[0, 1], [2], [3], [4], [5]]
        # Each input from its own file index: auto = corr_input + 1000 n.
        for row in rows[V.STREAM_FULL]:
            array, meta = load(row)
            autos = array[V.auto_indices(len(wired))][:, 0].real
            n = meta['int_idx']
            np.testing.assert_array_equal(autos, [rowmap.corr_input(p) + 1000 * n for p in wired])
            assert meta['inputs'] == wired and len(wired) == FULL
    finally:
        store.close()
    assert marks == {'vis': [0, 5], 'vis_avg8': [0, 5]}
    for stream in (V.STREAM_FULL, V.STREAM_AVG8):
        assert len(shard_dirs(settings, stream)) == len(rows[stream])  # replaced directories are gone
    assert not rb.journal_path(settings, OBS).exists() and not rb.lock_path(settings).exists()


def test_smaller_shards_become_full_input_shards(world, reference, run, capsys):
    new, old = world
    before_rows, before_marks = manifest(new)
    assert [len(r['meta']['inputs']) for r in before_rows[V.STREAM_FULL]] == [24] * 4 + [FULL] * 2
    old_inputs = before_rows[V.STREAM_FULL][0]['meta']['inputs']
    added = [p for p in V.input_sets(rowmap.array_layout(new))['wired'] if p not in old_inputs]
    pairs = [(p, p) for p in old_inputs] + [(old_inputs[0], p) for p in old_inputs[1:]]
    z_full, t_full, _, _ = series(new, V.STREAM_FULL, pairs)
    z_avg8, t_avg8, _, _ = series(new, V.STREAM_AVG8, pairs)
    blank, _, _, _ = series(new, V.STREAM_FULL, [(p, p) for p in added])
    assert np.isnan(blank[:4]).all() and np.isfinite(blank[4:]).all()

    assert run(new, '--execute') == 0
    text = capsys.readouterr().out
    assert 'vis_full: 4 shards to replace, 0 missing integrations to fill.' in text
    assert 'vis_avg8: 3 shards (4 integrations) to replace with the same grouping, 0 new.' in text
    assert_rebuilt(new, reference, before_rows)

    # The 24 inputs cached before are numerically the same after; the 34 added now have data.
    z2, t2, _, _ = series(new, V.STREAM_FULL, pairs)
    a2, ta2, _, _ = series(new, V.STREAM_AVG8, pairs)
    np.testing.assert_array_equal(z2, z_full)
    np.testing.assert_array_equal(a2, z_avg8)
    assert np.array_equal(t2, t_full) and np.array_equal(ta2, t_avg8)
    filled, _, _, _ = series(new, V.STREAM_FULL, [(p, p) for p in added])
    assert np.isfinite(filled).all() and (np.abs(filled[:, :, :CHANNELS]) > 0).all()
    # The web's own axis checks accept the joined sequence.
    store = Store(new.db_path, read_only=True, store_root=new.store_root)
    try:
        for stream, resolution in ((V.STREAM_FULL, 'full'), (V.STREAM_AVG8, 'avg8')):
            assert len(row_axes(store.list_shards(stream), resolution, new.store_root, T0 - 1, T0 + 7 * V.DT_S)[3]) == N_INT
    finally:
        store.close()


def test_rerun_is_a_no_op(world, reference, run, capsys):
    new, _ = world
    assert run(new, '--execute') == 0
    after = manifest(new)
    files = tree(new.store_root, database=False)
    assert run(new, '--execute') == 0
    assert 'Nothing to do.' in capsys.readouterr().out
    assert manifest(new) == after
    assert tree(new.store_root, database=False) == files


def test_dry_run_changes_nothing(world, run, capsys):
    new, _ = world
    rows, marks = manifest(new)
    files = tree(new.store_root)
    assert run(new) == 0
    text = capsys.readouterr().out
    assert 'This run reads 4 integrations from 1 raw file(s)' in text
    assert f'{OBS}.dat.0  integrations 0-3 (4)' in text
    assert 'Dry run: nothing was changed.' in text
    assert manifest(new) == (rows, marks)
    assert tree(new.store_root) == files


def test_limit_stops_and_a_rerun_continues(world, reference, run, capsys):
    new, _ = world
    before, _ = manifest(new)
    assert run(new, '--execute', '--limit', '2') == 0
    assert 'rerun the same command to continue' in capsys.readouterr().out
    rows, _ = manifest(new)
    assert [len(r['meta']['inputs']) for r in rows[V.STREAM_FULL]] == [FULL, FULL, 24, 24, FULL, FULL]
    # The first full-input integration of the live collector is kept in the journal.
    assert json.loads(rb.journal_path(new, OBS).read_text())['join'] == [0, 4]
    assert run(new, '--execute') == 0
    assert_rebuilt(new, reference, before)


def test_crash_after_swap_before_old_deleted_recovers(world, reference, run, monkeypatch):
    new, _ = world
    before, _ = manifest(new)
    real = rb.clean_entries

    def crash(*args, **kwargs):
        raise RuntimeError('simulated crash')

    monkeypatch.setattr(rb, 'clean_entries', crash)
    with pytest.raises(RuntimeError, match='simulated crash'):
        run(new, '--execute')
    rows, _ = manifest(new)
    # The first group is swapped: readers see new shards; the old directories are still on disk.
    assert [len(r['meta']['inputs']) for r in rows[V.STREAM_FULL]] == [FULL, FULL, 24, 24, FULL, FULL]
    assert len(shard_dirs(new, V.STREAM_FULL)) == len(rows[V.STREAM_FULL]) + 2
    assert len(shard_dirs(new, V.STREAM_AVG8)) == len(rows[V.STREAM_AVG8]) + 1
    journal = json.loads(rb.journal_path(new, OBS).read_text())
    assert len(journal['entries']) == 1 and journal['entries'][0]['swapped_at']
    z, t, _, _ = series(new, V.STREAM_FULL, [(0, 0), (60, 60)])
    assert len(t) == N_INT and np.isfinite(z[:2]).all()
    monkeypatch.setattr(rb, 'clean_entries', real)
    assert run(new, '--execute') == 0
    assert_rebuilt(new, reference, before)


def test_crash_after_new_written_before_swap_recovers(world, reference, run, monkeypatch):
    new, _ = world
    before, _ = manifest(new)
    real = rb.swap

    def crash(*args, **kwargs):
        raise RuntimeError('simulated crash')

    monkeypatch.setattr(rb, 'swap', crash)
    with pytest.raises(RuntimeError, match='simulated crash'):
        run(new, '--execute')
    rows, _ = manifest(new)
    # Nothing published: the manifest is as before, the new directories are unreferenced.
    assert rows == before
    assert len(shard_dirs(new, V.STREAM_FULL)) == len(rows[V.STREAM_FULL]) + 2
    monkeypatch.setattr(rb, 'swap', real)
    assert run(new, '--execute') == 0
    assert_rebuilt(new, reference, before)


def test_short_raw_file_is_skipped_without_partial_writes(world, run, capsys):
    new, _ = world
    before, _ = manifest(new)
    raw = Path(new.vis_dir) / f'{OBS}.dat.0'
    with open(raw, 'r+b') as fh:
        fh.truncate(3 * V.INTEGRATION_BYTES)  # a growing file of 3 offers 2 behind the guard
    assert run(new, '--execute') == 0
    text = capsys.readouterr().out
    assert 'holds 2 complete integrations; integration 2 is not one of them' in text
    rows, _ = manifest(new)
    assert [len(r['meta']['inputs']) for r in rows[V.STREAM_FULL]] == [FULL, FULL, 24, 24, FULL, FULL]
    assert rows[V.STREAM_FULL][2:] == before[V.STREAM_FULL][2:]
    assert rows[V.STREAM_AVG8][1:] == before[V.STREAM_AVG8][1:]
    assert len(shard_dirs(new, V.STREAM_FULL)) == len(rows[V.STREAM_FULL])


def test_refuses_a_layout_with_fewer_inputs_than_the_newest_shard(world, run, capsys):
    new, old = world
    rows = manifest(new)
    assert run(old, '--execute') == 2
    assert f'gives 24 inputs, fewer than the {FULL} of the newest shard' in capsys.readouterr().out
    assert manifest(new) == rows


def test_refuses_without_three_times_the_bytes_free(world, run, monkeypatch, capsys):
    new, _ = world
    rows = manifest(new)
    files = tree(new.store_root, database=False)
    usage = rb.shutil.disk_usage(new.store_root)
    monkeypatch.setattr(rb.shutil, 'disk_usage', lambda path: usage._replace(free=1000))
    assert run(new, '--execute') == 2
    assert 'under 3 x the' in capsys.readouterr().out
    assert manifest(new) == rows
    assert tree(new.store_root, database=False) == files


def test_never_drops_an_input_the_old_shard_holds(tmp_path, quiet, run, capsys):
    """Under the fixture map board B is on standby: the August inputs 13-23 are
    not cached there, so replacing would lose them. Every group is left alone."""
    new, old = worlds(tmp_path, layout=maps.old_inputs)
    publish(old, OLD_PASSES)
    publish(new, NEW_PASSES)
    rows = manifest(new)
    assert run(new, '--execute') == 0
    text = capsys.readouterr().out
    assert 'Skipped, left as they are (3 group(s)):' in text
    assert text.count('holds inputs the layout in force does not cache') == 7  # one per old shard
    assert 'Nothing to do.' in text
    assert manifest(new) == rows
