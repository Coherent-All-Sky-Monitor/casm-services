"""TCP client for the Fourier Space casm_cand_dump control interface.

The dump daemons accept a single ASCII message per connection::

    COMMAND DUMP
    DUMP_UTC_START 2026-06-10-18:49:03.250
    DUMP_UTC_STOP 2026-06-10-18:49:08.250

followed by a shutdown of the write side, and reply with "OK" or an error
string. The daemon reads its input ring up to 28 s (``-d``) behind the ring
writer and can dump only data it has not read yet. Windows are in data-stamp
time, which follows the free-running core SNAP counters. Each re-sync sets a
new stamp offset, and the stamps then drift 0.45 s/day behind UTC. By the NTP
host clock the dumpable stamps are up to 28 s plus that offset old (current
offset: casm-wiki conventions-data.md). Give ``--start``/``--stop`` in stamp
time when the offset is not known.

Two CLIs: ``t2-dump`` for a single beam intensity stream, and
``casm-voltage-dump`` for the antenna-side raw voltage daemons, whose dumps
need a disk check first.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from casm_io.site import site_path

from .beams import (NVOLTAGE_STREAM, voltage_endpoints,
                    stream_location, voltage_endpoint)
from .timing import format_dada_utc, parse_dada_utc

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 5.0
VOLTAGE_IO_MARGIN_S = 60.0


class DumpReplyMissing(OSError):
    """A command may have executed, but its completion reply was lost."""


@dataclass(frozen=True)
class VoltageRequestResult:
    state: str  # completed, uncertain, refused, or failed
    detail: str


# Raw voltage rate per antenna stream (the a0 ring's BYTES_PER_SECOND).
# All volumes below are decimal GB, i.e. 1e9 bytes.
VOLTAGE_BYTES_PER_SECOND = 2_062_500_000

# CLI limit on window age by the host clock. Stricter than the daemons: they
# read 28 s (CAND_DUMP_READ_DELAY) behind the ring writer, and data stamps
# trail the host clock by a re-sync-dependent offset, so windows up to 28 s
# plus that offset old are still dumpable.
VOLTAGE_LOOKBACK_S = 26.0

# --last windows stop this far before now (data still in flight); --next
# windows start this far after now (command transit plus operator slack).
PAST_LAG_S = 2.0
FUTURE_LEAD_S = 5.0

# Each node hosts three antenna streams and casm_cand_dump_disk demands room
# for all three before writing. Commanding fewer does not lower the bar.
VOLTAGE_STREAMS_PER_NODE = 3

# The casm_t3 janitor keeps each stream_N tree under 150 GB, oldest first, so a
# dump longer than ~72 s per stream starts eating itself.
JANITOR_QUOTA_BYTES = 150_000_000_000

# Headroom the live recorders sharing the voltage mount need; same number as
# t2d's trigger.disk_floor_gb.
DISK_FLOOR_BYTES = 200_000_000_000


def build_dump_command(utc_start: datetime, utc_stop: datetime) -> str:
    """Render the dump command for a UTC window."""
    if utc_stop <= utc_start:
        raise ValueError("dump window is empty or inverted")
    return (
        "COMMAND DUMP\n"
        f"DUMP_UTC_START {format_dada_utc(utc_start)}\n"
        f"DUMP_UTC_STOP {format_dada_utc(utc_stop)}"
    )


def request_dump(host: str, port: int, utc_start: datetime, utc_stop: datetime,
                 timeout: float = DEFAULT_TIMEOUT_S, *,
                 reply_timeout: float | None = None) -> str:
    """Send a dump command and wait for its execution reply.

    ``timeout`` bounds connection and sending. An optional ``reply_timeout``
    gives completion a separate budget and reports lost replies as ambiguous.
    The default preserves the intensity/automatic callers' existing behavior.
    """
    cmd = build_dump_command(utc_start, utc_stop)
    with socket.create_connection((host, port), timeout=timeout) as sock:
        stage = "command send"
        try:
            sock.sendall(cmd.encode())
            sock.shutdown(socket.SHUT_WR)
            stage = "completion reply"
            sock.settimeout(timeout if reply_timeout is None else reply_timeout)
            reply = sock.recv(4096).decode(errors="replace").strip()
        except OSError as exc:
            if reply_timeout is not None:
                detail = f"{stage} timed out" if isinstance(exc, TimeoutError) else f"{stage}: {exc}"
                raise DumpReplyMissing(detail) from exc
            raise
    logger.info("dump %s:%d [%s .. %s] -> %r", host, port,
                format_dada_utc(utc_start), format_dada_utc(utc_stop), reply)
    return reply


async def request_dump_async(host: str, port: int, utc_start: datetime, utc_stop: datetime,
                             timeout: float = DEFAULT_TIMEOUT_S) -> str:
    """Async variant of :func:`request_dump`."""
    cmd = build_dump_command(utc_start, utc_stop)
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    try:
        writer.write(cmd.encode())
        await writer.drain()
        writer.write_eof()
        reply_bytes = await asyncio.wait_for(reader.read(4096), timeout)
    finally:
        writer.close()
        await writer.wait_closed()
    reply = reply_bytes.decode(errors="replace").strip()
    logger.info("dump %s:%d [%s .. %s] -> %r", host, port,
                format_dada_utc(utc_start), format_dada_utc(utc_stop), reply)
    return reply


async def request_voltage_dump_async(utc_start: datetime, utc_stop: datetime,
                                     timeout: float = DEFAULT_TIMEOUT_S) -> dict[str, str]:
    """Request a voltage dump of the window from every antenna-stream daemon.

    All six endpoints (three per node) are commanded concurrently. Returns
    "host:port" -> daemon reply or error string; per-endpoint failures do not
    raise, a partial dump still being useful.
    """
    async def one(host: str, port: int) -> tuple[str, str]:
        try:
            reply = await request_dump_async(host, port, utc_start, utc_stop, timeout)
        except (OSError, asyncio.TimeoutError) as exc:
            reply = f"ERROR {exc}"
        return f"{host}:{port}", reply

    results = await asyncio.gather(*(one(h, p) for h, p in voltage_endpoints()))
    return dict(results)


def voltage_reply_timeout(now: datetime, start: datetime, stop: datetime,
                          override: float | None = None) -> float:
    """Completion budget: wait to window end, one dump duration, plus 60 s I/O."""
    if override is not None:
        if not math.isfinite(override) or override <= 0:
            raise ValueError("reply timeout must be finite and positive")
        return override
    return (max(0.0, (stop - now).total_seconds())
            + (stop - start).total_seconds() + VOLTAGE_IO_MARGIN_S)


def request_voltage_streams(streams: list[int], start: datetime, stop: datetime,
                            timeout: float, reply_timeout: float) -> dict[int, VoltageRequestResult]:
    """Dispatch the same window concurrently; never retry an ambiguous request."""
    def one(stream: int) -> VoltageRequestResult:
        host, port = voltage_endpoint(stream)
        try:
            reply = request_dump(host, port, start, stop, timeout=timeout,
                                 reply_timeout=reply_timeout)
        except DumpReplyMissing as exc:
            return VoltageRequestResult("uncertain", str(exc))
        except OSError as exc:
            return VoltageRequestResult("failed", f"connection failed: {exc}")
        if not reply:
            return VoltageRequestResult("uncertain", "connection closed without a completion reply")
        if reply == "OK":
            return VoltageRequestResult("completed", "recorder execution complete; disk files not yet verified")
        return VoltageRequestResult("refused", reply)

    results = {}
    print(f"request  sending {len(streams)} stream(s) concurrently; "
          f"connection timeout {timeout:g} s, completion wait {reply_timeout:.1f} s", flush=True)
    with ThreadPoolExecutor(max_workers=len(streams)) as pool:
        futures = {pool.submit(one, stream): stream for stream in streams}
        for future in as_completed(futures):
            stream = futures[future]
            result = results[stream] = future.result()
            print(f"request  stream {stream}: {result.state}: {result.detail}", flush=True)
    if any(result.state == "uncertain" for result in results.values()):
        print("request  missing replies do not cancel accepted dumps; no retry was sent", flush=True)
    return results


def main() -> None:
    """Manual dump trigger, mainly for smoke tests.

    Examples:
        t2-dump --stream 0 --last 5            # the 5 s ending 2 s ago
        t2-dump --stream 6 --start 2026-06-10-19:01:02 --stop 2026-06-10-19:01:07
    """
    p = argparse.ArgumentParser(description="Trigger a beam intensity dump")
    p.add_argument("--stream", type=int, required=True, help="global stream index 0-7")
    p.add_argument("--start",
                   help="DUMP_UTC_START (PSRDADA UTC, e.g. 2026-07-30-22:25:22.958)")
    p.add_argument("--stop",
                   help="DUMP_UTC_STOP (PSRDADA UTC, e.g. 2026-07-30-22:25:24.958)")
    p.add_argument("--last", type=float, help="dump this many seconds, ending 2 s before now")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S)
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.last is not None:
        stop = datetime.now(timezone.utc) - timedelta(seconds=PAST_LAG_S)
        start = stop - timedelta(seconds=args.last)
    elif args.start and args.stop:
        start, stop = parse_dada_utc(args.start), parse_dada_utc(args.stop)
    else:
        p.error("provide either --last or both --start and --stop")

    loc = stream_location(args.stream)
    reply = request_dump(loc.host, loc.control_port, start, stop, timeout=args.timeout)
    print(f"{loc.host}:{loc.control_port} replied: {reply}")


def parse_streams(spec: str) -> list[int]:
    """Parse a comma-separated voltage stream list ("3,4") into sorted indices."""
    streams = set()
    for token in spec.split(","):
        token = token.strip()
        if not token:
            continue
        try:
            stream = int(token)
        except ValueError:
            raise ValueError(f"not a stream index: {token!r}") from None
        if not 0 <= stream < NVOLTAGE_STREAM:
            raise ValueError(f"voltage stream {stream} out of range 0-{NVOLTAGE_STREAM - 1}")
        streams.add(stream)
    if not streams:
        raise ValueError("no streams selected")
    return sorted(streams)


def voltage_window(now: datetime, *, start: str | None = None, stop: str | None = None,
                   last: float | None = None, ahead: float | None = None) -> tuple[datetime, datetime]:
    """Resolve a requested voltage dump window to (utc_start, utc_stop).

    Exactly one of three forms: an explicit start/stop pair of PSRDADA UTC
    strings, ``last`` seconds of the recent past (ending PAST_LAG_S before
    now), or ``ahead`` seconds of the near future (starting FUTURE_LEAD_S
    from now). ``now`` is passed in rather than read from the clock so the
    arithmetic is testable.
    """
    given = [start is not None or stop is not None, last is not None, ahead is not None]
    if sum(given) != 1:
        raise ValueError("give exactly one of --start/--stop, --last, --next")

    if last is not None:
        if last <= 0:
            raise ValueError("--last must be positive")
        utc_stop = now - timedelta(seconds=PAST_LAG_S)
        utc_start = utc_stop - timedelta(seconds=last)
    elif ahead is not None:
        if ahead <= 0:
            raise ValueError("--next must be positive")
        utc_start = now + timedelta(seconds=FUTURE_LEAD_S)
        utc_stop = utc_start + timedelta(seconds=ahead)
    else:
        if not (start and stop):
            raise ValueError("--start and --stop go together")
        utc_start, utc_stop = parse_dada_utc(start), parse_dada_utc(stop)

    if utc_stop <= utc_start:
        raise ValueError("dump window is empty or inverted")
    return utc_start, utc_stop


def ring_age_refusal(now: datetime, utc_start: datetime) -> str | None:
    """Complaint if the window starts further back than the voltage ring reaches."""
    age_s = (now - utc_start).total_seconds()
    if age_s > VOLTAGE_LOOKBACK_S:
        return (f"window starts {age_s:.1f} s in the past; the voltage ring holds "
                f"only the last {VOLTAGE_LOOKBACK_S:.0f} s")
    return None


def node_volumes(duration_s: float, streams: list[int]) -> dict[str, tuple[int, int, int]]:
    """Per node: (commanded streams, bytes written, bytes the disk guard wants).

    The guard counts all three streams the node hosts even when one was
    commanded. casm_cand_dump_disk drops the dump when the mount is under it and
    logs the refusal, telling the client nothing.
    """
    per_stream = duration_s * VOLTAGE_BYTES_PER_SECOND
    counts = Counter(voltage_endpoint(stream)[0] for stream in streams)
    return {host: (n, int(per_stream * n), int(per_stream * VOLTAGE_STREAMS_PER_NODE))
            for host, n in counts.items()}


def preflight_issues(duration_s: float, streams: list[int],
                     free_by_host: dict[str, int | None],
                     *, force: bool = False) -> tuple[list[str], list[str]]:
    """Complaints about a proposed voltage dump, as (refusals, warnings).

    A refusal means the dump would be eaten by the janitor or would squeeze the
    live recorders off the mount, neither of which any daemon reports.
    ``force`` downgrades every refusal to a warning. Free space is passed in,
    None for an unreadable host.
    """
    refusals: list[str] = []
    warnings: list[str] = []

    per_stream = duration_s * VOLTAGE_BYTES_PER_SECOND
    if per_stream > JANITOR_QUOTA_BYTES:
        quota_s = JANITOR_QUOTA_BYTES / VOLTAGE_BYTES_PER_SECOND
        refusals.append(
            f"{duration_s:.1f} s is {per_stream / 1e9:.0f} GB per stream, over the "
            f"janitor's {JANITOR_QUOTA_BYTES / 1e9:.0f} GB per-stream quota: anything "
            f"past ~{quota_s:.1f} s per stream gets deleted oldest-first, so label or "
            "move the data the moment it lands (--force to proceed anyway)")

    for host, (_, dump_bytes, guard_bytes) in node_volumes(duration_s, streams).items():
        free = free_by_host.get(host)
        if free is None:
            warnings.append(f"could not read free space on {host}; check it by hand")
            continue
        if free - dump_bytes < DISK_FLOOR_BYTES:
            refusals.append(
                f"{host}: writing {dump_bytes / 1e9:.1f} GB leaves "
                f"{(free - dump_bytes) / 1e9:.0f} GB on {site_path('voltage_mount')}, under the "
                f"{DISK_FLOOR_BYTES / 1e9:.0f} GB floor the live recorders need")
        if free < guard_bytes:
            warnings.append(f"{host} is already under the disk guard. The dump will "
                            "be discarded silently")
        elif free - dump_bytes < guard_bytes:
            warnings.append(f"{host}: this dump leaves the node under the disk guard. "
                            "The next one will be discarded silently")

    if force:
        return [], refusals + warnings
    return refusals, warnings


def free_bytes(host: str) -> int | None:
    """Free bytes on a node's dump mount, or None if unreadable.

    The local node is read directly, the other over ssh. A failed or slow ssh
    must not stop a dump.
    """
    if host == socket.gethostname().split(".")[0]:
        try:
            return shutil.disk_usage(str(site_path("voltage_mount"))).free
        except OSError:
            return None
    try:
        out = subprocess.run(["ssh", "-o", "BatchMode=yes", host,
                              "df", "--output=avail", "-B1", str(site_path("voltage_mount"))],
                             stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=DEFAULT_TIMEOUT_S, check=True)
        return int(out.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


# ---------------------------------------------------------------------------
# --gather: after the daemons ack, wait for the files to finish and pull the
# remote node's streams over, so one node holds the whole dump.
# ---------------------------------------------------------------------------

_DUMP_NAME_RE = re.compile(r"^(?P<utc>.+)_(?P<offset>\d{16})\.(?P<num>\d{6})\.dada$")

GATHER_POLL_S = 5.0

# A dump is finished once its new files hold the commanded window's bytes;
# allow a whisker under for the window landing on sample boundaries.
GATHER_SIZE_TOLERANCE = 0.999


def local_hostname() -> str:
    """Short hostname, as the endpoint tables spell it."""
    return socket.gethostname().split(".")[0]


def expected_stream_bytes(duration_s: float) -> int:
    """Payload bytes one stream writes for a window of this length."""
    return int(duration_s * VOLTAGE_BYTES_PER_SECOND * GATHER_SIZE_TOLERANCE)


def stream_dir(stream: int) -> str:
    return str(site_path("voltage_dump_dir") / f"stream_{stream}")


def stream_file_sizes(host: str, stream: int) -> dict[str, int] | None:
    """{filename: bytes} for a stream's dump directory, or None if unreadable.

    The local node is read directly, the other over ssh. A missing directory
    reads as empty, the writer creating it with the first dump.
    """
    path = stream_dir(stream)
    if host == local_hostname():
        try:
            return {e.name: e.stat().st_size for e in os.scandir(path)
                    if e.name.endswith(".dada")}
        except FileNotFoundError:
            return {}
        except OSError:
            return None
    try:
        out = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", host,
             f"find {path} -maxdepth 1 -name '*.dada' -printf '%f %s\\n' "
             f"2>/dev/null; true"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=DEFAULT_TIMEOUT_S, check=True)
        sizes = {}
        for line in out.stdout.splitlines():
            name, _, size = line.rpartition(" ")
            if name:
                sizes[name] = int(size)
        return sizes
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def stream_dump_state(before: set[str], sizes: dict[str, int],
                      expected_bytes: int) -> tuple[str, list[str]]:
    """("waiting" | "growing" | "done", new files) for one stream.

    New files are those absent from the pre-trigger listing. The dump is done
    once they hold the commanded window's payload, each file carrying a
    4096-byte header on top.
    """
    new = sorted(n for n in sizes if n not in before)
    if not new:
        return "waiting", []
    payload = sum(sizes[n] for n in new) - 4096 * len(new)
    return ("done" if payload >= expected_bytes else "growing"), new


def reader_prefix(new_by_stream: dict[int, list[str]]) -> tuple[str | None, list[str]]:
    """VoltageReader timestamp prefix for a gathered dump, with any caveats.

    The full UTC_START_OBSOFFSET prefix pins this dump even when another shares
    its UTC_START, but matches only a dump's first file, so a multi-file dump
    falls back to the bare UTC_START with a note. Streams that disagree on
    UTC_START return no prefix.
    """
    parsed = {}
    for stream, names in new_by_stream.items():
        matches = [_DUMP_NAME_RE.match(n) for n in names]
        if not matches or None in matches:
            return None, [f"stream {stream} has oddly named files: {names}"]
        parsed[stream] = sorted((m["utc"], m["offset"]) for m in matches)

    utcs = {p[0][0] for p in parsed.values()}
    if len(utcs) != 1:
        return None, [f"streams disagree on UTC_START: {sorted(utcs)}. "
                      "They are different dumps; gather them by hand"]
    utc = utcs.pop()

    first_offsets = {p[0][1] for p in parsed.values()}
    multi_file = any(len(p) > 1 for p in parsed.values())
    if multi_file:
        return utc, ["the dump spans several files per stream, so only the bare "
                     "UTC_START prefix matches them all. If another dump shares "
                     "it, the reader will refuse to stitch (see allow_gaps)"]
    if len(first_offsets) == 1:
        return f"{utc}_{first_offsets.pop()}", []
    return utc, ["streams start at different OBS_OFFSETs. Expect the reader "
                 "to refuse them as different dumps"]


def gather_destination_preflight(dest: str, duration_s: float, streams: list[int]) -> str:
    """Check space for independent gathered copies before sending any request."""
    target = Path(dest).expanduser().absolute()
    ancestor = target
    while not ancestor.exists():
        ancestor = ancestor.parent
    if not ancestor.is_dir():
        raise RuntimeError(f"gather destination is not a directory: {ancestor}")
    local = local_hostname()
    live_root = site_path("voltage_dump_dir").resolve()
    same_root = target.resolve() == live_root
    copies = [s for s in streams if not (same_root and voltage_endpoint(s)[0] == local)]
    required = int(duration_s * VOLTAGE_BYTES_PER_SECOND * len(copies))
    free = shutil.disk_usage(ancestor).free
    # On the live dump filesystem, both the original and its separate gathered
    # copy consume space. Preserve the recorders' existing free-space floor.
    if ancestor.stat().st_dev == site_path("voltage_mount").stat().st_dev:
        local_count = sum(voltage_endpoint(s)[0] == local for s in streams)
        required += int(duration_s * VOLTAGE_BYTES_PER_SECOND * local_count) + DISK_FLOOR_BYTES
    print(f"gather   {target}: copies {len(copies)} stream(s), "
          f"needs about {required / 1e9:.1f} GB free, has {free / 1e9:.0f} GB")
    if free < required:
        raise RuntimeError("insufficient space at gather destination; nothing sent")
    return str(target)


def copy_local_dump(source: str, destination: str) -> None:
    """Publish a complete local copy atomically; never write through a symlink.

    An older gather symlink to this exact source can be replaced. Other
    existing destinations are refused. A failed copy leaves no partial final
    file and preserves both the source and any old gather symlink.
    """
    src, dst = Path(source), Path(destination)
    if not dst.is_symlink() and dst.exists() and os.path.samefile(src, dst):
        return
    if os.path.lexists(dst) and not (dst.is_symlink() and dst.resolve() == src.resolve()):
        raise FileExistsError(f"refusing to overwrite existing gather file: {dst}")
    before = src.stat()
    if shutil.disk_usage(dst.parent).free < before.st_size:
        raise OSError(f"insufficient space to copy {src}")
    fd, temporary = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".part", dir=dst.parent)
    os.close(fd)
    try:
        shutil.copy2(src, temporary)
        after = src.stat()
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (
                after.st_size, after.st_mtime_ns, after.st_ino):
            raise OSError(f"dump changed while copying: {src}; retry after recording finishes")
        if os.path.getsize(temporary) != before.st_size:
            raise OSError(f"incomplete gathered copy: {src}")
        with open(temporary, "rb") as handle:
            os.fsync(handle.fileno())
        os.replace(temporary, dst)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def verify_voltage_files(paths: list[str], start: datetime, stop: datetime,
                         stream: int) -> str | None:
    """Verify matching window headers and contiguous payload sizes, without reading data.

    Uses casm_io's header parser. This establishes recorded coverage, not a
    checksum or a scientific validation of the voltage samples.
    """
    from casm_io.voltage.header import parse_dada_header

    if not paths:
        return "no files"
    try:
        records = []
        for path in paths:
            header = parse_dada_header(path)
            for field, wanted in (("DUMP_UTC_START", start), ("DUMP_UTC_STOP", stop)):
                if parse_dada_utc(header[field]) != parse_dada_utc(format_dada_utc(wanted)):
                    return f"{Path(path).name}: {field} does not match requested window"
            if int(header["STREAM_SUBBAND_ID"]) != stream:
                return f"{Path(path).name}: wrong stream"
            if int(header["HDR_SIZE"]) != 4096:
                return f"{Path(path).name}: unexpected header size"
            payload = os.path.getsize(path) - 4096
            if payload <= 0:
                return f"{Path(path).name}: empty payload"
            records.append((int(header["OBS_OFFSET"]), payload, header))
        records.sort(key=lambda row: row[0])
        first_offset, _, first = records[0]
        rate = float(first["BYTES_PER_SECOND"])
        required = int(first["DUMP_BYTES"])
        if not math.isfinite(rate) or rate <= 0 or required <= 0:
            return "invalid byte rate or dump length"
        expected_start = parse_dada_utc(first["UTC_START"]) + timedelta(seconds=first_offset / rate)
        if abs((expected_start - start).total_seconds()) > 0.001:
            return "first payload offset does not match requested start"
        if required < expected_stream_bytes((stop - start).total_seconds()):
            return "header dump length is shorter than requested window"
        offset = first_offset
        for file_offset, payload, header in records:
            # The current writer resets FILE_NUMBER to zero for each OBS_OFFSET.
            if (file_offset != offset
                    or header["UTC_START"] != first["UTC_START"]
                    or float(header["BYTES_PER_SECOND"]) != rate
                    or int(header["DUMP_BYTES"]) != required):
                return "missing, overlapping, or inconsistent dump parts"
            offset += payload
        if offset - first_offset < required:
            return "recorded payload is incomplete"
    except (OSError, KeyError, ValueError, OverflowError) as exc:
        return f"cannot verify dump headers: {exc}"
    return None


def gather_dump(streams: list[int], dest: str, before: dict[int, set[str]],
                stop: datetime, duration_s: float, *, start: datetime | None = None,
                verified: set[int] | None = None) -> tuple[int, str | None, list[str]]:
    """Wait for the dump files and copy local and remote streams into dest.

    Returns (failure count, reader prefix or None, gathered file paths).
    Allows one duration plus a minute after both entry and the window end.
    With ``start``, verifies the copied headers/coverage and populates ``verified``.
    """
    local = local_hostname()
    expected = expected_stream_bytes(duration_s)
    deadline = time.monotonic() + max(0.0, stop.timestamp() - time.time()) + duration_s + 60.0

    remaining = (stop - datetime.now(timezone.utc)).total_seconds()
    if remaining > 0:
        print(f"gather   window ends in {remaining:.0f} s; waiting")
        time.sleep(remaining)

    states: dict[int, tuple[str, list[str]]] = {s: ("waiting", []) for s in streams}
    while True:
        for stream in streams:
            if states[stream][0] == "done":
                continue
            host, _ = voltage_endpoint(stream)
            sizes = stream_file_sizes(host, stream)
            if sizes is None:
                print(f"gather   stream {stream}: cannot list {host}:{stream_dir(stream)}")
                continue
            states[stream] = stream_dump_state(before[stream], sizes, expected)
        pending = [s for s in streams if states[s][0] != "done"]
        if not pending:
            break
        if time.monotonic() > deadline:
            for stream in pending:
                state, new = states[stream]
                print(f"gather   stream {stream} never finished ({state}"
                      f"{': ' + ', '.join(new) if new else ''}). The writer may "
                      f"have dropped it (disk guard); check the node's log")
            break
        print(f"gather   waiting on stream(s) {', '.join(str(s) for s in pending)}")
        time.sleep(GATHER_POLL_S)

    done = {s: names for s, (state, names) in states.items() if state == "done"}
    print(f"recording  {len(done)}/{len(streams)} stream(s) reached expected file sizes", flush=True)
    failures = len(streams) - len(done)
    gathered: list[str] = []

    for stream, names in sorted(done.items()):
        host, _ = voltage_endpoint(stream)
        if host == local and Path(dest).resolve() == site_path("voltage_dump_dir").resolve():
            print("gather   destination is the live dump directory; its cleanup policy still applies")
            gathered += [os.path.join(stream_dir(stream), n) for n in names]
            continue  # already where it belongs
        dest_dir = f"{dest}/stream_{stream}"
        os.makedirs(dest_dir, exist_ok=True)
        if host == local:
            print(f"gather   stream {stream}: copying {len(names)} local file(s)")
            for n in names:
                destination = os.path.join(dest_dir, n)
                try:
                    copy_local_dump(os.path.join(stream_dir(stream), n), destination)
                    gathered.append(destination)
                except OSError as exc:
                    print(f"gather   stream {stream}: copy failed: {exc}")
                    failures += 1
                    break
            continue
        print(f"gather   stream {stream}: {len(names)} file(s) from {host}")
        sources = [f"{host}:{stream_dir(stream)}/{n}" for n in names]
        try:
            subprocess.run(["rsync", "-a", *sources, dest_dir + "/"],
                           stdin=subprocess.DEVNULL, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"gather   stream {stream}: rsync failed: {exc}")
            failures += 1
        else:
            gathered += [os.path.join(dest_dir, n) for n in names]
    if start is not None:
        for stream in done:
            paths = [path for path in gathered if Path(path).parent.name == f"stream_{stream}"]
            issue = verify_voltage_files(paths, start, stop, stream)
            if issue:
                print(f"recording  stream {stream}: unverified: {issue}")
                failures += 1
            else:
                if verified is not None:
                    verified.add(stream)
                print(f"recording  stream {stream}: matching window and complete payload verified")
    prefix = None
    if done:
        prefix, notes = reader_prefix(done)
        for note in notes:
            print(f"gather   NOTE: {note}")
        if prefix and failures == 0:
            print(f"\ngathered under {dest}/stream_N/. Read it with:")
            print(f"  VoltageReader({dest!r}, {prefix!r})")
    return failures, prefix, gathered


def run_voltage_capture(streams: list[int], *, start: str | None, stop: str | None,
                        last: float | None, ahead: float | None, timeout: float,
                        reply_timeout: float | None, dest: str | None) -> tuple[str | None, list[str]]:
    """Shared manual CLI/Python execution, after preflight and confirmation."""
    before = {}
    if dest is not None:
        # Import before sending, so a missing optional reader cannot strand a dump.
        from casm_io.voltage.header import parse_dada_header  # noqa: F401
        for stream in streams:
            host, _ = voltage_endpoint(stream)
            sizes = stream_file_sizes(host, stream)
            if sizes is None:
                raise RuntimeError(f"cannot list stream {stream} before capture; nothing sent")
            before[stream] = set(sizes)
    now = datetime.now(timezone.utc)
    utc_start, utc_stop = voltage_window(now, start=start, stop=stop, last=last, ahead=ahead)
    stale = ring_age_refusal(now, utc_start)
    if stale:
        raise RuntimeError(f"{stale}; nothing sent")
    duration = (utc_stop - utc_start).total_seconds()
    wait = voltage_reply_timeout(now, utc_start, utc_stop, reply_timeout)
    print(f"window   {format_dada_utc(utc_start)} .. {format_dada_utc(utc_stop)} "
          f"({duration:.3f} s), final request window", flush=True)
    results = request_voltage_streams(streams, utc_start, utc_stop, timeout, wait)
    eligible = [s for s in streams if results[s].state in ("completed", "uncertain")]
    failed = [s for s in streams if results[s].state in ("failed", "refused")]
    uncertain = [s for s in streams if results[s].state == "uncertain"]
    for stream in streams:
        host, _ = voltage_endpoint(stream)
        print(f"files    stream {stream}: {host}:{stream_dir(stream)}/")
    prefix, gathered = None, []
    if dest is not None and eligible:
        verified: set[int] = set()
        not_done, prefix, gathered = gather_dump(eligible, dest, before, utc_stop, duration,
                                                 start=utc_start, verified=verified)
        for stream in uncertain:
            if stream in verified:
                print(f"request  stream {stream}: lost reply resolved by verified recording and copy")
        uncertain = [s for s in uncertain if s not in verified]
        print(f"gather   {len(verified)}/{len(streams)} selected stream(s) verified at {dest}")
        if not_done or len(verified) != len(eligible):
            raise RuntimeError("recording/gather incomplete; inspect saved files before any new trigger")
    elif dest is None:
        print("recording  disk files not verified; recorder OK precedes independent disk-writer checks")
        print("gather   not requested")
    if failed or uncertain:
        raise RuntimeError(f"request failures {failed}; unresolved requests {uncertain}; "
                           "inspect saved files and daemon logs before any new trigger")
    return prefix, gathered


def dump_voltages(gather_dir: str, past_duration: float | None = None,
                  start: str | None = None, stop: str | None = None,
                  next_duration: float | None = None,
                  streams: list[int] | str | None = None,
                  timeout: float = DEFAULT_TIMEOUT_S,
                  force: bool = False,
                  dry_run: bool = False,
                  reply_timeout: float | None = None) -> tuple[str, str | None]:
    """Dump voltages and gather them into gather_dir.

    The Python form of ``casm-voltage-dump ... --gather D -y``. One of three
    window forms: past_duration (the last N seconds, ending 2 s before now; the
    daemon waits for data stamps to catch up), next_duration (the next N seconds, starting 5 s
    from now, used for long dumps), or an explicit start/stop pair of PSRDADA
    UTC strings. Triggers the dump, waits for the files on both nodes, pulls the
    local and remote streams into gather_dir as independent copies, prints each
    gathered path, and returns (gather_dir, prefix) for casm_io's VoltageReader:

        data_dir, prefix = dump_voltages("~/myrun", past_duration=2)
        reader = VoltageReader(data_dir, prefix)

    ``streams`` selects a subset (list of indices or "1,2"), default all six.
    ``dry_run`` prints the plan and the per-node disk state, sends nothing, and
    returns (gather_dir, None). Raises RuntimeError on preflight refusals
    (janitor quota, disk floor; ``force`` downgrades them to warnings) and when
    any selected stream failed to arrive or copy. Existing source dumps remain.
    Requests run concurrently. Relative windows are finalized after preflight.
    ``timeout`` bounds connection/sending; ``reply_timeout`` overrides the
    duration-aware completion wait. Missing replies can be resolved by verified
    gathered files, but daemon refusals and copy failures still raise.
    """
    if isinstance(streams, str):
        streams = parse_streams(streams)
    streams = (list(range(NVOLTAGE_STREAM)) if streams is None
               else parse_streams(",".join(str(s) for s in streams)))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("connection timeout must be finite and positive")

    now = datetime.now(timezone.utc)
    utc_start, utc_stop = voltage_window(now, start=start, stop=stop, last=past_duration,
                                        ahead=next_duration)
    wait = voltage_reply_timeout(now, utc_start, utc_stop, reply_timeout)
    stale = ring_age_refusal(now, utc_start)
    if stale:
        raise RuntimeError(stale)

    duration_s = (utc_stop - utc_start).total_seconds()
    print(f"preview  {format_dada_utc(utc_start)} .. {format_dada_utc(utc_stop)} "
          f"({duration_s:.3f} s)")
    print(f"request  concurrent streams; connection timeout {timeout:g} s, completion wait {wait:.1f} s")
    if past_duration is not None or next_duration is not None:
        print("window   relative times will be finalized after preflight")

    volumes = node_volumes(duration_s, streams)
    free_by_host = {host: free_bytes(host) for host in volumes}
    for host, (n, dump_bytes, guard_bytes) in volumes.items():
        free = free_by_host[host]
        free_txt = "unknown" if free is None else f"{free / 1e9:.0f} GB"
        print(f"{host}  {n} stream(s), writes {dump_bytes / 1e9:.1f} GB, "
              f"needs {guard_bytes / 1e9:.1f} GB free, has {free_txt}")

    refusals, warnings = preflight_issues(duration_s, streams, free_by_host,
                                          force=force)
    for msg in warnings:
        print(f"WARNING: {msg}")
    if refusals:
        raise RuntimeError("; ".join(refusals))

    dest = gather_destination_preflight(gather_dir, duration_s, streams)
    if dry_run:
        print("dry run: nothing sent")
        return dest, None

    prefix, gathered = run_voltage_capture(
        streams, start=start, stop=stop, last=past_duration, ahead=next_duration,
        timeout=timeout, reply_timeout=reply_timeout, dest=dest)
    print("\ngathered files:")
    for path in gathered:
        print(f"  {path}")
    return dest, prefix


def voltage_main() -> None:
    """Manual voltage dump trigger for the antenna-stream casm_cand_dump daemons.

    Examples:
        casm-voltage-dump --next 2                  # 2 s starting 5 s from now
        casm-voltage-dump --last 5                  # the 5 s ending 2 s ago
        casm-voltage-dump --streams 3,4 --next 1    # one node only
        casm-voltage-dump --start 2026-07-31-18:00:00 --stop 2026-07-31-18:00:02
        casm-voltage-dump --last 2 --gather ~/myrun # wait for the files and pull
                                                    # all six streams into ~/myrun

    These daemons are part of the Fourier Space stack and know nothing about T2,
    so this works whether or not t2d is running. Selected streams receive the
    same window concurrently, with each completion reply attributed as it arrives.
    """
    p = argparse.ArgumentParser(description="Trigger a raw voltage dump")
    p.add_argument("--start",
                   help="DUMP_UTC_START (PSRDADA UTC, e.g. 2026-07-30-22:25:22.958)")
    p.add_argument("--stop",
                   help="DUMP_UTC_STOP (PSRDADA UTC, e.g. 2026-07-30-22:25:24.958)")
    p.add_argument("--last", type=float, help="dump this many seconds, ending 2 s before now")
    p.add_argument("--next", type=float, dest="ahead", metavar="SECONDS",
                   help="dump this many seconds, starting 5 s from now (long dumps)")
    p.add_argument("--streams", default=",".join(str(s) for s in range(NVOLTAGE_STREAM)),
                   help=f"comma-separated stream list, default all 0-{NVOLTAGE_STREAM - 1}")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S,
                   help="connection/send timeout in seconds (default: 5)")
    p.add_argument("--reply-timeout", type=float,
                   help="override completion wait; default: time to window end + duration + 60 s")
    p.add_argument("--dry-run", action="store_true", help="print the plan, send nothing")
    p.add_argument("--force", action="store_true",
                   help="downgrade the janitor-quota and disk-floor refusals to warnings")
    p.add_argument("-y", "--yes", action="store_true", help="skip the confirmation prompt")
    p.add_argument("--gather", metavar="DEST_DIR", default=None,
                    help="after the daemons ack, wait for the files, rsync the "
                        "other node's streams and copy this node's into "
                        "DEST_DIR/stream_N/ (no symlinks), then print the reader prefix. "
                        "Optional. Manual scp also works.")
    args = p.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")

    now = datetime.now(timezone.utc)
    try:
        streams = parse_streams(args.streams)
        start, stop = voltage_window(now, start=args.start, stop=args.stop,
                                     last=args.last, ahead=args.ahead)
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise ValueError("connection timeout must be finite and positive")
        wait = voltage_reply_timeout(now, start, stop, args.reply_timeout)
    except ValueError as exc:
        p.error(str(exc))

    stale = ring_age_refusal(now, start)
    if stale:
        raise SystemExit(f"error: {stale}")

    duration_s = (stop - start).total_seconds()
    print(f"preview  {format_dada_utc(start)} .. {format_dada_utc(stop)}  ({duration_s:.3f} s)")
    print(f"streams  {', '.join(str(s) for s in streams)}")
    print(f"request  concurrent streams; connection timeout {args.timeout:g} s, completion wait {wait:.1f} s")
    if args.last is not None or args.ahead is not None:
        print("window   relative times will be finalized after preflight and confirmation")

    volumes = node_volumes(duration_s, streams)
    free_by_host = {host: free_bytes(host) for host in volumes}
    for host, (n, dump_bytes, guard_bytes) in volumes.items():
        free = free_by_host[host]
        free_txt = "unknown" if free is None else f"{free / 1e9:.0f} GB"
        print(f"{host}  {n} stream(s), writes {dump_bytes / 1e9:.1f} GB, "
              f"needs {guard_bytes / 1e9:.1f} GB free, has {free_txt}")

    refusals, warnings = preflight_issues(duration_s, streams, free_by_host,
                                          force=args.force)
    for msg in warnings:
        print(f"WARNING: {msg}")
    for msg in refusals:
        print(f"REFUSING: {msg}")
    if refusals:
        raise SystemExit("nothing sent; pass --force if you really mean it")

    if args.gather is not None:
        try:
            args.gather = gather_destination_preflight(args.gather, duration_s, streams)
        except (OSError, RuntimeError) as exc:
            raise SystemExit(f"nothing sent: {exc}") from exc

    if args.dry_run:
        print("dry run: nothing sent")
        return

    if not args.yes:
        try:
            answer = input("proceed? [y/N] ")
        except EOFError:
            raise SystemExit("no answer on stdin; pass --yes to dump unattended") from None
        if answer.strip().lower() not in ("y", "yes"):
            raise SystemExit("aborted, nothing sent")

    try:
        run_voltage_capture(streams, start=args.start, stop=args.stop, last=args.last,
                            ahead=args.ahead, timeout=args.timeout,
                            reply_timeout=args.reply_timeout, dest=args.gather)
    except (OSError, RuntimeError, ImportError) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
