"""
Regression tests for the production-safety guards added after the vetting pass.

None of these may ever write to a real FIFO: uploads are either refused before
deploy is reached, run with dry_run, or have weights_deploy.main monkeypatched.
"""

import json
import time

import numpy as np
import pytest

pytest.importorskip("bf_weights_generator")

from casm_beam_scheduler.spec import TrackingSpec, SpecError
from casm_beam_scheduler import scheduler as sched
from casm_beam_scheduler import cli
from casm_beam_scheduler.sources import format_utc


@pytest.fixture(autouse=True)
def deploy_site(tmp_path, monkeypatch):
    monkeypatch.setenv("CASM_PRIMARY_HOST", "node-a")
    monkeypatch.setenv("CASM_SECONDARY_HOST", "node-b")
    monkeypatch.setenv("CASM_DEFAULT_WEIGHTS_DIR", str(tmp_path))


def _spec_dict(layout_csv, **over):
    d = {
        "layout_csv": layout_csv,
        "freq_config": "layout_64ant",
        "scale": 32,
        "cadence_sec": 60,
        "duration_sec": 0,
        "n_beams": 8,
        "start_utc": "2026-05-28-10:00:00",
        "beams": [{"track": {"ra_deg": 53.247, "dec_deg": 54.579}, "name": "B0329", "index": 0}],
        "fill": {"mode": "grid", "spacing_deg": 10, "elliptical": False},
        "output": {"upload": False, "streams": [0, 1, 2, 3, 4, 5]},
    }
    d.update(over)
    return d


# ── stream-id validation (Finding 1) ────────────────────────────────────────

def test_streams_out_of_range_rejected(layout_csv):
    d = _spec_dict(layout_csv, output={"upload": False, "streams": [0, 1, 2, 3, 4, 5, 6]})
    with pytest.raises(SpecError, match="unknown stream id"):
        TrackingSpec.from_dict(d, resolve_sources=False)


def test_streams_duplicate_rejected(layout_csv):
    d = _spec_dict(layout_csv, output={"upload": False, "streams": [0, 0, 1]})
    with pytest.raises(SpecError, match="duplicate"):
        TrackingSpec.from_dict(d, resolve_sources=False)


# ── late-UTC handling (Finding 3, revised 2026-08-24) ────────────────────────
#
# A late UTC_START used to be refused outright, which silently dropped 59 of 118
# uploads on 2026-08-24 and froze the beams for up to 3.7 h. It is now
# re-stamped; only a step more than one cadence late is skipped.

def _capture_deploy(monkeypatch):
    argvs = []
    monkeypatch.setattr("casm_t2.weights_deploy.main", argvs.append)
    return argvs


def _utc_start_of(argv):
    return argv[argv.index("--utc-start") + 1]


def test_upload_on_time_utc_unchanged(layout_csv, tmp_path, monkeypatch):
    argvs = _capture_deploy(monkeypatch)
    spec = TrackingSpec.from_dict(_spec_dict(layout_csv), resolve_sources=False)
    apply_time = time.time() + 60.0
    logs = []
    used = sched._upload(str(tmp_path / "x.h5"), spec, apply_time=apply_time,
                         tmpdir=str(tmp_path), dry_run=False, allow_past=False,
                         log=logs.append)
    assert used == apply_time
    assert _utc_start_of(argvs[0]) == format_utc(apply_time)
    assert not any("WARNING" in l for l in logs)


def test_upload_late_within_cadence_is_restamped(layout_csv, tmp_path, monkeypatch):
    argvs = _capture_deploy(monkeypatch)
    spec = TrackingSpec.from_dict(_spec_dict(layout_csv), resolve_sources=False)
    assert spec.cadence_sec == 60
    stale = time.time() - 30.0            # late, but under one cadence
    logs = []
    used = sched._upload(str(tmp_path / "x.h5"), spec, apply_time=stale,
                         tmpdir=str(tmp_path), dry_run=False, allow_past=False,
                         log=logs.append)
    assert len(argvs) == 1                                  # it did upload
    assert used is not None and used > time.time()          # re-stamped into the future
    assert _utc_start_of(argvs[0]) == format_utc(used)      # header carries the new stamp
    assert _utc_start_of(argvs[0]) != format_utc(stale)
    assert any("re-stamping" in l for l in logs)
    assert any(format_utc(stale) in l for l in logs)        # original value logged


