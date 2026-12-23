"""Tests for per-beam calibration overrides (BeamSpec.calibration)."""

import json

import h5py
import numpy as np
import pytest

pytest.importorskip("bf_weights_generator")

from bf_weights_generator import snap_weights
from bf_weights_generator.snap_weights import generate_combined_weights
from bf_weights_generator.config import FrequencyConfig

from casm_beam_scheduler import snapshot as snapmod
from casm_beam_scheduler.spec import TrackingSpec, SpecError
from casm_beam_scheduler.snapshot import (
    assemble_snapshot, build_context, QUANT_SCALE_FACTOR,
)
from casm_beam_scheduler.fill import build_pointings
from casm_beam_scheduler.scheduler import run_schedule

T0 = 1780000000.0
N_BEAMS = 16
OTHERS_X = [1, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]   # beams left on the global cal


def _spec_dict(layout_csv, *, calibration=None, overrides=None, fill_mode="grid",
               inactive=None, global_inactive=None):
    """Four user beams (0-3) plus grid fill.

    ``overrides`` maps beam index -> cal path; ``inactive`` maps beam index -> antenna IDs.
    """
    overrides = overrides or {}
    inactive = inactive or {}
    beams = [
        {"track": {"ra_deg": 53.247, "dec_deg": 54.579}, "name": "B0329", "index": 0},
        {"stationary": {"alt_deg": 72.5, "az_deg": 123.0}, "name": "stat", "index": 1},
        {"track": {"ra_deg": 83.633, "dec_deg": 22.014}, "name": "crab", "index": 2},
        {"stationary": {"alt_deg": 50.0, "az_deg": 200.0}, "name": "stat2", "index": 3},
    ]
    for b in beams:
        if b["index"] in overrides:
            b["calibration"] = overrides[b["index"]]
        if b["index"] in inactive:
            b["inactive_antennas"] = inactive[b["index"]]
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "calibration": calibration,
        "scale": 32,
        "n_beams": N_BEAMS,
        "beams": beams,
        "fill": {"mode": fill_mode, "spacing_deg": 8, "elliptical": False},
        "output": {"upload": False},
    }
    if global_inactive is not None:
        d["inactive_antennas"] = global_inactive
    return d


def _spec(layout_csv, **kw):
    return TrackingSpec.from_dict(_spec_dict(layout_csv, **kw), resolve_sources=False)


def _write_cal(path, ant_ids, seed, *, phasor=None):
    """Synthetic phase-only cal in the casm_calibrator HDF5 layout, a few flagged channels."""
    rng = np.random.default_rng(seed)
    freqs = np.sort(FrequencyConfig.layout_64ant().get_frequencies_hz())   # ascending
    n_chan = len(freqs)
    w = np.exp(1j * rng.uniform(-np.pi, np.pi, (len(ant_ids), n_chan))).astype(np.complex64)
    flags = np.ones(n_chan, dtype=bool)
    flags[rng.choice(n_chan, 40, replace=False)] = False
    if phasor is not None:
        w.fill(phasor)
        flags.fill(True)
    with h5py.File(path, "w") as f:
        f["weights"] = w
        f["flags"] = flags
        f["ant_ids"] = np.asarray(ant_ids, dtype=int)
        f["freqs_hz"] = freqs
        f.attrs["ref_ant_id"] = int(ant_ids[0])
        f.attrs["source"] = f"SYNTH{seed}"
    return str(path)


def _active_ids(layout_csv):
    arr = build_context(_spec(layout_csv)).array_config
    return [int(arr.antenna_ids[i]) for i in arr.active_indices]


def _cb_slots(layout_csv, ant_ids):
    """CB antenna-axis slots of the given antenna IDs."""
    arr = build_context(_spec(layout_csv)).array_config
    return sorted(int(arr.packet_idx[s]) for s in range(len(arr.antenna_ids))
                  if int(arr.antenna_ids[s]) in set(ant_ids))


