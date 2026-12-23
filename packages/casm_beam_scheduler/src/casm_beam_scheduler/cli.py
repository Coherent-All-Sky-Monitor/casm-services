"""
``casm-track`` command-line entry point.

    casm-track spec.json              # run the cadence loop (uploads if output.upload)
    casm-track spec.json --dry-run    # build/validate + show upload actions, no FIFO writes
    casm-track spec.json --once       # emit a single snapshot now and exit
    casm-track spec.json --no-sleep   # back-to-back emission (no wall-clock waits)
"""

from __future__ import annotations

import argparse
import os
import sys

# Support direct execution of this file as well as the installed command.
if not __package__:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from casm_beam_scheduler.spec import load_spec, SpecError
from casm_beam_scheduler.scheduler import run_schedule, schedule_times
from casm_beam_scheduler.sources import format_utc, parse_utc


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="casm-track",
        description="JSON-driven tracking-beam weight scheduler for the CASM beamformer.",
    )
    p.add_argument("spec", help="Path to the JSON tracking spec")
    p.add_argument("--dry-run", action="store_true",
                   help="Build/save snapshots and show upload actions, but do not write to FIFOs")
    p.add_argument("--live", action="store_true",
                   help="Required to actually upload to the live beamformer FIFOs when the "
                        "spec sets output.upload=true. Without it, an upload spec is refused "
                        "(use --dry-run to preview). This is the safety gate against an "
                        "edited/copied spec touching production by accident.")
    p.add_argument("--allow-past", action="store_true",
                   help="Upload a past UTC_START verbatim instead of re-stamping it. By "
                        "default a late step is re-stamped to now+5s (and skipped only if "
                        "more than one cadence late).")
    p.add_argument("--allow-size-mismatch", action="store_true",
                   help="Override the pre-flight check that the generated weight size matches "
                        "the live beamformer's deployed weights. Off by default (a mismatch "
                        "would destabilize the live pipeline).")
    p.add_argument("--once", action="store_true",
                   help="Emit a single snapshot for start_utc (or now) and exit")
    p.add_argument("--no-sleep", action="store_true",
                   help="Do not sleep between steps (emit back-to-back; for pre-generation/tests)")
    p.add_argument("--no-restore", action="store_true",
                   help="Do not restore tracked beam slots to the survey grid on exit")
    p.add_argument("--print-schedule", action="store_true",
                   help="Print the planned cadence schedule and exit (no weights computed)")
    return p


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)

    try:
        spec = load_spec(args.spec)
    except SpecError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    n_track = len(spec.tracking_indices)
    print(f"[casm-track] loaded {args.spec}: {spec.n_specified} specified beam(s) "
          f"({n_track} tracking), {spec.n_fill} fill ({spec.fill.mode}), "
          f"n_beams={spec.n_beams}, cadence={spec.cadence_sec:g}s, "
          f"freq_config={spec.freq_config}, scale={spec.scale}, upload={spec.output.upload}")

    if args.print_schedule:
        start = parse_utc(spec.start_utc)
        steps = schedule_times(spec, start=start)
        print(f"[casm-track] {len(steps)} step(s) from start_utc={spec.start_utc} "
              f"(parsed {format_utc(start)}):")
        for s in steps[:10]:
            print(f"  step {s.k:>4}: UTC_START={format_utc(s.apply_time)} "
                  f"point={format_utc(s.point_time)}")
        if len(steps) > 10:
            print(f"  ... (+{len(steps) - 10} more)")
        return 0

    # Safety gate: a spec requesting live upload needs an explicit --live (or --dry-run).
    if spec.output.upload and not args.dry_run and not args.live:
        print("ERROR: spec sets output.upload=true. This writes to the LIVE beamformer.\n"
              "       Re-run with --live to confirm, or --dry-run to preview.",
              file=sys.stderr)
        return 2

    try:
        run_schedule(
            spec,
            dry_run=args.dry_run,
            once=args.once,
            sleep=not args.no_sleep,
            restore_on_exit=not args.no_restore,
            allow_past=args.allow_past,
            allow_size_mismatch=args.allow_size_mismatch,
        )
    except KeyboardInterrupt:
        print("\n[casm-track] interrupted", file=sys.stderr)
        return 130
    except SpecError as e:
        # Setup-time spec problem found after loading (e.g. calibration coverage).
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except RuntimeError as e:
        # Deliberate safety refusal (e.g. size mismatch, past UTC_START).
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
