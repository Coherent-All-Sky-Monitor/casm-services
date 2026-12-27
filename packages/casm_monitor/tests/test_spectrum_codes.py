"""Spectra as fixed steps: every channel kept, half-step errors, exact zero and missing."""
import base64
import json
import math
from pathlib import Path

import numpy as np
import pytest

from casm_monitor.web import spectrum_codes as codes
from casm_monitor.web.visibility_strips import frame

FIXTURE = Path(__file__).parent.parent / 'frontend' / 'tests' / 'spectrum-codes.json'
STEPS_FIXTURE = FIXTURE.with_name('snap-steps.json')


def decode(text, scale):
    """The browser's decoder (lib/spectrumCodes.ts)."""
    raw = np.frombuffer(base64.b64decode(text), np.uint8).astype(int)
    d = raw[:len(raw) // 2] << 8 | raw[len(raw) // 2:]
    c = np.cumsum((d >> 1) ^ -(d & 1)) & 0xffff
    if scale['kind'] == 'linear':
        return np.where(c == 0, np.nan, (c - 0x8000) * scale['step'])
    m = c & 0x7fff if scale['signed'] else c
    v = 10. ** ((scale['origin_db'] + (m - 2) * scale['step']) / scale['factor'])
    v = np.where(scale['signed'] & (c >= 0x8000), -v, v)
    return np.where(c == 0, np.nan, np.where(m == 1, 0., v))


def rows(seed=5, n=3072):
    r = np.random.default_rng(seed)
    a = r.normal(size=(4, n)) * 10 ** r.uniform(-3, 9, size=(4, n))
    a[0, 5], a[1, 7], a[2, :40], a[3, -1] = np.nan, 0, np.nan, np.inf
    return a


@pytest.mark.parametrize('quantity, auto', [('amp', False), ('real', False), ('imag', False), ('real', True)])
def test_amplitudes_and_powers_keep_every_channel_within_half_a_hundredth_of_a_db(quantity, auto):
    a = np.abs(rows()) if quantity == 'amp' else rows()
    scale, texts = codes.quantity_text(a, quantity, auto)
    for row, text in zip(a, texts):
        out = decode(text, scale)
        assert out.shape == row.shape
        finite = np.isfinite(row)
        assert np.array_equal(np.isfinite(out), finite)
        assert np.array_equal(np.sign(out[finite]), np.sign(row[finite]))
        some = finite & (row != 0)
        assert np.max(np.abs((10 if auto else 20) * np.log10(out[some] / row[some]))) <= .005 + 1e-9


def test_phase_and_db_keep_every_channel_within_half_a_step():
    phase = np.random.default_rng(1).uniform(-np.pi, np.pi, size=(3, 3072))
    phase[0, :3] = np.nan, np.pi, -np.pi
    scale, texts = codes.quantity_text(phase, 'phase', False)
    out = np.array([decode(t, scale) for t in texts])
    assert np.array_equal(np.isnan(out), np.isnan(phase))
    assert np.nanmax(np.abs(out - phase)) <= math.radians(.05) + 1e-9
    db = np.random.default_rng(2).uniform(-160, 90, size=(2, 4096))
    db[1, 9] = np.nan
    out = np.array([decode(t, dict(kind='linear', step=codes.STEP_DB)) for t in codes.db_text(db)])
    assert np.array_equal(np.isnan(out), np.isnan(db)) and np.nanmax(np.abs(out - db)) <= .005 + 1e-9


def test_a_spectrum_without_values_has_a_scale():
    scale, texts = codes.quantity_text(np.array([[np.nan, 0., 0.]]), 'imag', True)
    assert np.array_equal(decode(texts[0], scale), [np.nan, 0, 0], equal_nan=True)


def test_played_spectra_take_one_byte_per_channel_and_list_the_large_steps():
    db = np.cumsum(np.random.default_rng(6).normal(size=(3, 4096)), axis=1)*.1 - 60
    db[0, 10], db[1, 100], db[2, :] = np.nan, 40, np.nan
    n, body = codes.step_bytes(db)
    assert len(body) == 2*n + db.size
    assert np.count_nonzero(np.frombuffer(body, np.uint8, offset=2*n) == codes.ESCAPE) == n
    # The first channel of a row with values, both sides of the gap and of the peak.
    assert n == 1 + 2 + 1 + 2


def fixture():
    a = rows(9, 24)
    out = {}
    for name, values, quantity in (('amp', np.abs(a[1]), 'amp'), ('real', a[1], 'real'), ('missing', a[0], 'imag'),
                                   ('phase', np.angle(np.exp(1j * a[1])), 'phase')):
        scale, texts = codes.quantity_text(values[None], quantity, name == 'real')
        out[name] = dict(scale=scale, text=texts[0], values=[float(v) if np.isfinite(v) else None for v in values],
                         db_error=codes.STEP_DB / 2, error=codes.PHASE_STEP / 2)
    db = np.linspace(-90, -20, 24)
    out['db'] = dict(scale=dict(kind='linear', step=codes.STEP_DB), text=codes.db_text(db[None])[0], values=db.tolist(),
                     db_error=codes.STEP_DB / 2, error=codes.STEP_DB / 2)
    return out


def test_the_browser_tests_decode_what_this_encoder_writes():
    saved, made = json.loads(FIXTURE.read_text()), json.loads(json.dumps(fixture()))
    # The last digit of numpy's log and angle depends on the processor, so the
    # values are compared within that; the codes are exact.
    for entry in made.values():
        entry['values'] = [v if v is None else pytest.approx(v, rel=1e-12, abs=0) for v in entry['values']]
    assert saved == made


def steps_fixture():
    """Two reads of two inputs; the second board has no read in the first of them."""
    i = np.arange(4096)
    db = np.round(-60 + 20*np.sin(i/300), 3)
    db[::500] += 30
    db[10:13] = np.nan
    n, body = codes.step_bytes(np.stack([db, np.full(4096, np.nan), db + 1, db - 7]))
    boards = [[dict(ip='a', ts=1), dict(ip='b', ts=None)], [dict(ip='a', ts=2), dict(ip='b', ts=3)]]
    header = dict(version=2, encoding='steps8', step_db=codes.PLAYBACK_STEP_DB, escapes=n, shape=[2, 2, 4096],
                  inputs=['a/6', 'b/0'], frames=[dict(ids=[k], boards=b) for k, b in enumerate(boards)])
    return dict(reply=base64.b64encode(frame(header, body)).decode())


def test_the_browser_tests_decode_the_played_spectra_this_encoder_writes():
    assert json.loads(STEPS_FIXTURE.read_text()) == steps_fixture()