@pytest.fixture(scope="module")
def cals(layout_csv, tmp_path_factory):
    """Three distinct synthetic cals X, Y, Z covering the layout's active antennas."""
    ctx = build_context(_spec(layout_csv))
    arr = ctx.array_config
    ant_ids = [int(arr.antenna_ids[i]) for i in arr.active_indices]
    d = tmp_path_factory.mktemp("cals")
    return {k: _write_cal(d / f"cal_{k}.h5", ant_ids, seed)
            for k, seed in (("X", 1), ("Y", 2), ("Z", 3))}


def _reference_snapshot(spec, unix_time):
    """The pre-override assemble_snapshot body: one cal over all beams."""
    ctx = build_context(spec)
    pointings, zero_mask = build_pointings(spec, unix_time, positions_enu=ctx.active_positions)
    w = generate_combined_weights(
        pointings, ctx.array_config, cal_weights=ctx.cal_weights,
        freq_config=ctx.freq_config, freq_order="descending",
    ).to_int8(scale_factor=QUANT_SCALE_FACTOR)
    if zero_mask.any():
        w.weights_int8[:, :, :, zero_mask, :] = 0
    return w.weights_int8


def _beams(w, idx):
    return w[:, :, :, idx, :]


# ── no overrides: unchanged ─────────────────────────────────────────────────

@pytest.mark.parametrize("fill_mode", ["grid", "zero"])
def test_no_override_bit_identical_to_single_cal_path(layout_csv, cals, fill_mode):
    spec = _spec(layout_csv, calibration=cals["X"], fill_mode=fill_mode)
    assert spec.calibration_overrides == {}
    snap = assemble_snapshot(spec, T0)
    assert snap.beam_calibration == {}
    assert np.array_equal(snap.weights.weights_int8, _reference_snapshot(spec, T0))


# ── overrides: spliced beams equal single-cal builds ────────────────────────

def test_override_beams_match_single_cal_snapshots(layout_csv, cals):
    over = {0: cals["Y"], 2: cals["Y"], 3: cals["Z"]}
    snap = assemble_snapshot(_spec(layout_csv, calibration=cals["X"], overrides=over), T0)
    ref = {k: assemble_snapshot(_spec(layout_csv, calibration=cals[k]), T0).weights.weights_int8
           for k in ("X", "Y", "Z")}
    w = snap.weights.weights_int8

    assert np.array_equal(_beams(w, [0, 2]), _beams(ref["Y"], [0, 2]))
    assert np.array_equal(_beams(w, [3]), _beams(ref["Z"], [3]))
    assert np.array_equal(_beams(w, OTHERS_X), _beams(ref["X"], OTHERS_X))
    # the override did change those beams (cals differ)
    for i in (0, 2, 3):
        assert not np.array_equal(_beams(w, [i]), _beams(ref["X"], [i]))
    assert snap.beam_calibration == {0: cals["Y"], 2: cals["Y"], 3: cals["Z"]}


def test_override_without_global_cal(layout_csv, cals):
    snap = assemble_snapshot(_spec(layout_csv, overrides={1: cals["Y"]}), T0)
    geo = assemble_snapshot(_spec(layout_csv), T0).weights.weights_int8
    cal_y = assemble_snapshot(_spec(layout_csv, calibration=cals["Y"]), T0).weights.weights_int8
    w = snap.weights.weights_int8
    assert np.array_equal(_beams(w, [1]), _beams(cal_y, [1]))
    others = [i for i in range(N_BEAMS) if i != 1]
    assert np.array_equal(_beams(w, others), _beams(geo, others))


def test_override_with_zero_fill_keeps_fill_zero(layout_csv, cals):
    snap = assemble_snapshot(
        _spec(layout_csv, calibration=cals["X"], overrides={0: cals["Y"]}, fill_mode="zero"), T0)
    assert np.all(snap.weights.weights_int8[:, :, :, snap.zero_mask, :] == 0)
    assert np.any(_beams(snap.weights.weights_int8, [0]) != 0)


def test_context_loads_each_cal_once(layout_csv, cals, monkeypatch):
    calls = []
    real = snap_weights.load_calibration_weights
    monkeypatch.setattr(snap_weights, "load_calibration_weights",
                        lambda p: calls.append(p) or real(p))
    spec = _spec(layout_csv, calibration=cals["X"],
                 overrides={0: cals["Y"], 2: cals["Y"], 3: cals["Z"]})
    ctx = build_context(spec)
    assert sorted(calls) == sorted([cals["X"], cals["Y"], cals["Z"]])
    assemble_snapshot(ctx, T0)
    assemble_snapshot(ctx, T0 + 300)
    assert len(calls) == 3          # reused across steps, not reloaded


