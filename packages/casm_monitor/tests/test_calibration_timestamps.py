from datetime import datetime, timezone

import pytest

from casm_monitor.jobs.cal_build import ParamError, _parse_utc, _window


@pytest.mark.parametrize('text', [
    '2026-10-20 19:08:00', '2026-10-20T19:08:00Z',
    '2026-10-20T19:08:00+00:00', '2026-10-20T19:08:00+0000',
    '2026-10-20T12:08:00-07:00', '2026-10-21T00:38:00+05:30',
])
def test_equivalent_times_normalize_to_identical_utc(text):
    seconds, driver = _parse_utc(text, 'Solve start')
    assert driver == '2026-10-20 19:08:00'
    assert seconds == datetime(2026, 10, 20, 19, 8, tzinfo=timezone.utc).timestamp()


def test_offset_windows_preserve_duration_and_future_guard():
    now = datetime(2026, 10, 27, tzinfo=timezone.utc).timestamp()
    strings, start, end = _window(['2026-10-20T12:08:00-07:00', '2026-10-20T20:08:00+00:00'], 'Solve', now=now)
    assert strings == ['2026-10-20 19:08:00', '2026-10-20 20:08:00']
    assert end-start == 3600
    with pytest.raises(ParamError, match='future'):
        _window(['2026-10-26T17:00:00-07:00', '2026-10-26T18:00:00-07:00'], 'Solve', now=now)


@pytest.mark.parametrize('text', ['not a date', '2026-10-20T19:08:00+25:00', '2026-10-35T19:08:00+00:00'])
def test_invalid_timestamps_have_one_readable_error(text):
    with pytest.raises(ParamError, match='not a UTC timestamp') as error:
        _parse_utc(text, 'Solve start')
    assert 'Input values did not match' not in str(error.value)
    assert len(str(error.value)) < 200
