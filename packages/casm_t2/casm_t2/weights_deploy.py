"""
Deploy int8 beamformer weights to the CASM real-time pipeline.

Converts an HDF5 int8 weights file into DADA-format files (one per 512-channel
subband) and optionally writes them to the beamformer named pipes for live
application.

Now supports BOTH coherent-beam (CB) and incoherent-beam (IB) weights with
format-type safeguards so you can't accidentally send a CB file to the IB
FIFOs (or vice versa).

Modes:
  - Default: write direct.dada.{0-5} files to --output-dir (current dir)
  - --upload: write to named pipes on the correlator nodes to apply live
  - --save-defaults: copy the staged files to the restart-defaults directory
    <default_weights_dir> on both machines, as
    direct.dada.{stream} (CB) and incoh.dada.{stream} (IB). Both kinds use
    that directory and these are the names bfcorr loads on restart.
    Any failure (missing staged file, scp/ssh error, size mismatch) aborts the
    run with a non-zero exit; it is never reported and skipped.

Examples:
    # CB only
    casm-deploy-weights weights.h5 --upload

    # CB and IB together
    casm-deploy-weights weights_cb.h5 --ib-weights weights_ib.h5 \\
        --upload

    # Dry run: show what would be sent, send nothing
    casm-deploy-weights weights_cb.h5 --ib-weights weights_ib.h5 \\
        --upload --dry-run

    # Upload at a future time
    casm-deploy-weights weights_cb.h5 --upload \\
        --utc-start 2026-05-16-18:30:00
"""

import argparse
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone

import h5py

from bf_weights_generator.beam_metadata import beam_fwhm_from_h5, cb_payload_md5s
from bf_weights_generator.weights_dada import (
    FORMAT_CB,
    HDR_SIZE,
    N_SIG_SLOTS,
    N_SUBBANDS,
    SUBBAND_WIDTH,
    _check_format,
    _check_kind,
    _check_stream,
    build_header,
    load_ib_weights,
    local_staged_name,
    write_dada_file,
)
from casm_io.site import site_path, site_value
from casm_t2 import weights_registry

PIPE_PATH_FMT    = "/tmp/bfweights.fifo.{stream}"        # CB (coherent beams)
IB_PIPE_PATH_FMT = "/tmp/incohweights.fifo.{stream}"     # IB (incoherent beam)
# Both restart defaults live in the same directory.
DEFAULT_BASENAME = {"cb": "direct.dada", "ib": "incoh.dada"}
# Named pipes we are willing to write to on the corr machines.
_ALLOWED_PIPE_RE = re.compile(r"^/tmp/(bfweights|incohweights)\.fifo\.[0-5]$")


class PartialUpload(RuntimeError):
    """An upload that stopped once it had started: the streams may hold different weights."""


def _stream_host(stream):
    host = site_value("primary_host" if stream < 3 else "secondary_host")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
        raise ValueError(f"invalid correlator hostname {host!r}")
    return host


def _record_registry(w_h5_path, stream_payloads, alt_deg, az_deg,
                     utc_start, scale, uploaded_streams, defaults_saved):
    """Register the product and one live event per uploaded stream."""
    known = {s: weights_registry.payload_md5_of_bytes(b) for s, b in stream_payloads.items()}
    stream_md5 = cb_payload_md5s(w_h5_path, known)
    registry = weights_registry.default_registry()
    try:
        fx, fy = beam_fwhm_from_h5(w_h5_path)
    except (OSError, ValueError, KeyError) as exc:
        fx, fy = None, None
        print(f'WARNING: beam width unavailable: {exc}', file=sys.stderr)
    pid = registry.record_product(
        h5_path=os.path.abspath(w_h5_path), stream_md5=stream_md5,
        alt_deg=list(alt_deg), az_deg=list(az_deg),
        beam_fwhm_x_deg=fx, beam_fwhm_y_deg=fy,
        meta={"scale": int(scale), "utc_start_header": utc_start,
              "recorded_by": "casm-deploy-weights", "streams": sorted(stream_md5),
              "beam_fwhm_basis": "lambda/D at mean saved frequency; nonzero CB slot union across channels, polarizations and beams",
              "defaults_saved": bool(defaults_saved)})
    now = datetime.now(timezone.utc)
    for s in uploaded_streams:
        registry.record_live_event(utc=now, stream=s, payload_md5=stream_md5[s],
                                   source="upload",
                                   evidence=f"casm-deploy-weights {os.path.basename(w_h5_path)}")
    print(f"\nRegistered weights product {pid} in {registry.root} "
          f"({'live events for streams ' + ','.join(map(str, uploaded_streams)) if uploaded_streams else 'product metadata only; no new live events'})")
    return pid