@pytest.fixture
def dual_pol_layout(tmp_path):
    path = tmp_path / "layout.csv"
    path.write_text(
        "antenna_id,snap_id,adc,packet_index,x_m,y_m,z_m,pol,cb_ant,functional,include_in_beamforming\n"
        "1,0,0,0,0,0,0,0,0,1,1\n"
        "1,0,1,1,0,0,0,1,0,1,1\n"
        "2,0,2,2,1,0,0,0,1,1,1\n"
        "3,0,3,3,0,1,0,1,1,1,1\n"
    )
    return str(path)


@pytest.fixture
def dual_pol_cals(tmp_path):
    templates = {}
    for name, phasors in (("base", (1j, -1j)), ("override", (-1, 1))):
        templates[name] = str(tmp_path / f"{name}_pol{{pol}}.h5")
        for pol, phasor in enumerate(phasors):
            _write_cal(templates[name].format(pol=pol), [1, 2 + pol], seed=pol, phasor=phasor)
    return templates


def test_dual_pol_cal_phase_in_base_and_override_beams(dual_pol_layout, dual_pol_cals):
    zenith = {"stationary": {"alt_deg": 90, "az_deg": 0}}
    spec = TrackingSpec.from_dict({
        "layout_csv": dual_pol_layout,
        "calibration": dual_pol_cals["base"],
        "n_beams": 2,
        "beams": [zenith, {**zenith, "calibration": dual_pol_cals["override"]}],
    })
    weights = assemble_snapshot(spec, T0).weights
    for pol, expected in enumerate(((1j, -1), (-1j, 1))):
        actual = weights.to_complex64(pol)[:, :2, :]
        for beam, phasor in enumerate(expected):
            assert np.all(actual[beam] == phasor)


@pytest.mark.parametrize("per_beam", [False, True])
def test_dual_pol_requires_template_and_both_files(dual_pol_layout, tmp_path, per_beam):
    single = _write_cal(tmp_path / "cal_pol0.h5", [1, 2], seed=0)

    def spec(path):
        kwargs = {"overrides": {0: path}} if per_beam else {"calibration": path}
        return _spec(dual_pol_layout, **kwargs)

    with pytest.raises(SpecError, match=r"cal_<tag>_pol\{pol\}\.h5"):
        spec(single)
    with pytest.raises(SpecError, match=r"cal_pol1\.h5 \(pol 1\)"):
        spec(str(tmp_path / "cal_pol{pol}.h5"))


@pytest.mark.parametrize("per_beam", [False, True])
def test_dual_pol_coverage_error_names_pol(dual_pol_layout, dual_pol_cals, per_beam):
    template = dual_pol_cals["base"]
    _write_cal(template.format(pol=1), [1], seed=1)
    kwargs = {"overrides": {0: template}} if per_beam else {"calibration": template}
    with pytest.raises(SpecError, match=r"missing antenna IDs \[3\] for pol 1"):
        build_context(_spec(dual_pol_layout, **kwargs))


def test_saved_snapshot_records_dual_pol_cal_paths(dual_pol_layout, dual_pol_cals, tmp_path):
    base, override = dual_pol_cals["base"], dual_pol_cals["override"]
    path = _run_saved(dual_pol_layout, tmp_path, calibration=base, overrides={0: override})
    base_paths = {str(pol): base.format(pol=pol) for pol in (0, 1)}
    override_paths = {str(pol): override.format(pol=pol) for pol in (0, 1)}
    with h5py.File(path, "r") as f:
        assert json.loads(f.attrs["calibration"]) == base_paths
        assert json.loads(f.attrs["beam_calibration_overrides"]) == {"0": override_paths}
        setup = json.loads(f.attrs["beam_setup"])
    assert setup["beams"][0]["calibration"] == override_paths
    assert setup["beams"][1]["calibration"] == base_paths
    assert setup["fill"]["calibration"] == base_paths


