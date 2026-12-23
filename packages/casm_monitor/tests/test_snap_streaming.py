"""Regression: advancing timestamps and nonzero repeated buffers are not live."""
import numpy as np
import pytest

pytest.importorskip("casm_io")

from casm_monitor.collectors.vis import DT_S
from casm_monitor.web.snap_streaming import RecentAutos, transmission
from tests.test_snap_spectra import fixture, IP, NOW, module


def seed_vis(fixture, monkeypatch, *, frozen=False, partial=False, invalid=False,
             gap=False, restart=False, age=300):
    _, _, shards, _ = fixture
    for i in range(3):
        ts = NOW-age-(2-i)*DT_S
        if gap and i == 0:
            ts -= DT_S
        a = np.full((1,3072), 10 if frozen else 10+i, dtype='complex64')
        if partial:
            a[:,512:1024] = 3
        if invalid:
            a[:,512:1024] = [np.nan, 0, 7][i]
        obs = 'new' if restart and i == 2 else 'obs'
        shards.write('vis_full', a, t0=ts, meta=dict(inputs=[6],obs=obs))
    vis = dict(ts=ts,inputs=[6],obs=obs,vis=a)
    monkeypatch.setattr(module, 'read_latest_vis', lambda _:vis)
    return vis


def test_frozen_nonzero_repeated_under_new_timestamps_is_not_streaming(fixture, monkeypatch):
    client, store, _, _ = fixture
    seed_vis(fixture,monkeypatch,frozen=True)
    d = client.get('/api/snap-workspace/health').json()
    assert d['streaming'] == dict(state='attention',ok=0,total=1)
    b = d['boards'][0]
    assert b['streaming']['reason'] == 'frozen'
    assert b['streaming']['label'] == 'No new data'
    assert b['production_evidence']['nonzero_inputs'] == 1
    assert len(b['production_evidence']['compared_times']) == 3
    assert not store.list_jobs()


def test_changing_all_subbands_is_healthy_even_if_control_read_failed(fixture,monkeypatch):
    client, _, _, _ = fixture
    seed_vis(fixture,monkeypatch)
    monkeypatch.setattr(module,'latest_reads',lambda _: {IP:dict(ts=NOW-1,errors={'connect':'unavailable'})})
    d = client.get('/api/snap-workspace/health').json()
    assert d['boards'][0]['control_status'] == 'unavailable'
    assert d['streaming']['ok'] == 1
    assert d['boards'][0]['production_evidence']['changing_subbands'] == 6


@pytest.mark.parametrize('kwargs,reason', [({'partial':True},'partial'),({'invalid':True},'partial'),
    ({'gap':True},'insufficient'),({'restart':True},'insufficient'),({'age':901},'stale'),({'age':-100},'stale')])
def test_partial_invalid_gapped_restarted_or_stale_data_cannot_go_green(fixture,monkeypatch,kwargs,reason):
    client, _, _, _ = fixture
    seed_vis(fixture,monkeypatch,**kwargs)
    d = client.get('/api/snap-workspace/health').json()
    assert d['streaming']['ok'] == 0
    assert d['boards'][0]['streaming']['reason'] == reason


def test_recent_autos_are_bounded_and_cached_per_integration(fixture,monkeypatch):
    from casm_monitor.web import snap_streaming
    _,store,_,settings = fixture
    vis = seed_vis(fixture,monkeypatch)
    recent = RecentAutos(settings,store)
    calls = []
    original, fast = recent.shards.load, snap_streaming.local_rows
    def load(key):
        calls.append(key)
        return original(key)
    def rows(shard, selected=None):
        calls.append((shard['id'], tuple(selected)))
        return fast(shard, selected)
    monkeypatch.setattr(recent.shards,'load',load)
    monkeypatch.setattr(snap_streaming,'local_rows',rows)
    assert recent.read(vis)['power'].shape == (3,1,3072)
    assert recent.read(vis)['power'].shape == (3,1,3072)
    assert len(calls) == 3
    # Only the auto rows are read, through the local reader.
    assert all(isinstance(c, tuple) and c[1] == (0,) for c in calls)