def test_upload_later_than_cadence_is_skipped(layout_csv, tmp_path, monkeypatch):
    argvs = _capture_deploy(monkeypatch)
    spec = TrackingSpec.from_dict(_spec_dict(layout_csv), resolve_sources=False)
    logs = []
    used = sched._upload(str(tmp_path / "x.h5"), spec,
                         apply_time=time.time() - 5 * spec.cadence_sec,
                         tmpdir=str(tmp_path), dry_run=False, allow_past=False,
                         log=logs.append)
    assert used is None
    assert argvs == []                                      # deploy never reached
    assert any("SKIPPING" in l and "WARNING" in l for l in logs)


def test_upload_ceiling_waived_for_restore(layout_csv, tmp_path, monkeypatch):
    """The survey restore has no next step, so it re-stamps however late it is."""
    argvs = _capture_deploy(monkeypatch)
    spec = TrackingSpec.from_dict(_spec_dict(layout_csv), resolve_sources=False)
    used = sched._upload(str(tmp_path / "x.h5"), spec,
                         apply_time=time.time() - 5 * spec.cadence_sec,
                         tmpdir=str(tmp_path), dry_run=False, allow_past=False,
                         log=lambda _: None, max_lateness_sec=float("inf"))
    assert used is not None and len(argvs) == 1


def test_upload_allows_past_verbatim_with_override(layout_csv, tmp_path, monkeypatch):
    argvs = _capture_deploy(monkeypatch)
    spec = TrackingSpec.from_dict(_spec_dict(layout_csv), resolve_sources=False)
    used = sched._upload(str(tmp_path / "x.h5"), spec, apply_time=1_000_000_000.0,
                         tmpdir=str(tmp_path), dry_run=False, allow_past=True,
                         log=lambda _: None)
    assert used == 1_000_000_000.0
    assert _utc_start_of(argvs[0]) == format_utc(1_000_000_000.0)


def test_restamp_rewrites_utc_start_bytes_in_all_streams(layout_csv, tmp_path, monkeypatch):
    """End-to-end: the re-stamped UTC_START lands in every subband DADA header.

    Runs the real ``weights_deploy.main`` (which builds the headers from
    ``--utc-start``) with the FIFO write and the weights registry stubbed out,
    then reads the header bytes back from the six files it wrote.
    """
    from casm_beam_scheduler.snapshot import assemble_snapshot
    from bf_weights_generator.io import save_int8_weights_hdf5
    from casm_t2 import weights_deploy as dbw

    pushed, registered = [], []
    monkeypatch.setattr(dbw, "write_to_pipe",
                        lambda host, sid, hdr, data, dry_run=False: pushed.append(sid))
    monkeypatch.setattr(dbw, "_record_registry", lambda *a, **k: registered.append("product"))
    monkeypatch.setattr(dbw, "_record_uploaded_stream",
                        lambda stream, payload, h5, utc_start: registered.append(stream))

    spec = TrackingSpec.from_dict(_spec_dict(layout_csv), resolve_sources=False)
    snap = assemble_snapshot(spec, time.time())
    h5 = tmp_path / "snap.h5"
    save_int8_weights_hdf5(snap.weights, str(h5), overwrite=True)

    stale = time.time() - 30.0
    outdir = tmp_path / "out"
    used = sched._upload(str(h5), spec, apply_time=stale, tmpdir=str(outdir),
                         dry_run=False, allow_past=False, log=lambda _: None)
    assert used is not None
    assert sorted(pushed) == [0, 1, 2, 3, 4, 5]
    assert registered == ["product", 0, 1, 2, 3, 4, 5]

    new_stamp, old_stamp = format_utc(used), format_utc(stale)
    for sid in range(6):
        hdr = (outdir / f"direct.dada.{sid}").read_bytes()[:sched.HDR_SIZE]
        text = hdr.decode("ascii", "replace")
        assert f"UTC_START {new_stamp}" in text
        assert old_stamp not in text