# ── spec validation ─────────────────────────────────────────────────────────

def test_override_missing_path_errors(layout_csv, tmp_path):
    missing = str(tmp_path / "no_such_cal.h5")
    with pytest.raises(SpecError, match="calibration file not found"):
        _spec(layout_csv, overrides={0: missing})
    with pytest.raises(SpecError, match="calibration file not found"):
        _spec(layout_csv, overrides={1: missing})     # stationary beam too


def test_override_non_string_errors(layout_csv):
    with pytest.raises(SpecError, match="calibration must be a file path string"):
        _spec(layout_csv, overrides={0: 5})


def test_calibration_overrides_grouping(layout_csv, cals):
    spec = _spec(layout_csv, overrides={0: cals["Y"], 2: cals["Y"], 3: cals["Z"]})
    assert spec.calibration_overrides == {cals["Y"]: [0, 2], cals["Z"]: [3]}
    assert spec.beams[1].calibration is None


# ── scheduler metadata ──────────────────────────────────────────────────────

def _run_saved(layout_csv, tmp_path, **kw):
    d = _spec_dict(layout_csv, **kw)
    d.update(start_utc="2026-05-28-10:00:00", duration_sec=0,
             output={"upload": False, "save_dir": str(tmp_path)})
    spec = TrackingSpec.from_dict(d, resolve_sources=False)
    run_schedule(spec, dry_run=False, once=True, sleep=False, log=lambda _: None)
    files = sorted(tmp_path.glob("track_*.h5"))
    assert len(files) == 1
    return files[0]


def test_saved_snapshot_records_beam_calibration(layout_csv, cals, tmp_path):
    path = _run_saved(layout_csv, tmp_path, calibration=cals["X"],
                      overrides={0: cals["Y"], 3: cals["Z"]})
    with h5py.File(path, "r") as f:
        assert f.attrs["calibration"] == cals["X"]
        assert json.loads(f.attrs["beam_calibration_overrides"]) == {
            "0": cals["Y"], "3": cals["Z"]}


def test_saved_snapshot_without_overrides_records_top_level_setup(layout_csv, cals, tmp_path):
    path = _run_saved(layout_csv, tmp_path, calibration=cals["X"])
    n_act = len(_active_ids(layout_csv))
    with h5py.File(path, "r") as f:
        assert f.attrs["calibration"] == cals["X"]
        assert json.loads(f.attrs["inactive_antennas"]) == []
        assert json.loads(f.attrs["beam_calibration_overrides"]) == {}
        assert json.loads(f.attrs["beam_inactive_antennas"]) == {}
        setup = json.loads(f.attrs["beam_setup"])
    assert [b["index"] for b in setup["beams"]] == [0, 1, 2, 3]
    assert all(b["calibration"] == cals["X"] and b["calibration_source"] == "top-level"
               and b["inactive_antennas"] == [] and b["n_active"] == n_act
               for b in setup["beams"])
    assert setup["fill"] == {"n_fill": N_BEAMS - 4, "mode": "grid", "path": None,
                             "calibration": cals["X"], "inactive_antennas": [], "n_active": n_act}


def test_beam_setup_attr_for_override_spec(layout_csv, cals, tmp_path):
    act = _active_ids(layout_csv)
    path = _run_saved(layout_csv, tmp_path, calibration=cals["X"], global_inactive=[act[0]],
                      overrides={0: cals["Y"]}, inactive={2: act[1:3]})
    with h5py.File(path, "r") as f:
        setup = json.loads(f.attrs["beam_setup"])
    by_idx = {b["index"]: b for b in setup["beams"]}
    assert by_idx[0] == {"index": 0, "name": "B0329", "kind": "track", "calibration": cals["Y"],
                         "calibration_source": "own", "inactive_antennas": [act[0]],
                         "n_active": len(act) - 1}
    assert by_idx[2] == {"index": 2, "name": "crab", "kind": "track", "calibration": cals["X"],
                         "calibration_source": "top-level",
                         "inactive_antennas": sorted([act[0], *act[1:3]]), "n_active": len(act) - 3}
    assert by_idx[1]["kind"] == "stationary" and by_idx[1]["n_active"] == len(act) - 1
    assert setup["fill"]["inactive_antennas"] == [act[0]]
    assert setup["fill"]["n_active"] == len(act) - 1


