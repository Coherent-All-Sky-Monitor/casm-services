"""Blocks from live dump parts (casm_io.open_dump_part) and from SIGPROC filterbanks.

CB parts written with BFCORR_SUB_INCOH 1 hold CB minus IB. They are restored before anything
else sees them: CB + k * IB, with the IB part of the same index (same first sample, same grid).
bfcorr subtracts the IB ring sample from each CB sample with coefficient 1 (same channel and
time index); each dump writer then sums DOWNSAMP ring samples and divides by its own SCALE, so
k = INCOH_BEAM_DUMP_SCALE / BEAM_DUMP_SCALE when both use the same DOWNSAMP.
"""
from __future__ import annotations

import functools

import numpy as np
from casm_io.filterbank.beam_dump import open_dump_part
from casm_io.filterbank.header import read_sigproc_header

from . import reduce
from .engine import Block

MJD_UNIX = 40587.0


def _unix(mjd: float) -> float:
    return (mjd - MJD_UNIX) * 86400.0


IB_FAMILY = "beam_Incoherent"


def sub_incoh(hdr: dict) -> bool:
    """The part holds CB minus IB (bfcorr ran with --sub_incoh)."""
    return str(hdr.get("BFCORR_SUB_INCOH", "0")).strip() == "1"


def add_back_factor(cb_hdr: dict, ib_hdr: dict) -> float:
    """k in CB + k * IB that restores a subtracted CB part (dump units)."""
    d_cb, d_ib = int(cb_hdr["BEAM_DUMP_DOWNSAMP"]), int(ib_hdr["INCOH_BEAM_DUMP_DOWNSAMP"])
    if d_cb != d_ib:
        raise ValueError(f"CB and IB dumps use different DOWNSAMP ({d_cb}, {d_ib}); cannot restore the CB")
    return float(ib_hdr["INCOH_BEAM_DUMP_SCALE"]) / float(cb_hdr["BEAM_DUMP_SCALE"])


def _common_dumps(cb: dict, ib: dict) -> int:
    """Complete dumps both parts share; they must start on the same sample of the same grid."""
    if abs(cb["tsamp"] - ib["tsamp"]) > 1e-12 or cb["data"].shape[2:] != ib["data"].shape[2:]:
        raise ValueError("CB and IB parts have different sampling or shape")
    if abs(cb["tstart_mjd"] - ib["tstart_mjd"]) * 86400.0 > 0.5 * cb["tsamp"]:
        raise ValueError("CB and IB parts start on different samples")
    return min(cb["data"].shape[0], ib["data"].shape[0])


def _native_from_parts(paths: list, row: int, t_a: float, t_b: float,
                       ib_paths: list | None = None) -> tuple[float, np.ndarray]:
    """Native [nt, nchan] over [t_a, t_b) from consecutive parts of one family (missing parts skipped).

    ib_paths: the IB parts of the same indices; a subtracted CB part is restored with them, and
    skipped when its IB part is missing."""
    pieces, t_first = [], None
    for i, path in enumerate(paths):
        try:
            p = open_dump_part(str(path))
            ib, k, ndump = None, 0.0, p["data"].shape[0]
            if sub_incoh(p["header"]) and "beam_Incoherent" not in str(path):
                ib = open_dump_part(str(ib_paths[i]))
                k, ndump = add_back_factor(p["header"], ib["header"]), _common_dumps(p, ib)
        except (OSError, KeyError, ValueError, IndexError, TypeError):
            continue
        d, ts, t0 = p["data"], p["tsamp"], _unix(p["tstart_mjd"])
        ninner = d.shape[3]
        s0 = max(0, int(np.floor((t_a - t0) / ts)))
        s1 = min(ndump * ninner, int(np.ceil((t_b - t0) / ts)))
        if s1 <= s0:
            continue
        d0, d1 = s0 // ninner, -(-s1 // ninner)
        x = np.asarray(d[d0:d1, row], dtype=np.float32).transpose(0, 2, 1).reshape(-1, d.shape[2])
        if ib is not None:
            x = x + k * np.asarray(ib["data"][d0:d1, 0], dtype=np.float32).transpose(0, 2, 1).reshape(-1, d.shape[2])
        pieces.append(x[s0 - d0 * ninner:s1 - d0 * ninner])
        if t_first is None:
            t_first = t0 + s0 * ts
    if not pieces:
        return t_a, np.zeros((0, 0), np.float32)
    return t_first, np.concatenate(pieces)