def test_run_schedule_reports_late_skip(layout_csv, monkeypatch):
    """A step whose whole window is already in the past is skipped, not uploaded."""
    argvs = _capture_deploy(monkeypatch)
    spec = TrackingSpec.from_dict(
        _spec_dict(layout_csv, start_utc="2026-05-28-10:00:00",
                   output={"upload": True, "streams": [0, 1, 2, 3, 4, 5]}),
        resolve_sources=False,
    )
    logs = []
    sched.run_schedule(spec, dry_run=False, once=True, sleep=False,
                       restore_on_exit=True, allow_past=False,
                       allow_size_mismatch=True, log=logs.append)
    assert argvs == []                                       # nothing uploaded
    assert any("SKIPPING" in l for l in logs)
    assert any("skipped as >1 cadence late" in l for l in logs)
    # nothing was pushed live, so no survey restore either
    assert not any("restoring" in l.lower() for l in logs)


# ── all-zero refusal (Finding 5 / restore-blank Bug 1) ───────────────────────

def test_is_all_zero_helper(layout_csv):
    from casm_beam_scheduler.snapshot import assemble_snapshot
    spec = TrackingSpec.from_dict(_spec_dict(layout_csv), resolve_sources=False)
    snap = assemble_snapshot(spec, 1780000000.0)
    assert not sched._is_all_zero(snap)
    snap.weights.weights_int8[...] = 0
    assert sched._is_all_zero(snap)


def test_all_zero_snapshot_not_uploaded(layout_csv, monkeypatch):
    """If a snapshot is all-zero, run_schedule must refuse to upload it."""
    from casm_beam_scheduler.snapshot import assemble_snapshot as real_assemble

    def zero_assemble(ctx, t):
        snap = real_assemble(ctx, t)
        snap.weights.weights_int8[...] = 0
        return snap

    calls = []
    monkeypatch.setattr(sched, "assemble_snapshot", zero_assemble)
    monkeypatch.setattr("casm_t2.weights_deploy.main",
                        lambda argv: calls.append(argv))

    spec = TrackingSpec.from_dict(
        _spec_dict(layout_csv, output={"upload": True, "streams": [0, 1, 2, 3, 4, 5]}),
        resolve_sources=False,
    )
    logs = []
    # allow_size_mismatch: this test uses a small n_beams, so it won't match the
    # 512-beam production size; we're testing the all-zero guard, not the size guard.
    sched.run_schedule(spec, dry_run=False, once=True, sleep=False,
                       restore_on_exit=False, allow_past=True,
                       allow_size_mismatch=True, log=logs.append)
    assert calls == []  # deploy never called
    assert any("ALL ZERO" in l for l in logs)


def test_restore_zero_fill_overridden_to_grid_not_blank(layout_csv, monkeypatch):
    """Restore must upload a non-zero grid even when the spec used zero fill."""
    uploads = []
    monkeypatch.setattr("casm_t2.weights_deploy.main",
                        lambda argv: uploads.append(argv))
    spec = TrackingSpec.from_dict(
        _spec_dict(layout_csv, fill={"mode": "zero"},
                   output={"upload": True, "streams": [0, 1, 2, 3, 4, 5]}),
        resolve_sources=False,
    )
    logs = []
    # once + allow_past so the single step uploads, then restore runs.
    # allow_size_mismatch: small n_beams test fixture (not testing the size guard).
    sched.run_schedule(spec, dry_run=False, once=True, sleep=False,
                       restore_on_exit=True, allow_past=True,
                       allow_size_mismatch=True, log=logs.append)
    assert any("restoring" in l.lower() for l in logs)
    # restore upload happened and the restore snapshot was NOT all-zero
    # (we can't see the bytes through the mock, but the scheduler raises/refuses
    #  on an all-zero restore; absence of a refusal log confirms it was non-zero)
    assert not any("all zero" in l.lower() for l in logs)


