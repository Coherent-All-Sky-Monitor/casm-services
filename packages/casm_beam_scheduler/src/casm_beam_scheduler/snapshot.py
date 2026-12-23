"""
Assemble a full 512-beam int8 weight snapshot for a given time.

A snapshot is a standard ``Int8StationaryWeights`` (schema v2.0), identical in
form to a stationary survey weights file, so it works unchanged with
``weights_inspect.py`` / ``plot_source_transit.py`` and with ``weights_deploy``.

The heavy setup (layout, frequency config, generator, calibration) is done once in
:func:`build_context`; :func:`assemble_snapshot` is then called per cadence step.

Per-beam overrides: a beam with its own ``calibration`` and/or extra
``inactive_antennas`` is rebuilt with that cal and that array config, and its
columns are spliced into the snapshot. Geometry is computed per beam and per
antenna, and the cal multiply and int8 rounding are elementwise, so a spliced beam
equals the same beam from a single build with its cal and antenna set; its
excluded antenna slots are zero.

Note on the two "scales":
  * int8 quantization ``scale_factor`` (127.0): fixed, fills the int8 range; stored
    as the HDF5 ``scale_factor`` attribute.
  * DADA ``SCALE`` header (``spec.scale``, default 8064): applied by the beamformer
    at runtime; passed to ``weights_deploy`` at upload time, not here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from bf_weights_generator.snap_weights import (
    Array64Config,
    Int8StationaryWeights,
    generate_combined_weights,
)
from bf_weights_generator.config import FrequencyConfig
from bf_weights_generator.make_cal_and_weights import load_cals, pol_path
from bf_weights_generator.weights import StationaryPointing

from .spec import SpecError, TrackingSpec, calibration_pols
from .fill import build_pointings

# int8 quantization scale (HDF5 scale_factor attr); distinct from DADA SCALE.
QUANT_SCALE_FACTOR = 127.0


def _freq_config(name: str) -> FrequencyConfig:
    if name == "layout_64ant":
        return FrequencyConfig.layout_64ant()
    # layout_32ant == the legacy default band (freq_end_voltage_mhz=468.75).
    return FrequencyConfig()


@dataclass
class SnapshotContext:
    """Reusable per-run state (built once, used for every cadence step)."""

    spec: TrackingSpec
    array_config: Array64Config
    freq_config: FrequencyConfig
    cal_weights: object  # CalibrationWeights, per-pol cals, or None
    active_positions: np.ndarray  # (n_active, 3) ENU, for elliptical grid spacing
    # Per-beam override cals keyed by spec path or template.
    cal_overrides: Dict[str, object] = field(default_factory=dict)
    # per-beam antenna sets, built once: {sorted inactive IDs: Array64Config}
    array_overrides: Dict[Tuple[int, ...], Array64Config] = field(default_factory=dict)
    # one dict per user beam, in spec order: index, name, kind, calibration,
    # calibration_source, inactive_antennas, n_active
    beam_setup: List[dict] = field(default_factory=list)
    # fill beams (always top-level cal and antenna set): n_fill, mode, path,
    # calibration, inactive_antennas, n_active
    fill_setup: dict = field(default_factory=dict)
    # from_weights fill: int8 values of the fill file's first n_beams beams
    fill_int8: Optional[np.ndarray] = None


@dataclass
class SnapshotResult:
    """One assembled snapshot."""

    weights: Int8StationaryWeights
    pointings: List[StationaryPointing]
    zero_mask: np.ndarray
    unix_time: float
    # beams built with their own cal: {beam index: path, or {pol: path}}
    beam_calibration: Dict[int, Union[str, Dict[int, str]]] = field(default_factory=dict)
    # beams built with extra inactive antennas: {beam index: all inactive IDs}
    beam_inactive: Dict[int, List[int]] = field(default_factory=dict)


def array_config_for(layout_csv: str, inactive_antennas: Sequence[int]) -> Array64Config:
    """Array config for a layout minus ``inactive_antennas``, via the canonical casm_io path."""
    from casm_io import AntennaMapping
    ant = AntennaMapping.load(layout_csv)
    if inactive_antennas:
        ant = ant.with_inactive(list(inactive_antennas))
    return Array64Config.from_antenna_mapping(ant)


def _load_calibration(path, active_pols):
    """One cal, or {pol: cal} for a dual-pol layout; None without a path."""
    if path is None:
        return None
    return load_cals(str(path), calibration_pols(path, active_pols))


def _calibration_record(path, active_pols):
    if path is None:
        return None
    pols = calibration_pols(path, active_pols)
    if pols == [None]:
        return str(path)
    return {pol: pol_path(str(path), pol) for pol in pols}


def _cal_coverage_problem(cals, array_config: Array64Config):
    if cals is None:
        return None
    for pol in array_config.active_pols or [None]:
        mask = array_config.active_mask
        if pol is not None:
            mask = mask & (array_config.pol == pol)
        active = {int(a) for a in array_config.antenna_ids[mask]}
        cal = cals[pol] if isinstance(cals, dict) else cals
        cal_ids = [int(a) for a in cal.ant_ids]
        missing = sorted(active.difference(cal_ids))
        dup = sorted(a for a in active if cal_ids.count(a) > 1)
        parts = []
        if missing:
            parts.append(f"missing antenna IDs {missing}")
        if dup:
            parts.append(f"duplicated antenna IDs {dup}")
        if parts:
            suffix = "" if pol is None else f" for pol {pol}"
            return " and ".join(parts) + suffix
    return None


def _check_cal_coverage(spec: TrackingSpec, array_config, cal_weights, cal_overrides,
                        array_overrides) -> None:
    """Every active antenna must appear exactly once in the cal that a beam uses.

    Fails at setup rather than at the first snapshot build, which in a live run
    comes after the step-0 wait.
    """
    base = tuple(sorted(set(spec.inactive_antennas)))

    problem = _cal_coverage_problem(cal_weights, array_config)
    if problem:
        raise SpecError(
            f"top-level calibration {spec.calibration} (used by the fill beams and the "
            f"beams without their own calibration) has {problem} among the "
            f"active antennas; use a cal that covers them or add them to inactive_antennas")
    names = {b.index: b.name for b in spec.beams}
    for (cal_path, inactive), idx in spec.beam_overrides.items():
        cal = cal_weights if cal_path is None else cal_overrides[cal_path]
        arr = array_config if inactive == base else array_overrides[inactive]
        problem = _cal_coverage_problem(cal, arr)
        if problem:
            beams = ", ".join(f"{i} '{names[i]}'" for i in idx)
            raise SpecError(
                f"calibration {cal_path or spec.calibration} has {problem} among "
                f"the active antennas of beam(s) {beams}; add the IDs to the beam's "
                f"inactive_antennas or use a cal that covers them")


def _beam_setup(spec: TrackingSpec, array_config, array_overrides) -> List[dict]:
    base = tuple(sorted(set(spec.inactive_antennas)))
    out = []
    for b in spec.beams:
        inactive = spec.beam_inactive(b)
        arr = array_config if inactive == base else array_overrides[inactive]
        out.append({
            "index": int(b.index),
            "name": b.name,
            "kind": b.kind,
            "calibration": _calibration_record(b.calibration or spec.calibration,
                                               array_config.active_pols),
            "calibration_source": "own" if b.calibration else "top-level",
            "inactive_antennas": [int(a) for a in inactive],
            "n_active": int(len(arr.active_indices)),
        })
    return out


def _load_fill_int8(path: str, n_beams: int, freq_config: FrequencyConfig) -> np.ndarray:
    """int8 values of the first ``n_beams`` beams of a from_weights fill file.

    The file must use this run's channels and int8 scale, because its values are
    copied into the snapshot unchanged.
    """
    import h5py

    with h5py.File(path, "r") as f:
        values = f["weights_int8"][:, :, :, :n_beams, :]
        freqs = f["frequencies_hz"][:]
        scale = float(f.attrs["scale_factor"])
    if values.shape[3] < n_beams:
        raise SpecError(f"fill.path '{path}' has only {values.shape[3]} beams but the spec "
                        f"needs {n_beams}")
    expected = freq_config.get_frequencies_hz()
    if freqs.shape != expected.shape or not np.allclose(freqs, expected, rtol=0, atol=1.0):
        raise SpecError(f"fill.path '{path}' has {len(freqs)} channels that differ from "
                        f"freq_config ({len(expected)} channels); its weights cannot be copied")
    if scale != QUANT_SCALE_FACTOR:
        raise SpecError(f"fill.path '{path}' has int8 scale_factor {scale}, "
                        f"expected {QUANT_SCALE_FACTOR}")
    return values


def build_context(spec: TrackingSpec) -> SnapshotContext:
    """Do the one-time expensive setup for a run.

    Builds the array via the canonical casm_io path
    (``AntennaMapping.load(layout).with_inactive(...)`` -> ``from_antenna_mapping``),
    which is what the calibration handoff and the deployed pipeline use. Using
    ``from_csv`` instead gives subtly different geometry (a ~24° per-channel phase
    error vs the proven beams), so this path is required for cal correctness.
    """
    array_config = array_config_for(spec.layout_csv, spec.inactive_antennas)
    freq_config = _freq_config(spec.freq_config)
    pols = array_config.active_pols
    cal_weights = _load_calibration(spec.calibration, pols)
    cal_overrides = {p: _load_calibration(p, pols) for p in spec.calibration_overrides}
    base = tuple(sorted(set(spec.inactive_antennas)))
    array_overrides = {
        inactive: array_config_for(spec.layout_csv, inactive)
        for _, inactive in spec.beam_overrides if inactive != base
    }
    _check_cal_coverage(spec, array_config, cal_weights, cal_overrides, array_overrides)
    active_positions = array_config.active_positions
    fill = spec.fill
    fill_setup = {
        "n_fill": int(spec.n_fill),
        "mode": fill.mode,
        "path": fill.path if fill.mode == "from_weights" else None,
        "calibration": _calibration_record(spec.calibration, pols),
        "inactive_antennas": [int(a) for a in sorted(set(spec.inactive_antennas))],
        "n_active": int(len(array_config.active_indices)),
    }
    fill_int8 = None
    if fill.mode == "from_weights":
        fill_int8 = _load_fill_int8(fill.path, spec.n_beams, freq_config)
    return SnapshotContext(
        spec=spec,
        array_config=array_config,
        freq_config=freq_config,
        cal_weights=cal_weights,
        active_positions=active_positions,
        cal_overrides=cal_overrides,
        array_overrides=array_overrides,
        beam_setup=_beam_setup(spec, array_config, array_overrides),
        fill_setup=fill_setup,
        fill_int8=fill_int8,
    )


def assemble_snapshot(ctx_or_spec, unix_time: float) -> SnapshotResult:
    """Build a full 512-beam int8 snapshot pointed for ``unix_time``.

    Accepts either a :class:`SnapshotContext` (preferred; reuses setup) or a
    :class:`TrackingSpec` (builds a context on the fly, convenient for one-shot
    use and tests).
    """
    ctx = ctx_or_spec if isinstance(ctx_or_spec, SnapshotContext) else build_context(ctx_or_spec)
    spec = ctx.spec

    pointings, zero_mask = build_pointings(spec, unix_time, positions_enu=ctx.active_positions)
    if len(pointings) != spec.n_beams:
        raise RuntimeError(f"expected {spec.n_beams} pointings, got {len(pointings)}")

    # Canonical combine path (geometry x calibration), matching the deployed
    # pipeline / cal handoff exactly. generate_combined_weights takes the full
    # pointing list and returns CombinedWeights -> .to_int8 gives the 64-antenna
    # CB int8 file.
    combined = generate_combined_weights(
        pointings,
        ctx.array_config,
        cal_weights=ctx.cal_weights,
        freq_config=ctx.freq_config,
        freq_order="descending",
    )
    weights = combined.to_int8(scale_factor=QUANT_SCALE_FACTOR)

    # Per-beam overrides: rebuild each (cal, antenna set) group with the same
    # pointing objects, then overwrite those beams' columns.
    base = tuple(sorted(set(spec.inactive_antennas)))
    beam_calibration, beam_inactive = {}, {}
    for (cal_path, inactive), idx in spec.beam_overrides.items():
        if cal_path is None:
            cal = ctx.cal_weights
        else:
            cal = ctx.cal_overrides.get(cal_path)
            if cal is None:
                cal = _load_calibration(cal_path, ctx.array_config.active_pols)
            record = _calibration_record(cal_path, ctx.array_config.active_pols)
            beam_calibration.update({i: record for i in idx})
        if inactive == base:
            arr = ctx.array_config
        else:
            arr = ctx.array_overrides.get(inactive)
            if arr is None:
                arr = array_config_for(spec.layout_csv, inactive)
            beam_inactive.update({i: list(inactive) for i in idx})
        sub = generate_combined_weights(
            [pointings[i] for i in idx],
            arr,
            cal_weights=cal,
            freq_config=ctx.freq_config,
            freq_order="descending",
        ).to_int8(scale_factor=QUANT_SCALE_FACTOR)
        weights.weights_int8[:, :, :, idx, :] = sub.weights_int8

    # Zero out null-fill beams. weights_int8 shape: (2, n_chan, 2, n_beams, n_slots).
    if zero_mask.any():
        weights.weights_int8[:, :, :, zero_mask, :] = 0

    # from_weights fill: copy the fill file's int8 values into every slot without a
    # user beam. Rebuilding them from the stored pointings can round a value 1 LSB
    # differently, and then a restore no longer matches the deployed survey file.
    if ctx.fill_int8 is not None:
        fill_slots = np.ones(spec.n_beams, dtype=bool)
        fill_slots[[b.index for b in spec.beams]] = False
        weights.weights_int8[:, :, :, fill_slots, :] = ctx.fill_int8[:, :, :, fill_slots, :]

    return SnapshotResult(
        weights=weights,
        pointings=pointings,
        zero_mask=zero_mask,
        unix_time=unix_time,
        beam_calibration=beam_calibration,
        beam_inactive=beam_inactive,
    )