def test_start_log_has_one_line_per_beam_and_fill(layout_csv, cals):
    act = _active_ids(layout_csv)
    d = _spec_dict(layout_csv, calibration=cals["X"], overrides={0: cals["Y"]},
                   inactive={2: act[:2]})
    d.update(start_utc="2026-05-28-10:00:00", duration_sec=0)
    lines = []
    run_schedule(TrackingSpec.from_dict(d, resolve_sources=False), dry_run=False, once=True,
                 sleep=False, log=lines.append)
    n = len(act)
    assert lines[:5] == [
        f"[scheduler] beam 0 'B0329' (track): calibration {cals['Y']} (own), inactive [], "
        f"{n} active antennas",
        f"[scheduler] beam 1 'stat' (stationary): calibration {cals['X']} (top-level), "
        f"inactive [], {n} active antennas",
        f"[scheduler] beam 2 'crab' (track): calibration {cals['X']} (top-level), "
        f"inactive {sorted(act[:2])}, {n - 2} active antennas",
        f"[scheduler] beam 3 'stat2' (stationary): calibration {cals['X']} (top-level), "
        f"inactive [], {n} active antennas",
        f"[scheduler] fill: {N_BEAMS - 4} beam(s) (grid): calibration {cals['X']} (top-level), "
        f"inactive [], {n} active antennas",
    ]


def test_start_log_geometry_only(layout_csv):
    d = _spec_dict(layout_csv)
    d.update(start_utc="2026-05-28-10:00:00", duration_sec=0)
    lines = []
    run_schedule(TrackingSpec.from_dict(d, resolve_sources=False), dry_run=False, once=True,
                 sleep=False, log=lines.append)
    assert "calibration none (geometry only), inactive []" in lines[0]
    assert "(grid): calibration none (geometry only)" in lines[4]


# ── per-beam inactive antennas ──────────────────────────────────────────────

def test_inactive_override_zeroes_excluded_and_keeps_shared_slots(layout_csv, cals):
    act = _active_ids(layout_csv)
    drop = act[:3]
    snap = assemble_snapshot(_spec(layout_csv, calibration=cals["X"], inactive={0: drop}), T0)
    ref = assemble_snapshot(_spec(layout_csv, calibration=cals["X"]), T0).weights.weights_int8
    w = snap.weights.weights_int8
    excl = _cb_slots(layout_csv, drop)
    keep = _cb_slots(layout_csv, act[3:])
    assert len(excl) == 3 and len(keep) == len(act) - 3
    assert np.all(w[:, :, :, 0, excl] == 0)
    assert np.any(ref[:, :, :, 0, excl] != 0)                      # they were live before
    assert np.array_equal(w[:, :, :, 0, keep], ref[:, :, :, 0, keep])
    assert np.array_equal(w[:, :, :, 1:, :], ref[:, :, :, 1:, :])  # other beams untouched
    assert snap.beam_inactive == {0: sorted(drop)}
    assert snap.beam_calibration == {}


def test_inactive_and_cal_overrides_combined(layout_csv, cals):
    act = _active_ids(layout_csv)
    drop = act[-4:]
    spec = _spec(layout_csv, calibration=cals["X"], global_inactive=[act[0]],
                 overrides={0: cals["Y"], 2: cals["Y"]}, inactive={0: drop, 3: drop})
    base = (act[0],)
    full = tuple(sorted({act[0], *drop}))
    assert spec.beam_overrides == {(cals["Y"], full): [0], (cals["Y"], base): [2],
                                   (None, full): [3]}
    snap = assemble_snapshot(spec, T0)
    ref = {k: assemble_snapshot(_spec(layout_csv, calibration=cals[k], global_inactive=[act[0]]),
                                T0).weights.weights_int8 for k in ("X", "Y")}
    w = snap.weights.weights_int8
    excl = _cb_slots(layout_csv, full)
    keep = _cb_slots(layout_csv, [a for a in act if a not in full])
    assert np.all(w[:, :, :, 0, excl] == 0) and np.all(w[:, :, :, 3, excl] == 0)
    assert np.array_equal(w[:, :, :, 0, keep], ref["Y"][:, :, :, 0, keep])
    assert np.array_equal(w[:, :, :, 3, keep], ref["X"][:, :, :, 3, keep])
    assert np.array_equal(w[:, :, :, 2, :], ref["Y"][:, :, :, 2, :])
    assert np.array_equal(w[:, :, :, OTHERS_X, :], ref["X"][:, :, :, OTHERS_X, :])
    assert snap.beam_inactive == {0: list(full), 3: list(full)}
    assert snap.beam_calibration == {0: cals["Y"], 2: cals["Y"]}