# ── partial upload ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("broken", ["pipe of stream 3", "registry event"])
def test_a_partial_upload_is_undone_on_exit(layout_csv, tmp_path, monkeypatch, broken):
    """Every stream ends on the survey weights when no upload ever got through."""
    from bf_weights_generator.io import save_int8_weights_hdf5
    from casm_beam_scheduler.snapshot import assemble_snapshot
    from casm_t2 import weights_deploy as dbw

    survey = TrackingSpec.from_dict(_spec_dict(layout_csv, beams=[]), resolve_sources=False)
    survey_h5 = tmp_path / "survey.h5"
    weights = assemble_snapshot(survey, 0.0).weights
    save_int8_weights_hdf5(weights, str(survey_h5), overwrite=True)
    width = sched.SUBBAND_WIDTH
    deployed = {s: weights.weights_int8[:, s * width:(s + 1) * width].tobytes() for s in range(6)}
    live, tracked = dict(deployed), []

    def push(host, stream, header, payload, dry_run=False):
        if broken == "pipe of stream 3" and stream == 3:
            raise RuntimeError("no route to host")
        live[stream] = payload
        tracked.append(payload != deployed[stream])

    def record_event(*a):
        if broken == "registry event":
            raise OSError("disk full")

    monkeypatch.setattr(dbw, "write_to_pipe", push)
    monkeypatch.setattr(dbw, "_record_registry", lambda *a: None)
    monkeypatch.setattr(dbw, "_record_uploaded_stream", record_event)

    spec = TrackingSpec.from_dict(
        _spec_dict(layout_csv, fill={"mode": "from_weights", "path": str(survey_h5)},
                   output={"upload": True, "streams": [0, 1, 2, 3, 4, 5]}),
        resolve_sources=False)
    logs = []
    sched.run_schedule(spec, once=True, sleep=False, allow_past=True,
                       allow_size_mismatch=True, log=logs.append)
    assert tracked[0]                                        # the tracking weights did go live
    assert any("ERROR step 0" in l for l in logs)
    assert live == deployed


def test_an_upload_that_never_started_restores_nothing(layout_csv, monkeypatch):
    calls = []

    def refuse(argv):
        calls.append(argv)
        raise SystemExit(1)

    monkeypatch.setattr("casm_t2.weights_deploy.main", refuse)
    spec = TrackingSpec.from_dict(
        _spec_dict(layout_csv, output={"upload": True, "streams": [0, 1, 2, 3, 4, 5]}),
        resolve_sources=False)
    sched.run_schedule(spec, once=True, sleep=False, allow_past=True,
                       allow_size_mismatch=True, log=lambda _: None)
    assert len(calls) == 1


# ── live-compat size pre-flight (72-vs-64 CB axis blocker) ───────────────────

def test_preflight_size_check(layout_csv, tmp_path):
    from casm_beam_scheduler.snapshot import assemble_snapshot
    spec = TrackingSpec.from_dict(_spec_dict(layout_csv), resolve_sources=False)
    snap = assemble_snapshot(spec, 1780000000.0)
    gen = sched._gen_subband_bytes(snap)
    # ref file present and EQUAL -> passes silently
    ref = tmp_path / "direct.dada.0"
    ref.write_bytes(bytes(gen))
    sched._preflight_size_check(snap, log=lambda _: None, allow_size_mismatch=False)  # no raise
    # ref present but DIFFERENT -> refuses
    ref.write_bytes(bytes(gen + 1))
    with pytest.raises(RuntimeError, match="INCOMPATIBLE"):
        sched._preflight_size_check(snap, log=lambda _: None, allow_size_mismatch=False)
    # ...unless overridden
    logs = []
    sched._preflight_size_check(snap, log=logs.append, allow_size_mismatch=True)
    assert any("override" in l.lower() for l in logs)


