"""Synthetic sparse fixtures: convert, certify, janitor release, transfer and local cleanup."""
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("casm_io")

from casm_io.filterbank.header import read_sigproc_header
from casm_t3 import solar_janitor as sj
from casm_t3 import solar_worker as sw

TAG = '2026-10-27-19:00:00'
BASE = sj.utc(TAG)
PS = sj.PART_SECONDS
NPS = sj.NSAMP * sj.NDUMP


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace('+00:00', 'Z')


@pytest.fixture(autouse=True)
def no_slack(monkeypatch):
    from casm_t3 import alerts
    def forbidden(*a, **k): raise AssertionError('solar janitor must not post to Slack')
    monkeypatch.setattr(alerts, 'post_text', forbidden)


@pytest.fixture
def env(monkeypatch, tmp_path):
    root = tmp_path
    # Use a relative path in the SIGPROC header to stay within filtool's 78-byte limit.
    monkeypatch.chdir(root)
    convert = sw.convert_beam_dump

    def convert_local(parts, day, **kwargs):
        outputs = convert(parts, str(Path(day).relative_to(root)), **kwargs)
        return [str(root / name) for name in outputs]

    monkeypatch.setattr(sw, 'convert_beam_dump', convert_local)
    roots = {'CB': root / 'cb', 'IB': root / 'ib'}
    for p in roots.values():
        p.mkdir()
    fb = root / 'fb'; fb.mkdir()
    monkeypatch.setenv('CASM_BEAM_DIR', str(roots['CB']))
    monkeypatch.setenv('CASM_INCOH_BEAM_DIR', str(roots['IB']))
    monkeypatch.setenv('CASM_SOLAR_FILTERBANKS', str(fb))
    state = root / 'state'; state.mkdir(mode=0o700); (state / 'receipts').mkdir(mode=0o700)
    # Beam 69 window crosses the part 0/1 boundary; the IB envelope contains it.
    p = {'schema': 1, 'kind': 'solar_raw_janitor', 'dump_beams': [69, 79], 'weights_product': 'test-product',
         'valid_from_utc': '2026-10-27T07:00:00Z', 'valid_until_utc': '2026-10-28T07:00:00Z',
         'bind_utc_start_range': ['2026-10-27T18:00:00Z', '2026-10-28T00:00:00Z'], 'filterbank_root': str(fb),
         'jobs': [{'id': 'd_IB', 'beam': 'IB', 'local_date': '2026-10-27',
                   'keep_start_utc': iso(BASE + PS - 2), 'keep_end_utc': iso(BASE + PS + 2)},
                  {'id': 'd_CB_0069', 'beam': 69, 'local_date': '2026-10-27',
                   'keep_start_utc': iso(BASE + PS - 1), 'keep_end_utc': iso(BASE + PS + 1)}]}
    (root / 'plan.json').write_text(json.dumps(p))
    plan = sj.load_plan(root / 'plan.json')
    binding = {'schema': 1, 'plan_sha256': plan['_sha256'], 'utc_start': TAG, 'weights_product': 'test-product',
               'writers': {f: {'pid': 123, 'start_ticks': '1', 'argv': []} for f in sj.families(plan)},
               'origins': {f: BASE for f in sj.families(plan)},
               'source_directories': {k: {'dev': r.stat().st_dev, 'ino': r.stat().st_ino} for k, r in roots.items()}}
    sj.atomic_json(state / 'binding.json', binding)
    for family in sj.families(plan):
        for n in range(6):
            part(plan, roots, family, n)
    return {'root': root, 'roots': roots, 'plan': plan, 'binding': binding, 'state': state, 'fb': fb}


def part(plan, roots, family, number):
    """Sparse complete part; part 1 of the CB block carries a 7.0 marker at its first sample of beam 69."""
    ib = family == 'beam_Incoherent'
    prefix = 'INCOH_BEAM_DUMP' if ib else 'BEAM_DUMP'
    first, last = (512, 512) if ib else (64, 127)
    t = BASE + number * PS; sec = int(t)
    h = {prefix + '_DOWNSAMP': 1, prefix + '_SAMPS_PER_DUMP': 512, prefix + '_DUMPS_PER_FILE': 512,
         'BEAM_DUMP_LIST': ','.join(map(str, plan['dump_beams'])), 'FIRST_BEAM': first, 'LAST_BEAM': last,
         'NCHAN': 3072, 'HDR_SIZE': 4096, 'TSAMP': 1048.576, 'FREQ_START': 484.375, 'CHANBW': -.030517578125,
         'NBIT': 16, 'NDIM': 1, 'UTC_START': datetime.fromtimestamp(sec, timezone.utc).strftime('%Y-%m-%d-%H:%M:%S'),
         'PICOSECONDS': round((t - sec) * 1e12)}
    raw = ('\n'.join(f'{k} {v}' for k, v in h.items()) + '\n').encode().ljust(4096, b'\0')
    nbeam = len(sj.families(plan)[family])
    path = roots['IB' if ib else 'CB'] / f'{family}_{TAG}.dat.{number}'
    with path.open('wb') as f:
        f.write(raw)
        if not ib and number == 1:
            f.write(np.float32(7.0).tobytes())          # dump 0, beam row 0 (69), chan 0, sample 0
        f.truncate(4096 + NPS * 3072 * nbeam * 4)
    import os
    os.utime(path, (BASE - 100, BASE - 100))
    return path