def test_inactive_within_global_set_is_not_an_override(layout_csv, cals):
    act = _active_ids(layout_csv)
    spec = _spec(layout_csv, calibration=cals["X"], global_inactive=[act[0]], inactive={1: [act[0]]})
    assert spec.beam_overrides == {}
    snap = assemble_snapshot(spec, T0)
    assert snap.beam_inactive == {}
    assert np.array_equal(snap.weights.weights_int8, _reference_snapshot(spec, T0))


def test_cal_needs_only_the_beams_active_antennas(layout_csv, cals, tmp_path):
    act = _active_ids(layout_csv)
    small = _write_cal(tmp_path / "cal_small.h5", act[2:], seed=7)   # lacks act[0], act[1]
    snap = assemble_snapshot(
        _spec(layout_csv, calibration=cals["X"], overrides={0: small}, inactive={0: act[:2]}), T0)
    keep = _cb_slots(layout_csv, act[2:])
    assert np.any(snap.weights.weights_int8[:, :, :, 0, keep] != 0)
    # the same cal on a beam that still has act[0], act[1] active fails at setup
    with pytest.raises(SpecError) as e:
        build_context(_spec(layout_csv, calibration=cals["X"], overrides={0: small}))
    msg = str(e.value)
    assert small in msg and "0 'B0329'" in msg and f"missing antenna IDs {sorted(act[:2])}" in msg
    assert "inactive_antennas" in msg


def test_top_level_cal_missing_active_antenna(layout_csv, tmp_path):
    act = _active_ids(layout_csv)
    small = _write_cal(tmp_path / "cal_small_top.h5", act[1:], seed=8)
    with pytest.raises(SpecError, match="top-level calibration") as e:
        build_context(_spec(layout_csv, calibration=small))
    assert f"missing antenna IDs {[act[0]]}" in str(e.value)
    # dropping the antenna globally makes the same cal valid
    build_context(_spec(layout_csv, calibration=small, global_inactive=[act[0]]))


def test_cal_with_duplicate_antenna_ids(layout_csv, tmp_path):
    act = _active_ids(layout_csv)
    dup = _write_cal(tmp_path / "cal_dup.h5", act + [act[0]], seed=9)
    with pytest.raises(SpecError, match="duplicated antenna IDs"):
        build_context(_spec(layout_csv, calibration=dup))


def test_geometry_only_group_is_not_checked(layout_csv):
    act = _active_ids(layout_csv)
    build_context(_spec(layout_csv, inactive={0: act[:2]}))


def test_inactive_validation_errors(layout_csv):
    act = _active_ids(layout_csv)
    with pytest.raises(SpecError, match="not in the layout"):
        _spec(layout_csv, inactive={0: [9999]})
    with pytest.raises(SpecError, match="leave no active antenna"):
        _spec(layout_csv, inactive={1: act})
    with pytest.raises(SpecError, match="leave no active antenna"):
        _spec(layout_csv, global_inactive=act[:1], inactive={1: act[1:]})
    with pytest.raises(SpecError, match="must be a list of int"):
        _spec(layout_csv, inactive={0: "38"})
    with pytest.raises(SpecError, match="must be a list of int"):
        _spec(layout_csv, inactive={0: [True]})


def test_saved_snapshot_records_beam_inactive(layout_csv, cals, tmp_path):
    act = _active_ids(layout_csv)
    path = _run_saved(layout_csv, tmp_path, calibration=cals["X"], inactive={2: act[:2]})
    with h5py.File(path, "r") as f:
        assert json.loads(f.attrs["beam_inactive_antennas"]) == {"2": sorted(act[:2])}
        assert json.loads(f.attrs["beam_calibration_overrides"]) == {}
        assert json.loads(f.attrs["inactive_antennas"]) == []


