"""
Determinism, HDF5 round-trip, and fill=from_weights tests.

Covers:
  - Identical int8 bytes for same spec + time (two calls)
  - HDF5 save -> load -> arrays equal
  - Zeroed beams stay zero after round-trip
  - Pointing values survive round-trip
  - fill=from_weights: fill beams match the source file's pointings
"""

import os
import tempfile

import numpy as np
import pytest

pytest.importorskip("bf_weights_generator")

from casm_beam_scheduler.spec import TrackingSpec
from casm_beam_scheduler.snapshot import assemble_snapshot, build_context
from bf_weights_generator.io import save_int8_weights_hdf5, load_int8_weights_hdf5

T0 = 1780000000.0


def _spec(layout_csv, *, n_beams=16, fill_mode="zero", fill_extra=None, beams=None):
    if beams is None:
        beams = [
            {"track": {"ra_deg": 53.247, "dec_deg": 54.579},
             "name": "B0329", "index": 0},
        ]
    fill = {"mode": fill_mode, "spacing_deg": 8, "elliptical": False}
    if fill_extra:
        fill.update(fill_extra)
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "scale": 32,
        "n_beams": n_beams,
        "beams": beams,
        "fill": fill,
        "output": {"upload": False},
    }
    return TrackingSpec.from_dict(d, resolve_sources=False)


# ── determinism ───────────────────────────────────────────────────────────────

def test_same_spec_and_time_produces_identical_int8(layout_csv):
    ctx = build_context(_spec(layout_csv))
    s1 = assemble_snapshot(ctx, T0)
    s2 = assemble_snapshot(ctx, T0)
    assert np.array_equal(s1.weights.weights_int8, s2.weights.weights_int8)


def test_different_context_same_spec_and_time_produces_identical_int8(layout_csv):
    spec = _spec(layout_csv)
    ctx1 = build_context(spec)
    ctx2 = build_context(spec)
    s1 = assemble_snapshot(ctx1, T0)
    s2 = assemble_snapshot(ctx2, T0)
    assert np.array_equal(s1.weights.weights_int8, s2.weights.weights_int8)


def test_different_time_produces_different_weights_for_tracking_beam(layout_csv):
    ctx = build_context(_spec(layout_csv))
    s1 = assemble_snapshot(ctx, T0)
    s2 = assemble_snapshot(ctx, T0 + 1800)  # 30 min later, source moves
    # At least one tracked beam must differ
    assert not np.array_equal(
        s1.weights.weights_int8[:, :, :, 0, :],
        s2.weights.weights_int8[:, :, :, 0, :],
    )


# ── HDF5 round-trip ───────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def saved_snapshot(layout_csv, tmp_path_factory):
    spec = _spec(layout_csv, n_beams=16, fill_mode="zero")
    snap = assemble_snapshot(spec, T0)
    path = tmp_path_factory.mktemp("rt") / "snap.h5"
    save_int8_weights_hdf5(snap.weights, str(path), overwrite=True)
    loaded = load_int8_weights_hdf5(str(path))
    return snap, loaded


def test_round_trip_weights_arrays_equal(saved_snapshot):
    snap, loaded = saved_snapshot
    assert np.array_equal(snap.weights.weights_int8, loaded.weights_int8)


def test_round_trip_dtype_preserved(saved_snapshot):
    snap, loaded = saved_snapshot
    assert loaded.weights_int8.dtype == np.int8


def test_round_trip_shape_preserved(saved_snapshot):
    snap, loaded = saved_snapshot
    assert loaded.weights_int8.shape == snap.weights.weights_int8.shape


def test_round_trip_zeroed_beams_stay_zero(saved_snapshot):
    snap, loaded = saved_snapshot
    assert snap.zero_mask.sum() > 0, "fixture has no zeroed beams"
    assert np.all(loaded.weights_int8[:, :, :, snap.zero_mask, :] == 0)


def test_round_trip_nonzero_beam_survives(saved_snapshot):
    snap, loaded = saved_snapshot
    # Beam 0 (tracking) must have nonzero weights before and after
    assert np.any(snap.weights.weights_int8[:, :, :, 0, :] != 0)
    assert np.any(loaded.weights_int8[:, :, :, 0, :] != 0)


def test_round_trip_pointing_alt_preserved(saved_snapshot):
    snap, loaded = saved_snapshot
    orig_alt = snap.pointings[0].alt_deg
    assert loaded.pointings[0].alt_deg == pytest.approx(orig_alt, abs=1e-6)


def test_round_trip_pointing_az_preserved(saved_snapshot):
    snap, loaded = saved_snapshot
    orig_az = snap.pointings[0].az_deg
    assert loaded.pointings[0].az_deg == pytest.approx(orig_az, abs=1e-6)


def test_round_trip_n_beams_preserved(saved_snapshot):
    snap, loaded = saved_snapshot
    assert len(loaded.pointings) == snap.weights.n_beams


# ── fill=from_weights ─────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def survey_weights_file(layout_csv, tmp_path_factory):
    """Build and save a survey (grid-fill, no tracking beams) snapshot."""
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "scale": 32,
        "n_beams": 16,
        "beams": [],
        "fill": {"mode": "grid", "spacing_deg": 12, "elliptical": False,
                 "alt_min_deg": 30, "alt_max_deg": 90},
        "output": {"upload": False},
    }
    spec = TrackingSpec.from_dict(d, resolve_sources=False)
    snap = assemble_snapshot(spec, T0)
    path = tmp_path_factory.mktemp("survey") / "survey.h5"
    save_int8_weights_hdf5(snap.weights, str(path), overwrite=True)
    return str(path), snap


