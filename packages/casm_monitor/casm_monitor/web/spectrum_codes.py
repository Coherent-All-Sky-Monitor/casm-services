"""Spectra as fixed steps, for pages read over slow links.

Every channel is kept. A spectrum is one 16-bit code per channel, sent as the
difference from the previous channel (zigzag), the high bytes of all channels
before the low bytes, in base64. Code 0 is a missing value. ``linear`` codes hold
``(code - 32768)*step``. ``log`` codes are those of the waterfall strips: 1 is an
exact zero, else ``10**((origin_db + (magnitude - 2)*step)/factor)``, with the top
bit for negative values. ``frontend/src/lib/spectrumCodes.ts`` decodes them.

Played SNAP spectra (``step_bytes``) take one byte per channel in the browser's
memory: the same differences in coarser steps, with the few that need more than a
byte listed apart. ``frontend/src/lib/snapSteps.ts`` decodes them.
"""
from __future__ import annotations

import base64
import math

import numpy as np

from .visibility_strips import channel_residuals, lanes, log_codes

STEP_DB = .01
PHASE_STEP = math.radians(.1)
# Of a played spectrum: a third of the noise between two saved reads.
PLAYBACK_STEP_DB = .05
# A difference that does not fit in one byte.
ESCAPE = 0xFF
LINEAR_ZERO = 0x8000


def linear_codes(values, step):
    """Codes of ``values`` in units of ``step``; beyond ±32767 steps they saturate."""
    a = np.asarray(values, dtype=float)
    finite = np.isfinite(a)
    steps = np.rint(np.where(finite, a, 0.) / step)
    return np.where(finite, np.clip(steps, 1 - LINEAR_ZERO, LINEAR_ZERO - 1) + LINEAR_ZERO, 0).astype(np.uint16)


def text(codes):
    """One base64 string per row of ``codes`` [spectrum, channel]."""
    residuals = channel_residuals(codes, 16)
    return [base64.b64encode(lanes(row, 2)).decode() for row in residuals]


def db_text(db):
    """Rows of dB values; the scale is ``dict(kind='linear', step=STEP_DB)``."""
    return text(linear_codes(db, STEP_DB))


def step_bytes(db):
    """``(escapes, body)`` of rows of dB values in ``PLAYBACK_STEP_DB`` steps.

    The body is one byte per channel, row after row: the zigzag difference from the
    previous channel's code, or ``ESCAPE`` for the next value of the 16-bit
    ``escapes`` that precede the bytes (every row starts with one).
    """
    residuals = channel_residuals(linear_codes(db, PLAYBACK_STEP_DB), 16)
    escapes = residuals[residuals >= ESCAPE]
    return len(escapes), escapes.astype('<u2').tobytes() + np.minimum(residuals, ESCAPE).astype(np.uint8).tobytes()


def quantity_text(values, quantity, auto):
    """``(scale, strings)`` for rows of one visibility quantity.

    Autocorrelations are powers (10 log10), crosses amplitudes (20 log10).
    """
    a = np.asarray(values, dtype=float)
    if quantity == 'phase':
        return dict(kind='linear', step=PHASE_STEP), text(linear_codes(a, PHASE_STEP))
    factor = 10 if auto else 20
    size = np.abs(a[np.isfinite(a) & (a != 0)])
    origin = math.floor(factor * math.log10(size.min())) if size.size else 0
    signed = quantity != 'amp'
    codes = log_codes(a, factor, signed, STEP_DB, origin)
    return dict(kind='log', step=STEP_DB, factor=factor, signed=signed, origin_db=origin), text(codes)
