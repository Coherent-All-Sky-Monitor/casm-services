"""Tests for scheduler.py: schedule_times timing math and run_schedule behavior."""

import math
import threading
import tempfile
import json
import os

import numpy as np
import pytest

pytest.importorskip("bf_weights_generator")

from casm_beam_scheduler.scheduler import (
    schedule_times,
    run_schedule,
    _survey_only_spec,
)
from casm_beam_scheduler.spec import TrackingSpec
from casm_beam_scheduler.sources import parse_utc, format_utc
from casm_beam_scheduler.snapshot import assemble_snapshot

START_UTC = "2026-05-28-10:00:00"
T0 = parse_utc(START_UTC)


def _spec(layout_csv, *, cadence=60, duration=120, fill_mode="zero",
          n_beams=8, beams=None):
    if beams is None:
        beams = [
            {"track": {"ra_deg": 53.247, "dec_deg": 54.579},
             "name": "B0329", "index": 0},
        ]
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "scale": 32,
        "cadence_sec": cadence,
        "duration_sec": duration,
        "lookahead_sec": 5,
        "n_beams": n_beams,
        "start_utc": START_UTC,
        "beams": beams,
        "fill": {"mode": fill_mode, "spacing_deg": 8, "elliptical": False},
        "output": {"upload": False},
    }
    return TrackingSpec.from_dict(d, resolve_sources=False)


# ── schedule_times: step count ───────────────────────────────────────────────

def test_schedule_times_zero_duration_emits_one_step(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=0)
    steps = schedule_times(spec)
    assert len(steps) == 1


def test_schedule_times_duration_equals_cadence(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=60)
    steps = schedule_times(spec)
    assert len(steps) == 2


def test_schedule_times_formula(layout_csv):
    cadence = 60
    duration = 180
    spec = _spec(layout_csv, cadence=cadence, duration=duration)
    expected = max(1, int(math.ceil(duration / cadence)) + 1)
    steps = schedule_times(spec)
    assert len(steps) == expected


def test_schedule_times_step_indices_are_contiguous(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=240)
    steps = schedule_times(spec)
    assert [s.k for s in steps] == list(range(len(steps)))


# ── schedule_times: timing math ──────────────────────────────────────────────

def test_schedule_times_apply_equals_upload_plus_lookahead(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=120)
    steps = schedule_times(spec)
    for s in steps:
        assert s.apply_time == pytest.approx(s.upload_wall + spec.lookahead_sec, abs=1e-9)


def test_schedule_times_point_equals_apply_plus_half_cadence(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=120)
    steps = schedule_times(spec)
    for s in steps:
        assert s.point_time == pytest.approx(
            s.apply_time + spec.cadence_sec / 2.0, abs=1e-9
        )


def test_schedule_times_upload_walls_are_cadence_apart(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=120)
    steps = schedule_times(spec)
    for prev, nxt in zip(steps, steps[1:]):
        assert nxt.upload_wall == pytest.approx(
            prev.upload_wall + spec.cadence_sec, abs=1e-9
        )


def test_schedule_times_first_upload_wall_equals_start(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=120)
    steps = schedule_times(spec)
    assert steps[0].upload_wall == pytest.approx(parse_utc(spec.start_utc), abs=1e-9)


# ── run_schedule: snapshot count ─────────────────────────────────────────────

def test_run_schedule_emits_correct_count(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=120)
    import math
    expected = max(1, int(math.ceil(spec.duration_sec / spec.cadence_sec)) + 1)
    n = run_schedule(spec, dry_run=False, sleep=False, restore_on_exit=False, log=lambda _: None)
    assert n == expected


def test_run_schedule_once_emits_exactly_one(layout_csv):
    # --once must emit exactly one snapshot regardless of duration
    spec = _spec(layout_csv, cadence=60, duration=3600)
    n = run_schedule(spec, dry_run=False, once=True, sleep=False, restore_on_exit=False,
                     log=lambda _: None)
    assert n == 1


