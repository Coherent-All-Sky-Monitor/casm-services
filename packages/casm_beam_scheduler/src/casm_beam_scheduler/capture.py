"""
Filterbank capture for tracked beams.

The tracked beams flow through the normal beamformer output -> corner-turn ->
beam-dump path, exactly like any survey beam. To turn a beam dump into a SIGPROC
filterbank for a tracked beam we reuse the existing, empirically-tuned converter
(``casm_combine_time_contigous_multi_beam_dump_to_sigproc.py``), with one ``.fil`` per
tracked beam index, selected with ``--ibeam``.

This module is a thin orchestration wrapper: it does NOT re-implement the dump
parsing or detection. It just maps "tracked beam indices" -> converter invocations.
Per-beam fold/search uses the standard dspsr/filtool/prepfold recipe downstream.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List, Optional, Sequence

from casm_io.site import site_path


def tracked_beams_to_filterbank(
    infiles: Sequence[str],
    beam_indices: Sequence[int],
    out_dir: str,
    *,
    out_prefix: str = "track",
    converter: Optional[str] = None,
    python: str = "python3",
    extra_args: Optional[Sequence[str]] = None,
    dry_run: bool = False,
    log=print,
) -> List[str]:
    """Produce one ``.fil`` per tracked beam from a contiguous beam dump.

    Parameters
    ----------
    infiles : sequence of str
        Beam-dump ``.dat[.N]`` files (passed straight to the converter's
        ``--infile``; it sorts them by the ``.dat.N`` suffix).
    beam_indices : sequence of int
        The tracked beam slots to extract (the ``index`` values from the spec).
    out_dir : str
        Directory for the output filterbanks.
    out_prefix : str
        Filename prefix; output is ``{out_prefix}_beam{idx:04d}.fil``.
    converter : str
        Path to the beam-dump -> SIGPROC converter script.
    extra_args : sequence of str, optional
        Extra args forwarded to the converter (e.g. ``--no-header --nbeam 512``).

    Returns
    -------
    list of str
        Paths of the filterbanks that were (or would be) written.
    """
    converter = str(site_path("beam_converter", override=converter))
    if not Path(converter).exists() and not dry_run:
        raise FileNotFoundError(f"converter not found: {converter}")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    written: List[str] = []
    for idx in beam_indices:
        fil = str(out / f"{out_prefix}_beam{idx:04d}.fil")
        cmd = [python, converter, "--infile", *map(str, infiles),
               "--outfile", fil, "--ibeam", str(idx)]
        if extra_args:
            cmd += list(extra_args)
        if dry_run:
            log("[capture] DRY RUN: " + " ".join(cmd))
        else:
            log(f"[capture] beam {idx} -> {fil}")
            subprocess.run(cmd, check=True)
        written.append(fil)
    return written