def test_gen_subband_bytes_64ant_matches_production(layout_csv):
    """A real 512-beam CB snapshot must be the 64-antenna production size."""
    from casm_beam_scheduler.snapshot import assemble_snapshot
    d = _spec_dict(layout_csv, n_beams=512,
                   beams=[{"track": {"ra_deg": 53.247, "dec_deg": 54.579}, "index": 0}],
                   fill={"mode": "grid", "spacing_deg": 4, "elliptical": True})
    spec = TrackingSpec.from_dict(d, resolve_sources=False)
    snap = assemble_snapshot(spec, 1780000000.0)
    assert snap.weights.weights_int8.shape[-1] == 64       # CB axis, not 72
    assert sched._gen_subband_bytes(snap) == 67_112_960     # production default size


# ── CLI --live gate (Finding 4) ──────────────────────────────────────────────

def test_cli_upload_requires_live(layout_csv, tmp_path):
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(
        _spec_dict(layout_csv, output={"upload": True, "streams": [0, 1, 2, 3, 4, 5]})))
    # no --live, no --dry-run -> refuse with exit code 2
    assert cli.main([str(spec_path)]) == 2
    # --dry-run is allowed (no real upload)
    assert cli.main([str(spec_path), "--dry-run", "--once", "--no-sleep"]) == 0


# ── deploy header/pipe hardening (Findings 2, 7) ─────────────────────────────

def test_build_header_rejects_newline_utc():
    from bf_weights_generator.weights_dada import build_header
    with pytest.raises(ValueError):
        build_header(100, "2026-01-01-00:00:00\nSCALE 9999", 32)


def test_build_header_rejects_nonpositive_scale():
    from bf_weights_generator.weights_dada import build_header
    with pytest.raises(ValueError):
        build_header(100, "2026-01-01-00:00:00", 0)


def test_write_to_pipe_rejects_bad_path():
    from casm_t2.weights_deploy import write_to_pipe_path
    with pytest.raises(ValueError, match="non-allowlisted"):
        write_to_pipe_path("node-a", "/tmp/x; rm -rf /important",
                           b"h", b"d", dry_run=True)


def test_write_to_pipe_rejects_bad_host():
    from casm_t2.weights_deploy import write_to_pipe_path
    with pytest.raises(ValueError, match="unknown host"):
        write_to_pipe_path("evil-host", "/tmp/bfweights.fifo.0", b"h", b"d", dry_run=True)


# ── fallback azimuth correctness (Bug 5) ─────────────────────────────────────

def test_fallback_azimuth_agrees_with_astropy():
    from casm_beam_scheduler.sources import radec_to_altaz, _radec_to_altaz_fallback
    for ra, dec, t in [(53.247, 54.579, 1780000000.0),
                       (83.633, 22.014, 1780000000.0),
                       (299.868, 40.734, 1780005000.0)]:
        a_alt, a_az = radec_to_altaz(ra, dec, t)
        f_alt, f_az = _radec_to_altaz_fallback(ra, dec, t)
        d_az = abs((a_az - f_az + 180) % 360 - 180)
        assert d_az < 2.0, f"az mismatch {a_az} vs {f_az}"
        assert abs(a_alt - f_alt) < 1.0


# ── grid degenerate refusal (Bug 4) ──────────────────────────────────────────

def test_grid_degenerate_alt_range_raises(layout_csv):
    from casm_beam_scheduler.snapshot import assemble_snapshot
    # Narrow alt range can't tile 8 distinct beams -> refuse rather than alias
    d = _spec_dict(layout_csv, n_beams=200,
                   fill={"mode": "grid", "spacing_deg": 4, "elliptical": False,
                         "alt_min_deg": 89.5, "alt_max_deg": 90.0})
    spec = TrackingSpec.from_dict(d, resolve_sources=False)
    with pytest.raises(ValueError, match="distinct beams"):
        assemble_snapshot(spec, 1780000000.0)
