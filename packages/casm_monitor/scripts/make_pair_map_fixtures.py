#!/usr/bin/env python
"""Write frontend/tests/pair-map-fixtures.json: blocks of the All pairs map as the
server codes them, and the values the page must read from them
(frontend/tests/pair-map.test.mjs)."""
import base64
import json
from pathlib import Path

import numpy as np

from casm_monitor.web import pair_map
from casm_monitor.web.visibility_strips import frame

OUT = Path(__file__).resolve().parents[1] / 'frontend' / 'tests' / 'pair-map-fixtures.json'
PAIRS = [(2, 2), (2, 8), (8, 70)]
CHANNELS = [5, 21, 37, 53]
AT = [['2026-09-21-10:00:00', [64, 128]], ['2026-09-21-13:00:07', [0]]]


def samples():
    """complex64 [integration, pair, channel]: large and small steps, a zero, a missing one."""
    z = np.empty((3, len(PAIRS), len(CHANNELS)), np.complex64)
    for t, p, c in np.ndindex(z.shape):
        g = 7919 * (t * 100 + p * 10 + c + 1)
        z[t, p, c] = complex(g % 2003 - 1001, g % 1009 - 504) * 10. ** (g % 4)
    z[:, 0] = np.abs(z[:, 0])
    z[1, 1, 2] = 0
    z[2, 2, 1] = complex(np.nan, np.nan)
    return z


def fixtures():
    z, cross = samples(), np.array([i != j for i, j in PAIRS])
    held = lambda v: [None if not np.isfinite(x) else round(float(x), 6) for x in np.moveaxis(v, 0, -1).ravel()]
    out = dict(pairs=PAIRS, channels=CHANNELS, at=AT, blocks=[],
               values=dict(amp=held(np.abs(z)), real=held(z.real), imag=held(z.imag), phase=held(np.angle(z))))
    for quantity in pair_map.QUANTITIES:
        for fmt in pair_map.FORMATS:
            meta = dict(version=pair_map.FORMAT, quantity=quantity, format=fmt, channels=CHANNELS, at=AT, layout='pair,channel,time')
            out['blocks'].append(dict(quantity=quantity, format=fmt,
                                      body=base64.b64encode(frame(*pair_map.coded(meta, z, cross, quantity, fmt))).decode()))
    return json.loads(json.dumps(out))


if __name__ == '__main__':
    OUT.write_text(json.dumps(fixtures(), separators=(',', ':')) + '\n')
