"""Bounded calibration preflight using native file discovery and headers only."""
from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


def requested_night(record):
    """Old implicit night fields do not opt a no-subtraction solve into reads."""
    static = record['params'].get('static_window')
    return static or (record.get('night_window') if record.get('use_night_window') is True else None)


def coverage(data_dir, windows):
    """Check named UTC windows without loading visibility arrays.

    Empty, absent, changing and misaligned files are unavailable. An aligned
    short file covers only its complete integrations. This checks file coverage,
    not signal quality, RFI, zero-valued payloads or hardware compatibility.
    """
    from casm_io.correlator.formats import load_format
    from casm_io.correlator.header import get_header_offset, format_from_header
    from casm_io.correlator.reader import discover_observations, discover_files

    fmt = load_format('layout_64ant')
    observations = discover_observations(str(data_dir), fmt=fmt)
    rows = []
    for name, window in windows.items():
        stamps = [datetime.fromisoformat(t.replace('Z', '+00:00')) for t in window]
        start, end = [(t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp() for t in stamps]
        issues, spans, samples = [], [], 0

        def issue(a, b, reason, path=None):
            if b > a:
                issues.append(dict(start=a, end=b, reason=reason,
                                   file=Path(path).name if path else None))

        for obs in observations:
            left, right = max(start, obs['time_start']), min(end, obs['time_end'])
            if right <= left:
                continue
            spans.append((left, right))
            paths = discover_files(str(data_dir), obs['base_str'])
            first = math.ceil((left - obs['time_start']) / fmt.dt_raw_s - 1e-6)
            stop = math.ceil((right - obs['time_start']) / fmt.dt_raw_s - 1e-6)
            if stop <= first:
                continue
            for part in range(first // fmt.ntime_per_file, (stop - 1) // fmt.ntime_per_file + 1):
                origin = part * fmt.ntime_per_file
                a = max(left, obs['time_start'] + origin * fmt.dt_raw_s)
                b = min(right, obs['time_start'] + (origin + fmt.ntime_per_file) * fmt.dt_raw_s)
                path = paths.get(part)
                if not path:
                    issue(a, b, 'Missing visibility file')
                    continue
                try:
                    before = Path(path).stat()
                    offset, header = get_header_offset(path)
                    if header is not None:
                        actual = format_from_header(header)
                        if any(getattr(actual, key) != getattr(fmt, key) for key in
                               ('nsig', 'nchan', 'ntime_per_file', 'dt_raw_s')):
                            raise ValueError('Visibility header has incompatible integration geometry')
                    payload = before.st_size - offset
                    count, remainder = divmod(max(0, payload), fmt.nchan * fmt.n_baselines * 8)
                    after = Path(path).stat()
                    if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                        raise ValueError('Visibility file is still changing; select an earlier window')
                    if payload <= 0:
                        raise ValueError('Empty visibility file')
                    if remainder or count > fmt.ntime_per_file:
                        raise ValueError('Incomplete or malformed visibility file')
                    needed_end = min(stop - origin, fmt.ntime_per_file)
                    samples += max(0, min(needed_end, count) - max(0, first - origin))
                    if count < needed_end:
                        issue(max(a, obs['time_start'] + (origin + count) * fmt.dt_raw_s), b,
                              'Missing integrations at the end of the visibility file', path)
                except (OSError, ValueError, KeyError, OverflowError) as exc:
                    issue(a, b, str(exc), path)
        cursor = start
        for a, b in sorted(spans):
            if a > cursor:
                issue(cursor, a, 'No visibility recording')
            cursor = max(cursor, b)
        if cursor < end:
            issue(cursor, end, 'No visibility recording')
        if not issues and samples < 3:
            issue(start, end, 'Select a window containing at least three integrations')
        rows.append(dict(name=name, start=start, end=end, available=not issues,
                         integrations=samples, issues=sorted(issues, key=lambda item: item['start'])))
    return dict(available=all(row['available'] for row in rows), windows=rows,
                checked_at=datetime.now(timezone.utc).isoformat(),
                method='File headers and sizes; signal quality is checked by the worker')


def require_coverage(data_dir, windows):
    result = coverage(data_dir, windows)
    reject_unavailable(result)
    return result


def reject_unavailable(result):
    """Raise the same dated error at submission and in worker rechecks."""
    for row in result['windows']:
        if row['available']:
            continue
        item = row['issues'][0]
        def interval(zone):
            return ' → '.join(datetime.fromtimestamp(item[key], zone).strftime('%Y-%m-%d %H:%M:%S %Z')
                              for key in ('start', 'end'))
        raise ValueError(f"{row['name']} data unavailable: {interval(timezone.utc)} "
                         f"({interval(ZoneInfo('America/Los_Angeles'))}). {item['reason']}. Choose another window.")