def test_recent_autos_fast_rows_equal_general_reader(fixture, monkeypatch):
    from casm_monitor.web import snap_streaming
    _,store,shards,settings = fixture
    rng = np.random.default_rng(3)
    n = 4
    for i in range(3):
        a = (rng.normal(size=(n*(n+1)//2,3072)) + 1j*rng.normal(size=(n*(n+1)//2,3072))).astype('complex64')
        shards.write('vis_full', a, t0=NOW-300-(2-i)*DT_S, meta=dict(inputs=[1,2,3,6],obs='obs'))
    vis = dict(ts=NOW-300, inputs=[1,2,3,6], obs='obs', vis=a)
    fast = RecentAutos(settings,store).read(vis)
    monkeypatch.setattr(snap_streaming,'local_rows',lambda *_: None)
    general = RecentAutos(settings,store).read(vis)
    assert fast['power'].dtype == general['power'].dtype
    assert np.array_equal(fast['power'], general['power'])


def test_recent_autos_read_seventy_two_input_shards(fixture):
    """72 inputs (2628 rows, 64.6 MB per shard) pass the size guard; only autos are read."""
    from casm_monitor.web.snap_streaming import MAX_SHARD_BYTES
    from casm_monitor.collectors.vis import auto_indices
    _,store,shards,settings = fixture
    inputs = list(range(60)) + list(range(72, 84))
    n = len(inputs)
    assert n*(n+1)//2*3072*8 > 32*1024**2 and 128*129//2*3072*8 <= MAX_SHARD_BYTES
    autos = auto_indices(n)
    for i in range(3):
        a = np.zeros((n*(n+1)//2,3072), 'complex64')
        a[autos] = 10 + i + np.arange(n, dtype='float32')[:, None]
        shards.write('vis_full', a, t0=NOW-300-(2-i)*DT_S, meta=dict(inputs=inputs,obs='obs'))
    vis = dict(ts=NOW-300, inputs=inputs, obs='obs', vis=a)
    got = RecentAutos(settings,store).read(vis)
    assert 'error' not in got and got['power'].shape == (3,n,3072)
    assert got['power'][2,71,0] == 12 + 71


def test_bad_shard_never_preserves_an_old_green(fixture,monkeypatch):
    client,store,_,_ = fixture
    seed_vis(fixture,monkeypatch)
    store.execute("UPDATE shards SET shape='[1000000,3072]' WHERE stream='vis_full'")
    d = client.get('/api/snap-workspace/health').json()
    assert d['streaming']['state'] == 'unknown'
    assert d['boards'][0]['streaming']['reason'] == 'insufficient'


@pytest.mark.parametrize('ctrl,delta,age,expected', [(0,0,1,'disabled'),(2,0,1,'stopped'),
    (2,12,1,'advancing'),(0,0,5401,'unavailable'),(0,0,-100,'unavailable')])
def test_tx_is_separate_and_expires(ctrl,delta,age,expected):
    out = transmission(dict(ethernet=dict(ctrl=ctrl,packet_delta=delta,elapsed_s=.25,ts=NOW-age)),NOW,3600)
    assert out['reason'] == expected


def test_outrigger_spectrum_does_not_mask_disabled_tx(fixture,monkeypatch):
    from tests.test_snap_outrigger import OR, outrigger_client, save
    _,store,shards,settings = fixture
    client = outrigger_client(store,settings)
    row = save(shards,ip=OR)
    monkeypatch.setattr(module,'latest_reads',lambda _: {OR:dict(ts=NOW-1,shard_id=row['id'],
        ethernet=dict(ts=NOW-1,ctrl=0,packet_delta=0,elapsed_s=.25))})
    b = client.get('/api/snap-workspace/health').json()['boards'][-1]
    assert b['acquisition_status']['state'] == 'ok'
    assert b['streaming']['state'] == 'attention'
    assert b['streaming']['label'] == 'Not streaming'
    assert b['transmit_status']['label'] == 'TX disabled'


def test_hourly_reader_carries_getter_only_tx_evidence():
    from tests.test_snap_read import make_npz
    from casm_monitor.jobs.snap_read import parse_npz
    parsed = parse_npz(make_npz())
    assert parsed['boards'][IP]['ethernet']['packet_delta'] == 100
    assert parsed['boards'][IP]['ethernet']['ctrl'] == 2


def test_tx_counter_wrap_and_changing_control_are_handled():
    from tests.test_snap_read import FakeSnap, make_npz
    from casm_monitor.jobs.snap_read import parse_npz
    board = FakeSnap()
    counts = iter([2**32-40,40])
    board.eth.get_status = lambda: ({'tx_ctr':next(counts)}, {})
    parsed = parse_npz(make_npz(connect=lambda _:board))
    assert parsed['boards'][IP]['ethernet']['packet_delta'] == 80
    board = FakeSnap()
    ctrl = iter([0,2])
    board.eth.read_uint = lambda _: next(ctrl)
    parsed = parse_npz(make_npz(connect=lambda _:board))
    assert parsed['boards'][IP]['ethernet'] is None
    assert 'TX control changed' in parsed['boards'][IP]['errors']['ethernet']