def worker(env):
    return sw.Worker(env['plan'], env['binding'], env['state'], roots=env['roots'], out_root=env['fb'],
                     host=None, remote_root=str(env['root'] / 'remote'))


def sweep(env, now):
    j = sj.Janitor(env['plan'], env['binding'], env['state'], roots=env['roots'])
    j.sweep(now=now, check_processes=False)
    return j.sweep(now=now + 61, check_processes=False, apply=True, allow_converted=True)


DONE = BASE + 6 * PS + 600


def test_full_cycle_convert_release_transfer_clean(env):
    w = worker(env)
    assert w.step(BASE + PS + 30) == {'waiting_window': 2}
    assert w.step(DONE) == {'converted': 2}
    receipt = json.loads((env['state'] / 'receipts' / 'd_CB_0069.json').read_text())
    out = Path(receipt['output']['path'])
    hdr, hsize = read_sigproc_header(str(out))
    data = np.fromfile(out, np.float32, offset=hsize).reshape(-1, 3072)
    first, stop = sw.sample_window(env['plan']['jobs'][1], BASE)
    assert hdr['ibeam'] == 69 and hdr['nbeams'] == 1 and data.shape == (stop - first, 3072)
    assert data[NPS - first, 0] == 7.0 and np.count_nonzero(data) == 1
    assert [s['name'][-1] for s in receipt['sources']] == ['0', '1']
    assert w.step(DONE) == {'transferred': 2}
    remote = env['root'] / 'remote' / '2026-10-27' / 'CB' / 'beam_0069' / out.name
    assert remote.exists() and sw.sha256_file(remote) == receipt['output']['sha256']
    assert (env['root'] / 'remote' / '2026-10-27' / 'manifests' / 'd_CB_0069.json').exists()
    assert w.step(DONE) == {'waiting_raw_release': 2} and out.exists()
    report = sweep(env, DONE)
    assert report['counts'].get('validated_conversion') == 4           # parts 0 and 1 of both families
    assert not (env['roots']['CB'] / f'beam_64-127_{TAG}.dat.1').exists()
    assert (env['roots']['CB'] / f'beam_64-127_{TAG}.dat.5').exists()  # newest parts stay
    assert w.step(DONE) == {'cleaned': 2} and not out.exists() and remote.exists()
    assert w.step(DONE) == {'done': 2}


def test_missing_part_waits(env):
    (env['roots']['CB'] / f'beam_64-127_{TAG}.dat.1').unlink()
    assert worker(env).step(DONE) == {'converted': 1, 'waiting_parts': 1}


def test_checksum_mismatch_never_records_a_transfer(env, monkeypatch):
    w = worker(env); w.step(DONE)
    monkeypatch.setattr(sw, 'run', lambda cmd, host: '0' * 64 + '  x\n')
    assert w.step(DONE) == {'transfer_retry': 2}
    assert not list((env['state'] / 'transfers').glob('*.json'))


def test_local_output_stays_while_raw_remains(env):
    w = worker(env)
    for _ in range(3):
        w.step(DONE)
    assert w.step(DONE) == {'waiting_raw_release': 2}
    assert all(Path(json.loads(p.read_text())['output']['path']).exists()
               for p in (env['state'] / 'receipts').glob('*.json'))


def test_stop_refuses_while_writers_run_and_start_needs_converted_arming(env, monkeypatch, capsys):
    from casm_t3.apps import solar_janitor as cli
    plan_path, state = env['plan']['_path'], str(env['state'])
    monkeypatch.setattr(cli, 'dump_writers', lambda: {4242: TAG})
    monkeypatch.setattr(cli, 'solar_units', lambda: ['casm-solar-janitor-20261027T190000'])
    calls = []
    monkeypatch.setattr(cli.subprocess, 'run', lambda cmd, **k: calls.append(cmd) or type('R', (), {'returncode': 3})())
    assert cli.main(['--plan', plan_path, '--state', state, 'stop']) == 2
    assert 'Stop the dumps first' in capsys.readouterr().err and not calls
    assert cli.main(['--plan', plan_path, '--state', state, 'stop', '--force']) == 0
    assert any(c[:3] == ['systemctl', '--user', 'stop'] for c in calls)
    monkeypatch.setattr(sj, 'validate_binding', lambda *a, **k: None)
    sj.atomic_json(env['state'] / 'armed.json', {'schema': 1, 'plan_sha256': env['plan']['_sha256'],
                                                 'utc_start': TAG, 'outside_windows': True, 'allow_converted': False})
    assert cli.main(['--plan', plan_path, '--state', state, 'start']) == 2
    assert '--allow-converted' in capsys.readouterr().err
    assert not any(c[0] == 'systemd-run' for c in calls)


def test_unit_names_carry_the_observation():
    from casm_t3.apps import solar_janitor as cli
    assert list(cli.units('2026-10-28-14:05:33')) == ['casm-solar-janitor-20261028T140533',
                                                      'casm-solar-worker-20261028T140533']


def test_status_flags_a_restarted_observation(env, monkeypatch, capsys):
    from casm_t3.apps import solar_janitor as cli
    monkeypatch.setattr(cli, 'dump_writers', lambda: {4242: '2026-10-27-21:00:00'})
    monkeypatch.setattr(cli, 'solar_units', lambda: [])
    assert cli.main(['--plan', env['plan']['_path'], '--state', str(env['state']), 'status']) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['bound_observation'] == TAG and 'Medusa restarted' in out['WARNING']

