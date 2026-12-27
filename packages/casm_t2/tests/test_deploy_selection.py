"""Real payload writer, synthetic HDF5, all remote/default/registry writes mocked."""
import h5py
import numpy as np
import pytest
from casm_io.site import SiteValueMissing
from bf_weights_generator import weights_dada
from casm_t2 import weights_deploy as deploy
from casm_t2 import weights_registry as wr

pytestmark = pytest.mark.usefixtures("deploy_site")


@pytest.fixture
def files(tmp_path):
    cb, ib = tmp_path/'cb.h5', tmp_path/'ib.h5'
    with h5py.File(cb, 'w') as f:
        f.attrs['format_type'] = weights_dada.FORMAT_CB
        f['weights_int8'] = np.ones((2,3072,2,1,64), dtype='i1')
        f['pointings/alt_deg'] = [60.]
        f['pointings/az_deg'] = [180.]
    with h5py.File(ib, 'w') as f:
        f.attrs['format_type'] = weights_dada.FORMAT_IB
        f['weights_int8'] = np.ones((3072,132), dtype='u1')
    return cb, ib


@pytest.mark.parametrize('kind', ['cb','ib','both'])
@pytest.mark.parametrize('defaults', [False,True])
def test_only_selected_payloads_transfer_and_save(files, tmp_path, monkeypatch, kind, defaults):
    cb, ib = files
    calls, saved, registry = [], [], []
    monkeypatch.setattr(deploy, 'write_to_pipe', lambda host,s,*a,**k: calls.append(('cb',s)))
    monkeypatch.setattr(deploy, 'write_to_pipe_path', lambda host,path,*a,**k: calls.append(('ib',int(path.rsplit('.',1)[1]))))
    monkeypatch.setattr(deploy, 'save_defaults', lambda kind,streams,*a,**k: saved.append((kind,streams)))
    monkeypatch.setattr(deploy, '_record_registry', lambda *a,**k: registry.append(a))
    monkeypatch.setattr(deploy, '_record_uploaded_stream', lambda *a,**k: None)
    monkeypatch.setattr(deploy.subprocess, 'run', lambda *a,**k: pytest.fail('No real remote commands in tests'))
    output = tmp_path/'payloads'
    argv = [str(cb),'--ib-weights',str(ib),'--kind',kind,'--streams','1,4',
            '--scale','4096','--ib-scale','16','-o',str(output),'--upload']
    if defaults: argv.append('--save-defaults')
    deploy.main(argv)
    kinds = ['cb','ib'] if kind=='both' else [kind]
    assert calls == [(k,s) for k in kinds for s in (1,4)]
    assert saved == [(k,[1,4]) for k in kinds] if defaults else saved == []
    assert len(registry) == (0 if kind=='ib' else 1)
    expected = {weights_dada.local_staged_name(k, s) for k in kinds for s in (1,4)}
    assert {p.name for p in output.iterdir()} == expected
    for path in output.iterdir():
        with path.open('rb') as stream: header=stream.read(4096).decode('ascii')
        assert ('SCALE 16\n' if path.name.startswith('direct_ib') else 'SCALE 4096\n') in header


@pytest.mark.parametrize('args', [['--kind','ib'],['--streams','6'],['--streams','0,0'],['--scale','0']])
def test_invalid_selection_refused_before_read(args):
    with pytest.raises(SystemExit): deploy.main(['/does/not/exist',*args])


def test_default_scales_are_the_live_pairing(files, tmp_path):
    cb, ib = files
    output = tmp_path / 'stage'
    deploy.main([str(cb), '--ib-weights', str(ib), '--no-registry', '-o', str(output)])
    for path in output.iterdir():
        header = path.read_bytes()[:4096].decode('ascii')
        assert ('SCALE 32\n' if path.name.startswith('direct_ib') else 'SCALE 8064\n') in header


def test_ib_only_needs_no_cb_scale(files, tmp_path):
    cb, ib = files
    output = tmp_path / 'stage'
    deploy.main([str(cb), '--ib-weights', str(ib), '--kind', 'ib', '--ib-scale', '32',
                 '--no-registry', '-o', str(output)])
    assert sorted(p.name for p in output.iterdir())[0].startswith('direct_ib')


