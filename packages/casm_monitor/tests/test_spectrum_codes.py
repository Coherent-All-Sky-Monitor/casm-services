"""Spectra as fixed steps: every channel kept, half-step errors, exact zero and missing."""
import base64
import json
import math
from pathlib import Path

import numpy as np
import pytest

from casm_monitor.web import spectrum_codes as codes

FIXTURE = Path(__file__).parent.parent / 'frontend' / 'tests' / 'spectrum-codes.json'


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
    assert json.loads(FIXTURE.read_text()) == json.loads(json.dumps(fixture()))
