"""
Cadence scheduler: assemble -> save -> upload, on a fixed cadence.

For each step the scheduler builds a full 512-beam snapshot with the tracked
beams pointed at the **midpoint of the weights' validity window** (to halve the
worst-case inter-update pointing error), saves it as a standard int8 HDF5 file,
and (if enabled) uploads it to the live beamformer via ``weights_deploy`` with
``UTC_START`` set to the window start.

Production-safety guards (this writes to a LIVE FRB-search beamformer):
  * never upload an all-zero weight set (would blank the live survey);
  * a ``UTC_START`` that has already passed by upload time is re-stamped to
    ``now + _RESTAMP_MARGIN_SEC`` (the downstream pipeline applies on the next
    67 ms block, so a late apply is only a small pointing staleness), unless the
    step is late by more than one full cadence. The scheduler skips such
    steps because the next snapshot has a more accurate pointing.
  * deploy failures are caught and logged, not allowed to kill the run silently;
  * on exit, tracked slots are restored to a *survey grid* (never to zeros),
    also when the only upload stopped after some of the streams.
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import shutil
import signal
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

import numpy as np

from bf_weights_generator.io import save_int8_weights_hdf5
from bf_weights_generator.weights_dada import HDR_SIZE, SUBBAND_WIDTH
from casm_t2 import weights_deploy

from .spec import TrackingSpec, FillSpec
from .snapshot import build_context, assemble_snapshot, SnapshotContext

from .sources import parse_utc, format_utc

# How far in the past a UTC_START may be before we re-stamp it (seconds).
_PAST_SLOP_SEC = 2.0
# Margin used when re-stamping a late UTC_START: now + this (seconds).
_RESTAMP_MARGIN_SEC = 5.0


@dataclass
class ScheduleStep:
    k: int
    upload_wall: float   # wall-clock time to push this update
    apply_time: float    # UTC_START (start of validity window)
    point_time: float    # time the tracked beams are pointed at (window midpoint)


def schedule_times(spec: TrackingSpec, start: Optional[float] = None) -> List[ScheduleStep]:
    """Compute the schedule of cadence steps for a spec.

    ``apply_time = upload_wall + lookahead`` is the UTC_START handed to the
    beamformer; ``point_time = apply_time + cadence/2`` is where tracked beams
    are aimed (midpoint of the [apply, apply+cadence) validity window).

    ``n_steps = ceil(duration/cadence) + 1``. The trailing ``+1`` guarantees the
    last validity window covers the end of ``duration_sec`` (the final window
    extends one cadence past it).
    """
    if start is None:
        start = parse_utc(spec.start_utc)
    cadence = spec.cadence_sec
    n_steps = max(1, int(math.ceil(spec.duration_sec / cadence)) + 1)
    steps = []
    for k in range(n_steps):
        upload_wall = start + k * cadence
        apply_time = upload_wall + spec.lookahead_sec
        point_time = apply_time + cadence / 2.0
        steps.append(ScheduleStep(k, upload_wall, apply_time, point_time))
    return steps


def _snapshot_path(spec: TrackingSpec, apply_time: float, tmpdir: str) -> str:
    if spec.output.save_dir:
        Path(spec.output.save_dir).mkdir(parents=True, exist_ok=True)
        return os.path.join(spec.output.save_dir, f"track_{format_utc(apply_time)}.h5")
    return os.path.join(tmpdir, f"track_{format_utc(apply_time)}.h5")


def _record_beam_setup(path: str, ctx: SnapshotContext, snap) -> None:
    """Store the calibration and antenna setup as root attrs of a saved snapshot.

    ``calibration`` / ``inactive_antennas`` are the top-level values (fill beams and
    beams without overrides). Calibration templates are recorded as JSON maps
    from pol to resolved path. ``beam_calibration_overrides`` is JSON keyed by
    beam index, ``beam_inactive_antennas`` is JSON {beam index: all inactive IDs}, and
    ``beam_setup`` is JSON {"beams": [...per user beam...], "fill": {...}}.
    """
    import h5py

    spec = ctx.spec
    calibration = ctx.fill_setup["calibration"] or ""
    if isinstance(calibration, dict):
        calibration = json.dumps(calibration)
    with h5py.File(path, "a") as f:
        f.attrs["calibration"] = calibration
        f.attrs["inactive_antennas"] = json.dumps(sorted(spec.inactive_antennas))
        f.attrs["beam_calibration_overrides"] = json.dumps(
            {str(i): p for i, p in sorted(snap.beam_calibration.items())}
        )
        f.attrs["beam_inactive_antennas"] = json.dumps(
            {str(i): a for i, a in sorted(snap.beam_inactive.items())}
        )
        f.attrs["beam_setup"] = json.dumps({"beams": ctx.beam_setup, "fill": ctx.fill_setup})


def _log_setup(ctx: SnapshotContext, log) -> None:
    """One start-of-run line per user beam plus one for the fill beams."""
    def cal_text(path, source):
        if isinstance(path, dict):
            path = ", ".join(f"pol {pol}: {file}" for pol, file in path.items())
        return f"calibration {path} ({source})" if path else "calibration none (geometry only)"

    for b in ctx.beam_setup:
        log(f"[scheduler] beam {b['index']} '{b['name']}' ({b['kind']}): "
            f"{cal_text(b['calibration'], b['calibration_source'])}, "
            f"inactive {b['inactive_antennas']}, {b['n_active']} active antennas")
    f = ctx.fill_setup
    if f["path"]:
        log(f"[scheduler] fill: {f['n_fill']} beam(s) ({f['mode']} {f['path']}): "
            f"int8 weights copied from the file")
        return
    log(f"[scheduler] fill: {f['n_fill']} beam(s) ({f['mode']}): "
        f"{cal_text(f['calibration'], 'top-level')}, "
        f"inactive {f['inactive_antennas']}, {f['n_active']} active antennas")


def _upload(
    path: str, spec: TrackingSpec, apply_time: float, tmpdir: str,
    *, dry_run: bool, allow_past: bool = False, log=print,
    max_lateness_sec: Optional[float] = None,
) -> Optional[float]:
    """Push one snapshot file to the live beamformer FIFOs via weights_deploy.

    A ``UTC_START`` that has already passed by more than ``_PAST_SLOP_SEC`` is
    re-stamped to ``now + _RESTAMP_MARGIN_SEC`` (weights_deploy builds the
    DADA headers from ``--utc-start``, so this rewrites the ``UTC_START`` bytes
    in every subband file it writes). The pointing was computed for the step's
    midpoint, so applying a little late is a small pointing staleness, not an
    error, and the downstream pipeline applies a past UTC_START on the next
    67 ms block.

    Sanity ceiling: if the step is late by more than ``max_lateness_sec`` (one
    full cadence by default), skip the upload. The next step's snapshot has
    a more accurate pointing. The survey restore
    passes ``inf``: there is no next step, and leaving tracked slots off-grid is
    worse than a late restore.

    Returns the ``UTC_START`` actually used, or ``None`` if the step was skipped
    as too late. Raises on deploy failure; callers decide how to handle it.
    """
    ceiling = spec.cadence_sec if max_lateness_sec is None else max_lateness_sec
    if not dry_run and not allow_past:
        lateness = time.time() - apply_time
        if lateness > _PAST_SLOP_SEC:
            if lateness > ceiling:
                log(f"[scheduler] WARNING: SKIPPING upload: "
                    f"UTC_START={format_utc(apply_time)} is {lateness:.1f}s in the past, "
                    f"more than one cadence ({ceiling:.0f}s). These weights are "
                    f"doubly stale and the next step's snapshot is already more correct. "
                    f"Beams stay on the previous pointing until then.")
                return None
            restamped = time.time() + _RESTAMP_MARGIN_SEC
            log(f"[scheduler] WARNING: UTC_START={format_utc(apply_time)} is "
                f"{lateness:.1f}s in the past (snapshot build + FIFO push overran the "
                f"lookahead); re-stamping to {format_utc(restamped)} and uploading. "
                f"Pointing is {lateness + _RESTAMP_MARGIN_SEC:.1f}s stale.")
            apply_time = restamped
    streams = ",".join(str(s) for s in spec.output.streams)
    argv = [
        path,
        "--upload",
        "--utc-start", format_utc(apply_time),
        "--scale", str(spec.scale),
        "--streams", streams,
        "--output-dir", tmpdir,   # where deploy writes its direct.dada.* scratch
    ]
    if dry_run:
        argv.append("--dry-run")
    weights_deploy.main(argv)
    return apply_time


def _is_all_zero(snap) -> bool:
    return not np.any(snap.weights.weights_int8)


def _gen_subband_bytes(snap) -> int:
    """Bytes deploy will send per 512-channel subband (header + int8 data)."""
    _, _, npol, nbeam, nslots = snap.weights.weights_int8.shape
    return HDR_SIZE + 2 * SUBBAND_WIDTH * npol * nbeam * nslots  # 2 = re/im, int8


def _preflight_size_check(snap, log, allow_size_mismatch: bool) -> None:
    """Check the generated subband size against the deployed default weights."""
    gen = _gen_subband_bytes(snap)
    ref_path = weights_deploy.default_dest_path("cb", 0)
    if not os.path.exists(ref_path):
        log(f"[scheduler] WARNING: no deployed default weights at {ref_path} to size-check "
            f"against; cannot verify live compatibility (generated {gen:,} B/subband)")
        return
    ref = os.path.getsize(ref_path)
    if gen != ref:
        _, _, _, nbeam, nslots = snap.weights.weights_int8.shape
        msg = (
            f"refusing live upload: generated weights are {gen:,} B/subband "
            f"({nbeam} beams x {nslots} antenna slots), but the live beamformer "
            f"expects {ref:,} B/subband (from {ref_path}). These sizes are INCOMPATIBLE. "
            f"Reconcile the layout and beam count, or pass allow_size_mismatch=True / "
            f"--allow-size-mismatch to override."
        )
        if allow_size_mismatch:
            log(f"[scheduler] WARNING (override): {msg}")
        else:
            raise RuntimeError(msg)


def run_schedule(
    spec: TrackingSpec,
    *,
    dry_run: bool = False,
    once: bool = False,
    sleep: bool = True,
    restore_on_exit: bool = True,
    allow_past: bool = False,
    allow_size_mismatch: bool = False,
    log=print,
) -> int:
    """Run the cadence loop. Returns the number of snapshots successfully emitted.

    Parameters
    ----------
    dry_run : bool
        Build/save snapshots and show upload actions, but do not write to FIFOs.
    once : bool
        Emit a single snapshot for ``start_utc`` (or now) and return.
    sleep : bool
        In real-time mode, sleep until each step's wall-clock target. Set False
        for back-to-back emission (e.g. pre-generating a whole run, or tests).
    restore_on_exit : bool
        On exit, re-upload a survey-grid snapshot so tracked slots return to the
        grid. Skipped in dry-run and when no stream was written.
    allow_past : bool
        Upload a past UTC_START verbatim, skipping the re-stamp and the
        one-cadence lateness ceiling. Off by default.
    """
    ctx = build_context(spec)
    steps = schedule_times(spec)
    if once:
        steps = steps[:1]
    _log_setup(ctx, log)

    stop = {"flag": False}

    def _handle(signum, frame):
        stop["flag"] = True
        log(f"[scheduler] received signal {signum}; finishing current step then stopping")

    prev_handlers = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            prev_handlers[sig] = signal.signal(sig, _handle)
        except (ValueError, OSError):
            pass  # Skip signal handling outside the main thread (e.g. in tests).

    emitted = 0
    uploaded_live = 0
    partial = 0
    failures = 0
    skipped_late = 0
    size_checked = False
    tmpdir = tempfile.mkdtemp(prefix="casm_track_")
    try:
        for step in steps:
            if stop["flag"]:
                break
            if sleep and not dry_run:
                wait = step.upload_wall - time.time()
                if wait > 0:
                    log(f"[scheduler] step {step.k}: sleeping {wait:.1f}s until "
                        f"{format_utc(step.upload_wall)}")
                    _interruptible_sleep(wait, stop)
                    if stop["flag"]:
                        break

            snap = assemble_snapshot(ctx, step.point_time)
            _warn_below_horizon(spec, snap, step, log)
            path = _snapshot_path(spec, step.apply_time, tmpdir)
            save_int8_weights_hdf5(snap.weights, path, overwrite=True)
            _record_beam_setup(path, ctx, snap)
            tracked = ", ".join(
                f"{b.name}@beam{b.index}" for b in spec.beams if b.is_tracking
            ) or "(none)"
            log(f"[scheduler] step {step.k}: UTC_START={format_utc(step.apply_time)} "
                f"point={format_utc(step.point_time)} tracked=[{tracked}] -> {path}")

            if spec.output.upload and not dry_run and not size_checked:
                # One-time live-compatibility check against the deployed weights.
                _preflight_size_check(snap, log, allow_size_mismatch)
                size_checked = True

            if spec.output.upload or dry_run:
                if not dry_run and _is_all_zero(snap):
                    failures += 1
                    log(f"[scheduler] ERROR step {step.k}: snapshot is ALL ZERO; "
                        f"refusing to upload (would blank the live survey)")
                else:
                    try:
                        used = _upload(path, spec, step.apply_time, tmpdir,
                                       dry_run=dry_run, allow_past=allow_past, log=log)
                        if not dry_run:
                            if used is None:
                                skipped_late += 1
                            else:
                                uploaded_live += 1
                    except (SystemExit, Exception) as e:  # noqa: BLE001
                        failures += 1
                        partial += isinstance(e, weights_deploy.PartialUpload)
                        log(f"[scheduler] ERROR step {step.k}: upload failed: {e!r}")

            # Don't accumulate transient snapshots on disk for long runs.
            if not spec.output.save_dir and os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
            emitted += 1

        # Only restore if at least one stream may hold tracking weights.
        if restore_on_exit and not dry_run and uploaded_live + partial > 0 and spec.tracking_indices:
            try:
                _restore_survey(spec, ctx, tmpdir, allow_past=allow_past, log=log)
            except (SystemExit, Exception) as e:  # noqa: BLE001
                log(f"[scheduler] WARNING: survey restore failed: {e!r}. Tracked beam "
                    f"slots may be left off-grid; restore manually")
    finally:
        for sig, h in prev_handlers.items():
            try:
                signal.signal(sig, h)
            except (ValueError, OSError):
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)

    if failures or skipped_late:
        log(f"[scheduler] done: {emitted} step(s), {uploaded_live} live upload(s), "
            f"{failures} failure(s), {skipped_late} skipped as >1 cadence late")
    else:
        log(f"[scheduler] done: {emitted} snapshot(s) emitted")
    return emitted


def _restore_survey(spec: TrackingSpec, ctx: SnapshotContext, tmpdir: str,
                    *, allow_past: bool, log) -> None:
    """Re-upload a snapshot with all tracked beams replaced by survey fill.

    Forces a non-zero (grid or from_weights) fill: restoring to an all-zero set
    would blank the entire 512-beam survey, so a 'zero' fill is overridden to grid.
    """
    log("[scheduler] restoring tracked beam slots to survey")
    restore_spec = _survey_only_spec(spec)
    restore_ctx = dataclasses.replace(ctx, spec=restore_spec)
    now_apply = time.time() + spec.lookahead_sec
    snap = assemble_snapshot(restore_ctx, now_apply + spec.cadence_sec / 2.0)
    if _is_all_zero(snap):
        raise RuntimeError("survey restore snapshot is all zero; refusing to upload")
    path = os.path.join(tmpdir, f"restore_{format_utc(now_apply)}.h5")
    save_int8_weights_hdf5(snap.weights, path, overwrite=True)
    # No ceiling here: there is no next step, and leaving tracked slots off the
    # survey grid is worse than a restore that applies a little late.
    _upload(path, spec, now_apply, tmpdir, dry_run=False, allow_past=allow_past,
            log=log, max_lateness_sec=float("inf"))


def _survey_only_spec(spec: TrackingSpec) -> TrackingSpec:
    """Spec with no explicit beams and a guaranteed non-zero fill (for restore)."""
    fill = spec.fill
    if fill.mode == "zero":
        # Restore a survey grid to avoid zero weights.
        fill = FillSpec(mode="grid", spacing_deg=fill.spacing_deg,
                        alt_min_deg=fill.alt_min_deg, alt_max_deg=fill.alt_max_deg,
                        elliptical=fill.elliptical)
    return dataclasses.replace(spec, beams=[], fill=fill)


def _warn_below_horizon(spec: TrackingSpec, snap, step: ScheduleStep, log) -> None:
    """Log a warning if any tracked beam has dropped below the horizon."""
    for b in spec.beams:
        if b.is_tracking and snap.pointings[b.index].alt_deg < 0.0:
            log(f"[scheduler] WARNING step {step.k}: tracked beam '{b.name}' "
                f"(slot {b.index}) is below the horizon "
                f"(alt={snap.pointings[b.index].alt_deg:.1f}°). Pointing is meaningless.")


def _interruptible_sleep(seconds: float, stop: dict) -> None:
    end = time.time() + seconds
    while time.time() < end and not stop["flag"]:
        time.sleep(max(0.0, min(0.5, end - time.time())))