# ── spec validation: labels, indices, calibration paths, inactive IDs ───────

def test_calibration_directory_is_not_a_file(layout_csv, tmp_path):
    with pytest.raises(SpecError, match="calibration file not found"):
        _spec(layout_csv, overrides={0: str(tmp_path)})
    with pytest.raises(SpecError, match="calibration file not found"):
        _spec(layout_csv, calibration=str(tmp_path))


def test_error_names_the_beam(layout_csv):
    d = _spec_dict(layout_csv)
    d["beams"][1]["index"] = -1
    with pytest.raises(SpecError, match=r"beam 'stat' \(beams\[1\]\): index must be"):
        TrackingSpec.from_dict(d, resolve_sources=False)
    d = _spec_dict(layout_csv)
    d["beams"][2]["name"] = ""
    d["beams"][2]["index"] = True
    with pytest.raises(SpecError, match=r"beam beams\[2\]: index must be"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_bool_index_rejected(layout_csv):
    d = _spec_dict(layout_csv)
    d["beams"][0]["index"] = True
    with pytest.raises(SpecError, match="index must be a non-negative integer"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_index_out_of_range_names_beam(layout_csv, cals):
    d = _spec_dict(layout_csv, overrides={0: cals["Y"]})
    d["beams"][0]["index"] = 20
    with pytest.raises(SpecError, match=r"beam 'B0329' \(beams\[0\]\): index 20 out of range "
                                        r"0-15 \(n_beams=16\)"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_duplicate_index_names_both_beams(layout_csv):
    d = _spec_dict(layout_csv)
    d["beams"][2]["index"] = 0
    with pytest.raises(SpecError, match="duplicate") as e:
        TrackingSpec.from_dict(d, resolve_sources=False)
    assert "'B0329' (beams[0])" in str(e.value) and "'crab' (beams[2])" in str(e.value)


def test_unknown_inactive_lists_layout_antennas(layout_csv):
    with pytest.raises(SpecError, match=r"not in the layout .*\(layout antennas: \[") as e:
        _spec(layout_csv, inactive={0: [9999]})
    assert "beam 'B0329' (beams[0])" in str(e.value)
    with pytest.raises(SpecError, match=r"not in the layout .*\(layout antennas: \["):
        _spec(layout_csv, global_inactive=[9999])


def test_top_level_inactive_validation(layout_csv):
    act = _active_ids(layout_csv)
    with pytest.raises(SpecError, match="must be a list of int"):
        _spec(layout_csv, global_inactive=[True])
    with pytest.raises(SpecError, match="must be a list of int"):
        _spec(layout_csv, global_inactive="38")
    with pytest.raises(SpecError, match="leave no active antenna"):
        _spec(layout_csv, global_inactive=act)


def test_layout_read_for_inactive_lists_and_calibration(layout_csv, cals, monkeypatch):
    calls = []
    real = snapmod.array_config_for
    monkeypatch.setattr(snapmod, "array_config_for", lambda *a: calls.append(a) or real(*a))
    _spec(layout_csv)
    assert calls == []
    act = _active_ids(layout_csv)
    calls.clear()
    _spec(layout_csv, global_inactive=[act[0]], inactive={0: [act[1]], 1: [act[2]]})
    assert len(calls) == 1
    calls.clear()
    _spec(layout_csv, calibration=cals["X"], overrides={0: cals["Y"]})
    assert len(calls) == 1


# ── cli ─────────────────────────────────────────────────────────────────────

def test_cli_reports_spec_error_from_run_schedule(layout_csv, tmp_path, monkeypatch, capsys):
    from casm_beam_scheduler import cli

    def boom(spec, **kw):
        raise SpecError("calibration X has missing antenna IDs [1]")

    monkeypatch.setattr(cli, "run_schedule", boom)
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(_spec_dict(layout_csv)))
    assert cli.main([str(spec_path), "--once", "--no-sleep"]) == 2
    assert "ERROR: calibration X has missing antenna IDs [1]" in capsys.readouterr().err