def _record_uploaded_stream(stream, payload, weights_h5, utc_start):
    """Record a successful CB FIFO write immediately, using the uploader clock.

    ``utc_start`` is the header UTC_START ("YYYY-MM-DD-HH:MM:SS"). bfcorr applies
    the weights when the data reach that stamp, so the registry keeps it.
    """
    start = datetime.strptime(utc_start, "%Y-%m-%d-%H:%M:%S").replace(tzinfo=timezone.utc)
    weights_registry.default_registry().record_live_event(
        utc=datetime.now(timezone.utc), stream=stream,
        payload_md5=weights_registry.payload_md5_of_bytes(payload), source="upload",
        evidence=f"casm-deploy-weights {os.path.basename(weights_h5)}; FIFO write completed",
        utc_start=start.isoformat(timespec="milliseconds"))


def write_to_pipe_path(host, pipe_path, header, data_bytes, dry_run=False):
    """Write header + data to a specific named pipe via SSH.

    The pipe path is allowlisted and shell-quoted: the third ssh argument is
    interpreted by the remote shell, so an unsanitized path would be a command
    injection vector into a live correlator host.
    """
    if not _ALLOWED_PIPE_RE.match(pipe_path):
        raise ValueError(
            f"refusing to write to non-allowlisted pipe path {pipe_path!r} "
            f"(expected /tmp/bfweights.fifo.N or /tmp/incohweights.fifo.N, N in 0-5)"
        )
    if host != _stream_host(int(pipe_path.rsplit(".", 1)[1])):
        raise ValueError(f"refusing to ssh to unknown host {host!r}")
    payload = header + data_bytes
    total_size = len(payload)
    if dry_run:
        print(f"  [DRY RUN] Would write {total_size:,} bytes to "
              f"{host}:{pipe_path}")
        return
    print(f"  Writing {total_size:,} bytes to {host}:{pipe_path} ...",
          end=" ", flush=True)
    proc = subprocess.run(
        ["ssh", host, "cat > " + shlex.quote(pipe_path)],
        input=payload, capture_output=True,
    )
    if proc.returncode != 0:
        print("FAILED")
        print(f"  stderr: {proc.stderr.decode()}", file=sys.stderr)
        raise RuntimeError(
            f"Failed to write to {host}:{pipe_path}: {proc.stderr.decode()}"
        )
    print("OK")


def write_to_pipe(host, stream_id, header, data_bytes, dry_run=False):
    """Backwards-compatible CB-FIFO writer."""
    write_to_pipe_path(host, PIPE_PATH_FMT.format(stream=stream_id),
                       header, data_bytes, dry_run=dry_run)


def default_dest_path(kind, stream_id):
    """Absolute path on the corr machine that bfcorr loads on restart.

    kind='cb' -> <default_weights_dir>/direct.dada.N
    kind='ib' -> <default_weights_dir>/incoh.dada.N
    """
    _check_kind(kind)
    _check_stream(stream_id)
    return f"{site_path('default_weights_dir')}/{DEFAULT_BASENAME[kind]}.{stream_id}"


def default_copy_plan(kind, streams, output_dir):
    """(host, local_src, remote_dst) triples for saving defaults.

    Pure: builds paths only, touches nothing. Used by --save-defaults and by
    the unit tests, so the tests exercise the exact paths the deploy uses.
    """
    _check_kind(kind)
    plan = []
    for stream_id in streams:
        _check_stream(stream_id)
        plan.append((
            _stream_host(stream_id),
            os.path.join(output_dir, local_staged_name(kind, stream_id)),
            default_dest_path(kind, stream_id),
        ))
    return plan


def _run_checked(argv, what):
    """Run a subprocess and raise RuntimeError on any non-zero exit."""
    proc = subprocess.run(argv, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"{what} FAILED (exit {proc.returncode}): "
            f"{proc.stderr.decode(errors='replace').strip()}"
        )
    return proc.stdout.decode(errors="replace").strip()