def part_blocks(paths_by_family: dict, neighbours: dict, st: int, sf_fast: int) -> dict[str, Block]:
    """paths_by_family: family -> part path; neighbours: family -> [prev, this, next] paths.

    Subtracted CB parts need the IB family; without it this raises ValueError."""
    parts = {fam: open_dump_part(str(path)) for fam, path in paths_by_family.items()}
    ib = parts.get(IB_FAMILY)
    k, n = {}, {fam: p["data"].shape[0] for fam, p in parts.items()}
    for fam, p in parts.items():
        if fam != IB_FAMILY and sub_incoh(p["header"]):
            if ib is None:
                raise ValueError(f"{paths_by_family[fam]} holds CB minus IB and no IB part is given")
            k[fam] = add_back_factor(p["header"], ib["header"])
            n[fam] = _common_dumps(p, ib)
    if k:
        n[IB_FAMILY] = min(n[f] for f in k)
    ib_slow = functools.cache(lambda: reduce.slow_from_part(ib["data"][:n[IB_FAMILY]], 0, st)) if ib else None
    blocks = {}
    for fam, p in parts.items():
        d = p["data"][:n[fam]]
        freqs = p["fch1"] + p["foff"] * np.arange(d.shape[2])
        for row, beam in enumerate(p["beams"]):
            name = "IB" if fam == IB_FAMILY else f"CB {beam}"
            if fam == IB_FAMILY:
                slow = ib_slow
            elif fam in k:
                slow = (lambda d=d, row=row, kf=k[fam]: reduce.slow_from_part(d, row, st) + kf * ib_slow())
            else:
                slow = (lambda d=d, row=row: reduce.slow_from_part(d, row, st))
            if fam in k:
                di = ib["data"][:n[fam]]
                fast = (lambda bad, d=d, row=row, di=di, kf=k[fam]:
                        reduce.fast_from_part(d, row, bad, sf_fast) + kf * reduce.fast_from_part(di, 0, bad, sf_fast))
            else:
                fast = (lambda bad, d=d, row=row: reduce.fast_from_part(d, row, bad, sf_fast))
            blocks[name] = Block(
                name=name, t0=_unix(p["tstart_mjd"]), tsamp=p["tsamp"], freqs=freqs, slow=slow, fast=fast,
                native=lambda ta, tb, fam=fam, row=row: _native_from_parts(neighbours[fam], row, ta, tb,
                                                                           neighbours.get(IB_FAMILY)),
                sub_k=k.get(fam, 0.0))
    return blocks


class Filterbank:
    """A single-beam 32-bit SIGPROC filterbank mapped read-only, time-major [nsamp, nchan]."""

    def __init__(self, path: str):
        hdr, hsize = read_sigproc_header(path)
        if hdr.get("nbits") != 32:
            raise ValueError(f"{path}: expected 32-bit samples, got {hdr.get('nbits')}")
        self.nchan, self.tsamp = int(hdr["nchans"]), float(hdr["tsamp"])
        self.t0 = _unix(float(hdr["tstart"]))
        self.freqs = float(hdr["fch1"]) + float(hdr["foff"]) * np.arange(self.nchan)
        self.data = np.memmap(path, dtype=np.float32, mode="r", offset=hsize).reshape(-1, self.nchan)

    def rows(self, t_a: float, t_b: float) -> tuple[int, int]:
        r0 = max(0, int(np.floor((t_a - self.t0) / self.tsamp)))
        return r0, min(len(self.data), max(r0, int(np.ceil((t_b - self.t0) / self.tsamp))))

    def block(self, name: str, t_a: float, t_b: float, st: int, sf_fast: int,
              ib: "Filterbank | None" = None, k: float = 0.0) -> Block | None:
        """With ib and k: restore a CB minus IB file as CB + k * IB, row by row on the shared grid."""
        r0, r1 = self.rows(t_a, t_b)
        off = 0
        if ib is not None and k:
            if self.nchan != ib.nchan or abs(self.tsamp - ib.tsamp) > 1e-12:
                raise ValueError(f"{name} and the IB have different channels or sampling")
            off = int(round((self.t0 - ib.t0) / self.tsamp))           # IB row of this file's row 0
            r0, r1 = max(r0, -off), min(r1, len(ib.data) - off)
        if r1 - r0 < st * 64:
            return None
        x = self.data[r0:r1]
        xi = ib.data[r0 + off:r1 + off] if ib is not None and k else None

        def native(ta, tb):
            a, b = self.rows(ta, tb)
            if xi is not None:
                a = max(a, -off)
                b = max(a, min(b, len(ib.data) - off))
            out = np.asarray(self.data[a:b], dtype=np.float32)
            if xi is not None:
                out = out + k * np.asarray(ib.data[a + off:b + off], dtype=np.float32)
            return self.t0 + a * self.tsamp, out
        if xi is None:
            slow = lambda: reduce.slow_from_array(x, st)
            fast = lambda bad: reduce.fast_from_array(x, bad, sf_fast)
        else:
            slow = lambda: reduce.slow_from_array(x, st) + k * reduce.slow_from_array(xi, st)
            fast = lambda bad: reduce.fast_from_array(x, bad, sf_fast) + k * reduce.fast_from_array(xi, bad, sf_fast)
        return Block(name=name, t0=self.t0 + r0 * self.tsamp, tsamp=self.tsamp, freqs=self.freqs,
                     slow=slow, fast=fast, native=native, sub_k=k if xi is not None else 0.0)