def test_run_schedule_dry_run_emits_correct_count(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=120)
    import math
    expected = max(1, int(math.ceil(spec.duration_sec / spec.cadence_sec)) + 1)
    n = run_schedule(spec, dry_run=True, sleep=False, restore_on_exit=False, log=lambda _: None)
    assert n == expected


# ── run_schedule: log content ─────────────────────────────────────────────────

def test_run_schedule_log_contains_utc_start_and_point(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=0)
    logs = []
    run_schedule(spec, dry_run=False, sleep=False, restore_on_exit=False, log=logs.append)
    step_logs = [l for l in logs if "UTC_START=" in l]
    assert len(step_logs) == 1
    assert "point=" in step_logs[0]


def test_run_schedule_no_tracking_beams_log_shows_none(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=0, beams=[])
    logs = []
    run_schedule(spec, dry_run=False, sleep=False, restore_on_exit=False, log=logs.append)
    step_logs = [l for l in logs if "UTC_START=" in l]
    assert "(none)" in step_logs[0]


def test_run_schedule_log_shows_tracking_beam_name(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=0)
    logs = []
    run_schedule(spec, dry_run=False, sleep=False, restore_on_exit=False, log=logs.append)
    step_logs = [l for l in logs if "UTC_START=" in l]
    assert "B0329@beam0" in step_logs[0]


# ── restore_on_exit behavior ─────────────────────────────────────────────────

def test_restore_not_triggered_when_upload_false(layout_csv):
    # restore_on_exit is gated on output.upload=True, so upload=False -> no restore
    spec = _spec(layout_csv, cadence=60, duration=0)
    assert not spec.output.upload
    logs = []
    run_schedule(spec, dry_run=False, sleep=False, restore_on_exit=True, log=logs.append)
    restore_logs = [l for l in logs if "restore" in l.lower()]
    assert len(restore_logs) == 0


def test_survey_only_spec_has_empty_beam_list(layout_csv):
    spec = _spec(layout_csv)
    restored = _survey_only_spec(spec)
    assert restored.beams == []
    assert restored.n_specified == 0
    assert restored.tracking_indices == []


def test_survey_only_spec_grid_fill_produces_nonzero_snapshot(layout_csv):
    spec = _spec(layout_csv, fill_mode="grid")
    restored = _survey_only_spec(spec)
    snap = assemble_snapshot(restored, T0)
    # grid fill never zeros weights
    assert not snap.zero_mask.any()
    assert np.any(snap.weights.weights_int8 != 0)


def test_survey_only_spec_zero_fill_overridden_to_grid(layout_csv):
    # SAFETY: restoring a zero-fill spec must NOT blank all beams. The survey-only
    # spec overrides 'zero' fill to grid so restore never uploads an all-zero set.
    spec = _spec(layout_csv, fill_mode="zero")
    restored = _survey_only_spec(spec)
    assert restored.fill.mode == "grid"
    snap = assemble_snapshot(restored, T0)
    assert not snap.zero_mask.any()
    assert np.any(snap.weights.weights_int8 != 0)


def test_survey_only_spec_preserves_nonzero_fill_settings(layout_csv):
    # grid fill is preserved as-is (mode and spacing)
    spec = _spec(layout_csv, fill_mode="grid")
    restored = _survey_only_spec(spec)
    assert restored.fill.mode == "grid"
    assert restored.fill.spacing_deg == spec.fill.spacing_deg


# ── signal-handler setup in non-main thread ──────────────────────────────────

def test_run_schedule_does_not_crash_in_non_main_thread(layout_csv):
    spec = _spec(layout_csv, cadence=60, duration=0)
    result = {"n": None, "exc": None}

    def _target():
        try:
            result["n"] = run_schedule(
                spec, dry_run=False, once=True, sleep=False,
                restore_on_exit=False, log=lambda _: None
            )
        except Exception as exc:
            result["exc"] = exc

    t = threading.Thread(target=_target)
    t.start()
    t.join(timeout=30)
    assert t.is_alive() is False, "thread did not finish within timeout"
    assert result["exc"] is None, f"exception in thread: {result['exc']}"
    assert result["n"] == 1
