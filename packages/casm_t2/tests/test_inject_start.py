"""t2-inject starts only with injection.enabled true. In shadow it requests no
dump and posts nothing to Slack; with dumps off it requests no dump but posts."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from casm_t2.apps import inject_daemon as d

OBS = '2026-07-31-00:00:00'


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Run inject_daemon.main on a YAML holding `cfg`; returns the configs run() got."""
    ran = []

    async def fake_run(cfg, once, force):
        ran.append(cfg)

    monkeypatch.setattr(d, "run", fake_run)
    monkeypatch.setattr(d.logsetup, "setup", lambda log_file: None)

    def go(cfg, *args):
        path = tmp_path / "t2d.yaml"
        path.write_text(yaml.safe_dump(cfg))
        d.main([str(path), "--log-file", str(tmp_path / "inject.log"), *args])
        return ran
    return go


@pytest.mark.parametrize("injection", [{}, {"enabled": False}, {"enabled": "true"}, {"enabled": 1}])
@pytest.mark.parametrize("once", [[], ["--once"]])
def test_injection_not_enabled_stops_the_daemon(start, injection, once):
    with pytest.raises(SystemExit, match="injection.enabled is not true in t2d.yaml"):
        start({"shadow": False, "dumps_enabled": True, "injection": injection}, *once)


def test_no_injection_block_stops_the_daemon(start):
    with pytest.raises(SystemExit, match="injection.enabled is not true in t2d.yaml"):
        start({"shadow": False, "dumps_enabled": True})


@pytest.mark.parametrize("key", ["shadow", "dumps_enabled"])
def test_a_non_boolean_run_mode_stops_the_daemon(start, key):
    cfg = {"shadow": False, "dumps_enabled": True, "injection": {"enabled": True}}
    cfg[key] = "false"
    with pytest.raises(SystemExit, match=f"{key} in t2d.yaml must be true or false"):
        start(cfg)


def test_enabled_injection_starts_and_logs_omitted_keys(start, caplog):
    ran = start({"injection": {"enabled": True}}, "--once")
    assert len(ran) == 1
    assert "shadow is not set in t2d.yaml: assuming shadow: true" in caplog.text


def add_match(conn, cluster_row):
    """A cluster at the forced shot's beam, DM and width."""
    from casm_t2 import db
    db.insert_clusters(conn, [cluster_row(None, beam=200)])
    conn.execute('UPDATE clusters SET dm=500, width=4 WHERE id=(SELECT max(id) FROM clusters)')
    conn.commit()


def one_shot(conn, tmp_path, cluster_row, monkeypatch, **run_mode):
    """Drive one mocked shot that is recovered; returns the dump requests,
    what the replay step saw (poster enabled, dump directory) and the Slack
    dry-run files."""
    add_match(conn, cluster_row)
    raw = d.cands_path(OBS, 3, tmp_path)
    raw.write_text('')
    (tmp_path / 'hella.log').write_text('')
    monkeypatch.setattr(d.db, 'connect', lambda _: conn)
    monkeypatch.setattr(d, 'make_injection_files', lambda *args: (tmp_path / 'x.dada', 20))
    monkeypatch.setattr(d, 'current_sub_incoh', lambda: 1)
    monkeypatch.setattr(d.inject_plot, 'render', lambda *args: None)
    monkeypatch.setattr(d.beams, 'stream_location', lambda stream: SimpleNamespace(
        host='node-a', control_port=1, dump_dir=str(tmp_path / 'dumps')))
    dumps, replays = [], []
    monkeypatch.setattr(d.dump_client, 'request_dump', lambda *args: dumps.append(args))
    monkeypatch.setattr(d, 'do_replay', lambda conn, cfg, poster, inj_id, dump_dir:
                        replays.append((poster.enabled, dump_dir)))

    async def fake_thread(fn, *args):
        if isinstance(getattr(fn, '__self__', None), Path) and 'fifo' in fn.__self__.name:
            raw.write_text('20 999999 0 4 10 500 200\n')
            add_match(conn, cluster_row)
            return len(args[0])
        return fn(*args)
    monkeypatch.setattr(d.asyncio, 'to_thread', fake_thread)
    (tmp_path / 'x.dada').write_bytes(b'test')
    cfg = dict(db='unused', **run_mode, injection=dict(
        scratch_dir=str(tmp_path), plot_dir=str(tmp_path / 'plots'),
        hella_cands_dir=str(tmp_path), hella_log=str(tmp_path / 'hella.log'), amp_range=[5, 5], reconcile_wait_s=10,
        slack=dict(enabled=True, dry_run_dir=str(tmp_path / 'slack')), replay=dict(post='always')))
    asyncio.run(d.run(cfg, once=True, force=dict(beam=200, dm=500, fwhm_ms=11.775)))
    return dumps, replays, sorted(p.name for p in (tmp_path / 'slack').glob('*'))


@pytest.mark.parametrize("run_mode", [{}, {"shadow": True, "dumps_enabled": True}])
def test_shadow_requests_no_dump_and_posts_nothing(conn, tmp_path, cluster_row, monkeypatch, run_mode):
    dumps, replays, posts = one_shot(conn, tmp_path, cluster_row, monkeypatch, **run_mode)
    assert dumps == [] and replays == [(False, None)] and posts == []


def test_dumps_off_requests_no_dump_but_posts(conn, tmp_path, cluster_row, monkeypatch):
    dumps, replays, posts = one_shot(conn, tmp_path, cluster_row, monkeypatch,
                                     shadow=False, dumps_enabled=False)
    assert dumps == [] and replays == [(True, None)] and posts


def test_live_mode_requests_the_replay_dump(conn, tmp_path, cluster_row, monkeypatch):
    dumps, replays, posts = one_shot(conn, tmp_path, cluster_row, monkeypatch,
                                     shadow=False, dumps_enabled=True)
    assert len(dumps) == 1 and replays == [(True, str(tmp_path / 'dumps'))] and posts
