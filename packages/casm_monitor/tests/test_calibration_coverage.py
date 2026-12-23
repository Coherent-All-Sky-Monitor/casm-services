from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("casm_io")

from casm_monitor.web.calibration_coverage import coverage, require_coverage


@pytest.fixture
def recording(tmp_path, monkeypatch):
    from casm_io.correlator import formats
    fmt = formats.VisibilityFormat('fixture', 2, 120., 8, 2, 1., 480., 478., 'descending')
    monkeypatch.setattr(formats, 'load_format', lambda name: fmt)
    origin = (datetime.now(timezone.utc) - timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
    def window(a, b):
        return [(origin + timedelta(seconds=t)).isoformat() for t in (a, b)]
    def file(part, count=8, remainder=0, header=False):
        path = tmp_path / f'{origin.strftime("%Y-%m-%d-%H:%M:%S")}.dat.{part}'
        with path.open('wb') as stream:
            if header:
                text = 'HDR_SIZE 4096\nNCHAN 2\nNBASELINE 3\nCORR_DUMP_DUMPS_PER_FILE 8\nTSAMP 120000000\nFREQ_START 480\nCHANBW -1\n'
                stream.write(text.encode().ljust(4096, b'\0'))
            stream.truncate((4096 if header else 0) + count * 48 + remainder)
        return path
    return tmp_path, window, file


def test_complete_and_header_only_files(recording):
    root, window, file = recording
    path = file(0, header=True)
    assert coverage(root, {'Solve': window(0, 960)})['available']
    file(0, count=0, header=True)
    result = coverage(root, {'Night': window(0, 360)})
    assert not result['available']
    assert result['windows'][0]['issues'][0]['file'] == path.name
    assert 'Empty' in result['windows'][0]['issues'][0]['reason']


@pytest.mark.parametrize('count,remainder', [(0, 0), (0, 12), (4, 4), (9, 0)])
def test_empty_and_malformed_files_are_rejected(recording, count, remainder):
    root, window, file = recording
    file(0, count=count, remainder=remainder)
    with pytest.raises(ValueError, match='Night data unavailable.*UTC.*P[DS]T.*Choose another window'):
        require_coverage(root, {'Night': window(0, 360)})


def test_aligned_short_file_only_covers_complete_integrations(recording):
    root, window, file = recording
    file(0, count=4)
    assert coverage(root, {'Solve': window(0, 480)})['available']
    result = coverage(root, {'Solve': window(0, 600)})
    assert not result['available']
    assert result['windows'][0]['issues'][0]['start'] == datetime.fromisoformat(window(480, 600)[0]).timestamp()


def test_missing_part_and_missing_observation_end(recording):
    root, window, file = recording
    file(0)
    file(2)
    result = coverage(root, {'Solve': window(0, 4 * 960)})
    assert [i['reason'] for i in result['windows'][0]['issues']] == ['Missing visibility file', 'No visibility recording']


def test_file_boundary_and_minimum_samples(recording):
    root, window, file = recording
    file(0)
    file(1, count=0)
    assert coverage(root, {'Solve': window(0, 960)})['available']
    result = coverage(root, {'Solve': window(0, 120)})
    assert 'three integrations' in result['windows'][0]['issues'][0]['reason']


def test_fresh_check_detects_deleted_or_restored_file(recording):
    root, window, file = recording
    path = file(0)
    windows = {'Solve': window(0, 360)}
    assert coverage(root, windows)['available']
    path.unlink()
    assert not coverage(root, windows)['available']
    file(0)
    assert coverage(root, windows)['available']


def test_changing_file_is_not_approved(recording, monkeypatch):
    from casm_io.correlator import header
    root, window, file = recording
    path = file(0)
    original = header.get_header_offset
    def changing(filename):
        value = original(filename)
        with path.open('ab') as stream:
            stream.write(b'x')
        return value
    monkeypatch.setattr(header, 'get_header_offset', changing)
    result = coverage(root, {'Solve': window(0, 360)})
    assert 'still changing' in result['windows'][0]['issues'][0]['reason']