def save_defaults(kind, streams, output_dir, dry_run=False):
    """Copy staged DADA files to the restart-defaults path on the correlator nodes.

    Every failure (missing local file, scp failure, post-copy size mismatch)
    raises RuntimeError. Nothing is printed-and-skipped: a run that returns
    normally means all requested streams are on disk on the right host, at the
    path bfcorr reads, with the right size.
    """
    label = "CB" if kind == "cb" else "IB"
    print(f"\nSaving {label} as default weights "
          f"({DEFAULT_BASENAME[kind]}.N in {site_path('default_weights_dir')}):")
    for host, src, dst in default_copy_plan(kind, streams, output_dir):
        if dry_run:
            print(f"  [DRY RUN] Would copy {src} to {host}:{dst}")
            continue
        if not os.path.isfile(src):
            raise RuntimeError(
                f"staged {label} file {src} does not exist. Cannot save "
                f"defaults for {host}:{dst}"
            )
        local_size = os.path.getsize(src)
        print(f"  Copying {os.path.basename(src)} to {host}:{dst} ...",
              end=" ", flush=True)
        try:
            _run_checked(["scp", "-p", src, f"{host}:{dst}"],
                         f"scp {src} -> {host}:{dst}")
            remote_size = _run_checked(
                ["ssh", host, "stat -c %s " + shlex.quote(dst)],
                f"stat {host}:{dst}",
            )
            if int(remote_size) != local_size:
                raise RuntimeError(
                    f"{host}:{dst} is {remote_size} bytes but the local file "
                    f"is {local_size} bytes. The copy is incomplete"
                )
        except RuntimeError:
            print("FAILED")
            raise
        print(f"OK ({local_size:,} bytes verified)")


