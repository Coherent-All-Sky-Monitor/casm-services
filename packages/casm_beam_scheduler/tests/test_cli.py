"""Tests for cli.py: main() exit codes, --print-schedule, --once --dry-run."""

import json

import pytest

pytest.importorskip("bf_weights_generator")

from casm_beam_scheduler.cli import main


@pytest.fixture
def spec_file(tmp_path, layout_csv):
    """Write a minimal, safe spec to a temp file and return its path."""
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "scale": 32,
        "cadence_sec": 60,
        "duration_sec": 60,
        "lookahead_sec": 5,
        "n_beams": 8,
        "start_utc": "2026-05-28-00:00:00",
        "beams": [
            {"track": {"ra_deg": 53.247, "dec_deg": 54.579},
             "name": "B0329", "index": 0},
        ],
        "fill": {"mode": "zero"},
        "output": {"upload": False},
    }
    p = tmp_path / "spec.json"
    p.write_text(json.dumps(d))
    return str(p)


@pytest.fixture
def spec_file_grid(tmp_path, layout_csv):
    """Same but with grid fill."""
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "scale": 32,
        "cadence_sec": 60,
        "duration_sec": 60,
        "lookahead_sec": 5,
        "n_beams": 8,
        "start_utc": "2026-05-28-00:00:00",
        "beams": [
            {"track": {"ra_deg": 53.247, "dec_deg": 54.579},
             "name": "B0329", "index": 0},
        ],
        "fill": {"mode": "grid", "spacing_deg": 12, "elliptical": False},
        "output": {"upload": False},
    }
    p = tmp_path / "spec_grid.json"
    p.write_text(json.dumps(d))
    return str(p)


# ── bad spec path returns 2 ───────────────────────────────────────────────────

def test_missing_spec_file_returns_2(tmp_path):
    rc = main([str(tmp_path / "nonexistent.json")])
    assert rc == 2


def test_bad_layout_csv_returns_2(tmp_path):
    bad = {"layout_csv": "/nonexistent/layout.csv", "freq_config": "layout_64ant"}
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(bad))
    rc = main([str(p)])
    assert rc == 2


def test_invalid_json_returns_2(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{this is not valid json}")
    rc = main([str(p)])
    assert rc == 2


def test_missing_layout_csv_key_returns_2(tmp_path):
    p = tmp_path / "nokey.json"
    p.write_text(json.dumps({"beams": []}))
    rc = main([str(p)])
    assert rc == 2


# ── --print-schedule exits 0 ─────────────────────────────────────────────────

def test_print_schedule_exit_code_0(spec_file):
    rc = main([spec_file, "--print-schedule"])
    assert rc == 0


def test_print_schedule_grid_fill_exit_code_0(spec_file_grid):
    rc = main([spec_file_grid, "--print-schedule"])
    assert rc == 0


# ── --once --dry-run --no-sleep exits 0 ──────────────────────────────────────

def test_once_dry_run_no_sleep_exits_0(spec_file):
    rc = main([spec_file, "--once", "--dry-run", "--no-sleep", "--no-restore"])
    assert rc == 0


def test_once_no_sleep_exits_0(spec_file):
    rc = main([spec_file, "--once", "--no-sleep", "--no-restore"])
    assert rc == 0


# ── upload guard ──────────────────────────────────────────────────────────────

def test_spec_with_upload_true_is_valid_json(tmp_path, layout_csv):
    """A spec with upload=true must parse without SpecError (upload flag accepted)."""
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "scale": 32,
        "cadence_sec": 60,
        "duration_sec": 0,
        "n_beams": 4,
        "start_utc": "2026-05-28-00:00:00",
        "beams": [],
        "fill": {"mode": "zero"},
        "output": {"upload": True, "streams": [0, 1, 2, 3, 4, 5]},
    }
    p = tmp_path / "spec_upload.json"
    p.write_text(json.dumps(d))
    # --print-schedule does NOT upload; use it as a safe probe
    rc = main([str(p), "--print-schedule"])
    assert rc == 0
