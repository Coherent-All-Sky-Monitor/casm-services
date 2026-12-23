"""Run the detector over archived filterbanks.

With the weights h5 that was live when the data were taken, figures carry the beam
pointings and the Sun response. With gate=True as well, the CB streams get the live
beam-pattern gate (it needs the Sun beam plus at least 2 far beams). Otherwise every
candidate is "ungated". Filterbanks carry no subtraction flag: when the raw parts they came
from read BFCORR_SUB_INCOH 1, pass add_ib = k (INCOH_BEAM_DUMP_SCALE / BEAM_DUMP_SCALE of those
parts) and the IB stream, and every CB stream is restored as CB + k * IB.
"""
from __future__ import annotations

from functools import partial
from pathlib import Path

from .config import Settings
from .engine import Engine
from .sky import coord_line
from .sources import Filterbank
from .sun import SunModel

BLOCK_S = 512 * 512 * 0.001048576          # one live dump part, s


def run_offline(streams: dict[str, str], t_a: float, t_b: float, s: Settings, out_dir: Path,
                weights: str | None = None, gate: bool = False, add_ib: float | None = None) -> list[dict]:
    """streams: name ('IB', 'CB 68') -> filterbank path; [t_a, t_b) unix seconds."""
    fils = {n: Filterbank(p) for n, p in streams.items()}
    if add_ib and "IB" not in fils:
        raise ValueError("restoring IB-subtracted CB filterbanks needs the IB stream")
    ib = fils.get("IB") if add_ib else None
    sun = None
    if weights:
        beams = sorted(int(n.split()[1]) for n in streams if n != "IB")
        sun = SunModel(weights, beams, Path(out_dir))
    if gate and sun is None:
        raise ValueError("the beam-pattern gate needs the weights h5")
    engine = Engine(s, out_dir, sun=sun, gate_enabled=gate, pointing=partial(coord_line, weights_h5=weights))
    out, t = [], t_a
    while t < t_b:
        te = min(t + BLOCK_S, t_b)
        blocks = {n: b for n, f in fils.items()
                  if (b := f.block(n, t, te, s.slow_t, s.fast_f, *((ib, add_ib) if n != "IB" and ib else ()))) is not None}
        if blocks:
            out += engine.process(blocks)
        t = te
    return out