# bfcorr divides the detected CB power by SCALE after dividing each beam
# voltage by its beamformer scale factor bf. With phase-only CB weights of
# magnitude 127 and IB weights of 1, this keeps CB and IB noise equal.
SCALE_RULE = ("The defaults suit bfcorr beamformer scale factor bf 8. For another bf, "
              "use S_cb = S_ib * (127 / bf)**2.")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Deploy int8 beamformer weights to the CASM pipeline.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "weights_h5",
        help="Path to CB int8 weights HDF5 file (format_type='int8_snap_weights')",
    )
    parser.add_argument(
        "--ib-weights", default=None,
        help="Optional path to IB int8 weights HDF5 file "
             "(format_type='int8_incoh_bf_weights'). If provided, IB weights "
             "will be uploaded in parallel with CB weights.",
    )
    parser.add_argument(
        "--kind", choices=("cb", "ib", "both"), default=None,
        help="Which payloads to write/apply. Default: both when --ib-weights is supplied, otherwise cb. "
             "IB-only leaves CB FIFOs, CB defaults and the CB live registry unchanged; "
             "the positional CB file supplies the channel-layout context.",
    )
    parser.add_argument(
        "--output-dir", "-o", default=".",
        help="Directory for DADA files (default: current dir)",
    )
    parser.add_argument(
        "--upload", action="store_true",
        help="Write to named pipes on the correlator nodes (apply live)",
    )
    parser.add_argument(
        "--save-defaults", action="store_true",
        help="Write to default weights directory on both correlator nodes",
    )
    parser.add_argument(
        "--utc-start", default=None,
        help="UTC_START for header (%%Y-%%m-%%d-%%H:%%M:%%S). "
             "Default: current time (apply immediately). "
             "Same value is used for CB and IB.",
    )
    parser.add_argument(
        "--scale", type=int, default=8064,
        help="DADA SCALE header for CB (default: 8064). " + SCALE_RULE,
    )
    parser.add_argument(
        "--ib-scale", type=int, default=32,
        help="DADA SCALE header for IB (default: 32).",
    )
    parser.add_argument(
        "--ib-pipe-fmt", default=IB_PIPE_PATH_FMT,
        help=f"Named-pipe path format for IB streams (default: {IB_PIPE_PATH_FMT})",
    )
    parser.add_argument(
        "--no-registry", action="store_true",
        help="Do not record this deploy in the weights registry (casm_t2.weights_registry). "
             "Only for offline tests: an unrecorded upload leaves T2/T3 without beam coordinates.")
    parser.add_argument(
        "--streams", default="0,1,2,3,4,5",
        help="Comma-separated stream IDs to write (default: 0,1,2,3,4,5)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print actions without executing",
    )
    args = parser.parse_args(argv)

    try:
        streams = [int(s) for s in args.streams.split(",")]
        if not streams or len(set(streams)) != len(streams) or any(s not in range(N_SUBBANDS) for s in streams):
            raise ValueError()
    except ValueError:
        parser.error("--streams must contain distinct stream IDs in 0..5")
    kind = args.kind or ("both" if args.ib_weights else "cb")
    use_cb, use_ib = kind != "ib", kind != "cb"
    if use_ib and not args.ib_weights:
        parser.error("--kind ib/both requires --ib-weights")
    if (use_cb and args.scale <= 0) or (use_ib and args.ib_scale <= 0):
        parser.error("CB and IB scales must be positive integers")
    if use_ib and any(args.ib_pipe_fmt.format(stream=s) != IB_PIPE_PATH_FMT.format(stream=s) for s in streams):
        parser.error("IB payloads must use their matching /tmp/incohweights.fifo.{stream} pipes")

    # ── Load CB weights (validates format type) ──────────────────────────
    print(f"Loading CB weights: {args.weights_h5}")
    _check_format(args.weights_h5, FORMAT_CB, kind_label="CB (coherent)")
    record = not args.no_registry and use_cb and not args.dry_run
    with h5py.File(args.weights_h5, "r") as f:
        alt_deg = f["pointings/alt_deg"][:].tolist()
        az_deg = f["pointings/az_deg"][:].tolist()
        w = f["weights_int8"][:]
        n_chan = f.attrs.get("n_channels", w.shape[1])
        n_beams = f.attrs.get("n_beams", w.shape[3])
        n_ant = f.attrs.get("n_antennas", w.shape[4])
    print(f"  Shape: {w.shape}  dtype: {w.dtype}")
    print(f"  {n_chan} channels, {n_beams} beams, {n_ant} antenna slots")
    if n_chan != N_SUBBANDS * SUBBAND_WIDTH:
        print(f"ERROR: expected {N_SUBBANDS * SUBBAND_WIDTH} channels, "
              f"got {n_chan}", file=sys.stderr)
        sys.exit(1)

    # ── Load IB weights if requested ─────────────────────────────────────
    w_ib = None
    if use_ib:
        print(f"\nLoading IB weights: {args.ib_weights}")
        w_ib = load_ib_weights(args.ib_weights, expected_n_chan=n_chan)
        ib_scale = args.ib_scale
        print(f"  IB SCALE header: {ib_scale}")

    # ── Compute CB sizes ─────────────────────────────────────────────────
    subband_data = w[:, :SUBBAND_WIDTH, :, :, :]
    cb_data_size = subband_data.nbytes
    print(f"\n  CB per-subband data: {cb_data_size:,} bytes")
    print(f"  CB total file size:  {HDR_SIZE + cb_data_size:,} bytes "
          f"(header {HDR_SIZE} + data {cb_data_size:,})")

    if w_ib is not None:
        ib_data_size = SUBBAND_WIDTH * N_SIG_SLOTS   # 67,584 bytes
        print(f"  IB per-subband data: {ib_data_size:,} bytes")
        print(f"  IB total file size:  {HDR_SIZE + ib_data_size:,} bytes")

    # ── Build headers ────────────────────────────────────────────────────
    if args.utc_start:
        utc_start = args.utc_start
        try:
            datetime.strptime(utc_start, "%Y-%m-%d-%H:%M:%S")
        except ValueError:
            print(f"ERROR: --utc-start {utc_start!r} is not YYYY-MM-DD-HH:MM:SS", file=sys.stderr)
            sys.exit(2)
    else:
        utc_start = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H:%M:%S")

    cb_header = None
    if use_cb:
        cb_header = build_header(cb_data_size, utc_start, args.scale)
        print(f"\n  CB header (SCALE={args.scale}):")
        for line in cb_header.decode("ascii").strip("\x00").strip().split("\n"):
            print(f"    {line}")

    if w_ib is not None:
        ib_header = build_header(ib_data_size, utc_start, ib_scale)
        print(f"\n  IB header (SCALE={ib_scale}):")
        for line in ib_header.decode("ascii").strip("\x00").strip().split("\n"):
            print(f"    {line}")

    # ── Write selected DADA files ─────
    os.makedirs(args.output_dir, exist_ok=True)
    print(f"\nWriting {kind.upper()} DADA files to: {args.output_dir}")
    stream_payloads = {}
    for stream_id in (streams if use_cb else []):
        chan0 = stream_id * SUBBAND_WIDTH
        subband = w[:, chan0:chan0 + SUBBAND_WIDTH, :, :, :]
        stream_payloads[stream_id] = subband.tobytes()
        fname = local_staged_name("cb", stream_id)
        fpath = os.path.join(args.output_dir, fname)
        if args.dry_run:
            print(f"  [DRY RUN] Would write {fname} "
                  f"(channels {chan0}-{chan0 + SUBBAND_WIDTH - 1})")
        else:
            write_dada_file(fpath, cb_header, stream_payloads[stream_id])
            print(f"  {fname}: {os.path.getsize(fpath):,} bytes "
                  f"(channels {chan0}-{chan0 + SUBBAND_WIDTH - 1})")

    if w_ib is not None:
        print(f"\nWriting IB DADA files to: {args.output_dir}")
        for stream_id in streams:
            chan0 = stream_id * SUBBAND_WIDTH
            ib_subband = w_ib[chan0:chan0 + SUBBAND_WIDTH, :]
            fname = local_staged_name("ib", stream_id)
            fpath = os.path.join(args.output_dir, fname)
            if args.dry_run:
                print(f"  [DRY RUN] Would write {fname} "
                      f"(channels {chan0}-{chan0 + SUBBAND_WIDTH - 1})")
            else:
                write_dada_file(fpath, ib_header, ib_subband.tobytes())
                print(f"  {fname}: {os.path.getsize(fpath):,} bytes "
                      f"(channels {chan0}-{chan0 + SUBBAND_WIDTH - 1})")

    # Resolve all selected destinations before the first live write.
    if args.upload:
        hosts = {stream: _stream_host(stream) for stream in streams}
    if args.save_defaults:
        site_path("default_weights_dir")

    # Register all six payload identities and geometry BEFORE any live CB write.
    # The watcher must never encounter a FIFO transfer for a not-yet-known
    # product. Product existence alone does not establish that it is live.
    if record and args.upload:
        try:
            _record_registry(args.weights_h5, stream_payloads,
                             alt_deg, az_deg, utc_start, args.scale, [], False)
        except Exception as exc:
            print(f"ERROR: registry preparation failed before any upload: {exc}", file=sys.stderr)
            sys.exit(1)

    # ── Upload to pipes ──────────────────────────────────────────────────
    if args.upload:
        print(f"\nUploading {kind.upper()} to live pipeline (UTC_START={utc_start}):")
        for stream_id in (streams if use_cb else []):
            host = hosts[stream_id]
            try:
                write_to_pipe(host, stream_id, cb_header, stream_payloads[stream_id],
                              dry_run=args.dry_run)
            except RuntimeError as exc:
                raise PartialUpload(f"upload stopped at stream {stream_id}: {exc}") from exc
            if record:
                try:
                    _record_uploaded_stream(stream_id, stream_payloads[stream_id], args.weights_h5,
                                            utc_start)
                except Exception as exc:
                    raise PartialUpload(
                        f"stream {stream_id} was sent but its registry event failed: {exc}. "
                        "Further transfers stopped; verify this partial upload before retrying.") from exc

        if w_ib is not None:
            print(f"\nUploading IB to live pipeline (UTC_START={utc_start}):")
            for stream_id in streams:
                host = hosts[stream_id]
                chan0 = stream_id * SUBBAND_WIDTH
                ib_subband = w_ib[chan0:chan0 + SUBBAND_WIDTH, :]
                pipe_path = args.ib_pipe_fmt.format(stream=stream_id)
                write_to_pipe_path(host, pipe_path, ib_header,
                                   ib_subband.tobytes(),
                                   dry_run=args.dry_run)

    # ── Save as defaults ─────────────────────────────────────────────────
    if args.save_defaults:
        try:
            if use_cb:
                save_defaults("cb", streams, args.output_dir,
                              dry_run=args.dry_run)
            if w_ib is not None:
                save_defaults("ib", streams, args.output_dir,
                              dry_run=args.dry_run)
            else:
                print("\nNOTE: no --ib-weights given, so IB defaults "
                      "(incoh.dada.N) were NOT refreshed; the next restart "
                      "will load whatever IB defaults are already on the "
                      "corr machines.")
        except RuntimeError as exc:
            print(f"\nERROR: {exc}", file=sys.stderr)
            print("Default weights are NOT fully saved. The next obs restart "
                  "would load stale defaults. Fix the failure and re-run "
                  "with --save-defaults before restarting.", file=sys.stderr)
            sys.exit(1)

    # Offline products still register without live events. Live events were
    # already recorded per stream. Saved-default completion is in the command
    # log / monitor receipt, not the product's immutable first-write metadata.
    if record and not args.upload:
        try:
            _record_registry(args.weights_h5, stream_payloads,
                             alt_deg, az_deg, utc_start, args.scale,
                             [],
                             bool(args.save_defaults))
        except Exception as exc:  # noqa: BLE001
            print(f"\nERROR: weights registry recording failed: {exc}",
                  file=sys.stderr)

    if not use_cb:
        print("IB-only operation: CB files, CB defaults and CB registry events unchanged.")

    print("\nDone.")


if __name__ == "__main__":
    main()
