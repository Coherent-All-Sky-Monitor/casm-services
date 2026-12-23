"""Move one voltage dump's files out of the live dump tree into an event folder.

t2d runs this on the node that holds the streams, as ``python3 - '<json>'`` with
this file on stdin, so it uses the standard library only and the other node
needs no casm_t2. Files are matched by the window in their headers, so
concurrent dumps of other windows are left alone. A stream moves only once its
files hold the header's full ``DUMP_BYTES``: a file still being written must not
be copied across filesystems. Incomplete streams stay in the live tree, which
the casm_t3 janitor trims oldest first. Output: ``<dest>/stream_N/*.dada`` and
``<dest>/manifest_<host>.json``; the same JSON is printed for the caller.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import time
from datetime import datetime, timezone

HDR_SIZE = 4096


def parse_utc(s: str) -> datetime:
    fmt = "%Y-%m-%d-%H:%M:%S.%f" if "." in s else "%Y-%m-%d-%H:%M:%S"
    return datetime.strptime(s.strip(), fmt).replace(tzinfo=timezone.utc)


def read_header(path: str) -> dict[str, str]:
    with open(path, "rb") as f:
        raw = f.read(HDR_SIZE).split(b"\0", 1)[0].decode(errors="replace")
    out = {}
    for line in raw.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            out[parts[0]] = parts[1].strip()
    return out


def window_files(stream_dir: str, start: datetime, stop: datetime,
                 since: float) -> list[tuple[str, int, int, int]]:
    """(path, size, DUMP_BYTES, HDR_SIZE) of the files whose header names this window."""
    try:
        entries = list(os.scandir(stream_dir))
    except FileNotFoundError:
        return []
    found = []
    for e in entries:
        if not e.name.endswith(".dada"):
            continue
        try:
            st = e.stat()
            if st.st_mtime < since:
                continue
            h = read_header(e.path)
            if (parse_utc(h["DUMP_UTC_START"]) != start
                    or parse_utc(h["DUMP_UTC_STOP"]) != stop):
                continue
            found.append((e.path, st.st_size, int(h["DUMP_BYTES"]),
                          int(h.get("HDR_SIZE", HDR_SIZE))))
        except (OSError, KeyError, ValueError):
            continue
    return sorted(found)


def is_complete(files: list[tuple[str, int, int, int]]) -> bool:
    """The files hold at least the header's DUMP_BYTES of payload."""
    if not files:
        return False
    need = files[0][2]
    return need > 0 and sum(size - hdr for _, size, _, hdr in files) >= need


def archive(dest: str, start_s: str, stop_s: str, streams: list[int], since: float,
            wait_s: float, live_dir: str | None = None, poll_s: float = 2.0) -> dict:
    """Wait for each stream's window files, then move the complete ones to dest."""
    if live_dir is None:
        from casm_io.site import site_path
        live_dir = str(site_path("voltage_dump_dir"))
    start, stop = parse_utc(start_s), parse_utc(stop_s)
    deadline = time.monotonic() + wait_s
    found: dict[int, list] = {}
    pending = set(streams)
    while True:
        for s in sorted(pending):
            found[s] = window_files(f"{live_dir}/stream_{s}", start, stop, since)
            if is_complete(found[s]):
                pending.discard(s)
        if not pending or time.monotonic() > deadline:
            break
        time.sleep(poll_s)

    result = {"host": socket.gethostname(), "dest": dest, "dump_utc_start": start_s,
              "dump_utc_stop": stop_s, "streams": {}}
    for s in streams:
        files = found.get(s, [])
        if s in pending:
            result["streams"][str(s)] = {
                "state": "incomplete" if files else "missing",
                "left_in": f"{live_dir}/stream_{s}",
                "files": [os.path.basename(p) for p, *_ in files]}
            continue
        out = os.path.join(dest, f"stream_{s}")
        os.makedirs(out, exist_ok=True)
        moved = []
        try:
            for path, *_ in files:
                target = os.path.join(out, os.path.basename(path))
                shutil.move(path, target)
                moved.append(target)
            state = "moved"
        except OSError as exc:
            state = f"move_failed: {exc}"
        result["streams"][str(s)] = {
            "state": state, "files": [os.path.basename(p) for p in moved],
            "bytes": sum(os.path.getsize(p) for p in moved)}
    os.makedirs(dest, exist_ok=True)
    with open(os.path.join(dest, f"manifest_{result['host']}.json"), "w") as f:
        json.dump(result, f, indent=1)
    return result


def main() -> None:
    a = json.loads(sys.argv[1])
    res = archive(a["dest"], a["start"], a["stop"], [int(s) for s in a["streams"]],
                  float(a["since"]), float(a.get("wait_s", 120.0)),
                  a.get("live_dir"))
    print(json.dumps(res))


if __name__ == "__main__":
    main()