def test_from_weights_fill_matching_alt(layout_csv, survey_weights_file):
    """Fill beams drawn from a weights file must reproduce the file's alt values."""
    import h5py
    survey_path, _ = survey_weights_file

    with h5py.File(survey_path, "r") as f:
        survey_alts = f["pointings/alt_deg"][:]

    spec = _spec(
        layout_csv, n_beams=16,
        fill_mode="from_weights",
        fill_extra={"path": survey_path},
    )
    snap = assemble_snapshot(spec, T0)

    # Index-preserving: free slot s gets the survey file's pointing for slot s
    # (beam 0 is the tracker). This keeps untouched beams bit-faithful.
    for slot in range(1, 16):
        assert snap.pointings[slot].alt_deg == pytest.approx(
            survey_alts[slot], abs=1e-6
        ), f"slot {slot} alt mismatch vs survey[{slot}]"


def test_from_weights_fill_matching_az(layout_csv, survey_weights_file):
    """Fill beams must reproduce the file's az values."""
    import h5py
    survey_path, _ = survey_weights_file

    with h5py.File(survey_path, "r") as f:
        survey_azs = f["pointings/az_deg"][:]

    spec = _spec(
        layout_csv, n_beams=16,
        fill_mode="from_weights",
        fill_extra={"path": survey_path},
    )
    snap = assemble_snapshot(spec, T0)

    for slot in range(1, 16):
        assert snap.pointings[slot].az_deg == pytest.approx(
            survey_azs[slot], abs=1e-6
        ), f"slot {slot} az mismatch vs survey[{slot}]"


def test_from_weights_fill_tracking_beam_not_overridden(layout_csv, survey_weights_file):
    """The tracking beam (index 0) must point at the source, not at survey beam 0."""
    from casm_beam_scheduler.sources import radec_to_altaz
    survey_path, _ = survey_weights_file

    spec = _spec(
        layout_csv, n_beams=16,
        fill_mode="from_weights",
        fill_extra={"path": survey_path},
    )
    snap = assemble_snapshot(spec, T0)

    expected_alt, expected_az = radec_to_altaz(53.247, 54.579, T0)
    assert snap.pointings[0].alt_deg == pytest.approx(expected_alt, abs=1e-6)
    assert snap.pointings[0].az_deg == pytest.approx(expected_az, abs=1e-6)


def test_from_weights_fill_too_few_beams_raises(layout_csv, tmp_path):
    """from_weights fill must raise if the source file has fewer beams than needed."""
    # Build a 4-beam file; try to use it as fill for 16 beams (needs 15 fill slots)
    d_small = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "scale": 32,
        "n_beams": 4,
        "beams": [],
        "fill": {"mode": "zero"},
        "output": {"upload": False},
    }
    spec_small = TrackingSpec.from_dict(d_small, resolve_sources=False)
    snap_small = assemble_snapshot(spec_small, T0)
    small_path = str(tmp_path / "small.h5")
    save_int8_weights_hdf5(snap_small.weights, small_path, overwrite=True)

    spec_big = _spec(
        layout_csv, n_beams=16,
        fill_mode="from_weights",
        fill_extra={"path": small_path},
    )
    with pytest.raises((ValueError, RuntimeError)):
        assemble_snapshot(spec_big, T0)


def _edited_copy(src, dst, edit):
    """Copy an HDF5 weights file and apply ``edit(h5py.File)`` to the copy."""
    import shutil
    import h5py
    shutil.copy(src, dst)
    with h5py.File(dst, "r+") as f:
        edit(f)
    return str(dst)


def test_from_weights_fill_copies_int8_values(layout_csv, survey_weights_file, tmp_path):
    """Fill slots carry the file's int8 values as stored, not values rebuilt from pointings."""
    import h5py
    survey_path, _ = survey_weights_file

    def nudge(f):
        w = f["weights_int8"][:]
        w[1, 7, 0, 5, 3] += 1  # a value no rebuild from the pointings would give
        f["weights_int8"][...] = w

    path = _edited_copy(survey_path, tmp_path / "nudged.h5", nudge)
    with h5py.File(path, "r") as f:
        stored = f["weights_int8"][:]

    spec = _spec(layout_csv, n_beams=16, fill_mode="from_weights",
                 fill_extra={"path": path})
    w = assemble_snapshot(spec, T0).weights.weights_int8

    np.testing.assert_array_equal(w[:, :, :, 1:, :], stored[:, :, :, 1:, :])
    assert not np.array_equal(w[:, :, :, 0, :], stored[:, :, :, 0, :])  # beam 0 tracks B0329


def test_restore_snapshot_matches_fill_file(layout_csv, survey_weights_file):
    """The exit-restore snapshot equals the fill file byte for byte."""
    import h5py
    from casm_beam_scheduler.scheduler import _survey_only_spec
    survey_path, _ = survey_weights_file

    spec = _spec(layout_csv, n_beams=16, fill_mode="from_weights",
                 fill_extra={"path": survey_path})
    restore = assemble_snapshot(_survey_only_spec(spec), T0 + 3600.0)
    with h5py.File(survey_path, "r") as f:
        stored = f["weights_int8"][:]
    assert restore.weights.weights_int8.tobytes() == stored.tobytes()


def test_from_weights_fill_other_channels_refused(layout_csv, survey_weights_file, tmp_path):
    """A fill file built for other channels is refused at setup."""
    from casm_beam_scheduler.spec import SpecError
    survey_path, _ = survey_weights_file

    def shift(f):
        f["frequencies_hz"][...] = f["frequencies_hz"][:] + 1e6

    path = _edited_copy(survey_path, tmp_path / "shifted.h5", shift)
    spec = _spec(layout_csv, n_beams=16, fill_mode="from_weights",
                 fill_extra={"path": path})
    with pytest.raises(SpecError, match="channels"):
        build_context(spec)