def test_print_only_never_records_live_registry(files, tmp_path, monkeypatch):
    cb, ib = files
    monkeypatch.setattr(deploy, '_record_registry', lambda *a,**k: pytest.fail('dry run registered a deployment'))
    deploy.main([str(cb),'--ib-weights',str(ib),'--scale','8064','--ib-scale','32','--dry-run','-o',str(tmp_path/'print')])
    assert list((tmp_path/'print').iterdir()) == []


def test_stage_without_registry_needs_no_hosts(files, tmp_path, monkeypatch):
    monkeypatch.delenv("CASM_PRIMARY_HOST")
    monkeypatch.delenv("CASM_SECONDARY_HOST")
    monkeypatch.setattr(wr, "default_registry", lambda: pytest.fail("registry access"))
    monkeypatch.setattr(deploy.subprocess, "run", lambda *a, **kw: pytest.fail("remote write"))
    output = tmp_path / "stage"
    deploy.main([str(files[0]), "--scale", "8064", "--streams", "1,4", "-o", str(output), "--no-registry"])
    assert sorted(p.name for p in output.iterdir()) == ["direct.dada.1", "direct.dada.4"]


@pytest.mark.parametrize('fail_stream', [None, 3])
def test_product_precedes_fifo_and_events_follow_each_success(files, tmp_path, monkeypatch, fail_stream):
    monkeypatch.setattr(wr, 'NBEAM', 1)  # compact, internally consistent synthetic weights
    cb, _ = files
    reg = wr.Registry(tmp_path/'registry')
    monkeypatch.setattr(wr, 'default_registry', lambda: reg)
    monkeypatch.setattr(deploy.subprocess, 'run', lambda *a,**k: pytest.fail('Remote operation'))
    def push(host, stream, header, payload, **kwargs):
        assert reg.lookup_payload(wr.payload_md5_of_bytes(payload)) is not None
        assert [ev['stream'] for ev in reg.events()] == list(range(stream))
        if stream == fail_stream:
            raise RuntimeError('synthetic FIFO failure')
    monkeypatch.setattr(deploy, 'write_to_pipe', push)
    argv = [str(cb), '--scale', '8064', '--upload', '-o', str(tmp_path/'payloads')]
    if fail_stream is not None:
        with pytest.raises(deploy.PartialUpload, match='synthetic FIFO failure'):
            deploy.main(argv)
    else:
        deploy.main(argv)
    assert [ev['stream'] for ev in reg.events()] == list(range(fail_stream or 6))


def test_failed_registry_event_stops_the_upload(files, tmp_path, monkeypatch):
    sent = []
    def fail(*args):
        raise OSError('disk full')
    monkeypatch.setattr(deploy, '_record_registry', lambda *a: None)
    monkeypatch.setattr(deploy, '_record_uploaded_stream', fail)
    monkeypatch.setattr(deploy, 'write_to_pipe', lambda host, stream, *a, **k: sent.append(stream))
    with pytest.raises(deploy.PartialUpload, match='stream 0 was sent.*disk full'):
        deploy.main([str(files[0]), '--scale', '8064', '--upload', '-o', str(tmp_path/'payloads')])
    assert sent == [0]


def test_registry_failure_prevents_all_live_writes(files, tmp_path, monkeypatch):
    def fail(*args):
        raise OSError('registry unavailable')
    monkeypatch.setattr(deploy, '_record_registry', fail)
    monkeypatch.setattr(deploy, 'write_to_pipe', lambda *a,**k: pytest.fail('Live write before registry'))
    monkeypatch.setattr(deploy, 'write_to_pipe_path', lambda *a,**k: pytest.fail('Live IB write before registry'))
    with pytest.raises(SystemExit) as exc:
        deploy.main([str(files[0]), '--scale', '8064', '--upload', '-o', str(tmp_path/'payloads')])
    assert exc.value.code == 1


def test_missing_second_host_stops_before_first_upload(files, tmp_path, monkeypatch):
    monkeypatch.delenv("CASM_SECONDARY_HOST")
    monkeypatch.setenv("CASM_SITE_CONFIG", str(tmp_path / "absent.toml"))
    monkeypatch.setattr(deploy, "_record_registry", lambda *a: pytest.fail("registered"))
    monkeypatch.setattr(deploy.subprocess, "run", lambda *a, **kw: pytest.fail("remote write"))
    with pytest.raises(SiteValueMissing, match="CASM_SECONDARY_HOST"):
        deploy.main([str(files[0]), "--scale", "8064", "--upload", "-o", str(tmp_path / "payloads")])
