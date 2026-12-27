"""Board IP, time and UTC date of every saved ``snap_read`` row, in memory.

The board IP exists only inside each row's ``meta`` JSON (about 46 KB, mostly
EQ coefficients), and no SQLite index covers it. Filtering on
``json_extract(meta,'$.ip')`` therefore reads and parses the whole ``meta``
of every candidate row: about 1.1 s to find a board whose newest read is
weeks old. This index reads the first 64 bytes of each row's ``meta`` once,
through incremental BLOB I/O, and keeps four arrays of 24 bytes per row.

Selections match the manifest SQL exactly: same rows, same ``(t0, id)``
order, same ``date(t0,'unixepoch')`` days. Manifest rows are append-only;
a changed row count that new IDs do not explain (a deleted row) rebuilds the
index. In-place edits of a row's ``t0`` or IP are not detected.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import numpy as np

# json.dumps writes the collector's meta with "ip" as its first key.
PREFIX = b'{"ip": "'
PREFIX_BYTES = 64
ROW_BYTES = 24  # int64 id, float64 t0, int32 IP code, int32 day code


def ip_from_prefix(head):
    """``json_extract(meta,'$.ip')`` from a meta prefix, or None if unsure.

    Only a first-member string without escapes qualifies. JSON lookups
    return the first matching member, so later duplicates cannot differ.
    """
    if not head.startswith(PREFIX):
        return None
    end = head.find(b'"', len(PREFIX))
    if end < 0:
        return None
    value = head[len(PREFIX):end]
    if b'\\' in value or any(c < 0x20 for c in value):
        return None
    try:
        return value.decode('utf-8')
    except UnicodeDecodeError:
        return None


class Snapshot:
    """Immutable view of the indexed manifest at one generation."""

    def __init__(self, generation, ids, t0, ip, day, ips, days):
        self.generation = generation
        self.ids, self.t0, self.ip, self.day = ids, t0, ip, day
        self.ips, self.days = ips, days
        self.codes = {value: code for code, value in enumerate(ips)}
        self.order = np.lexsort((ids, t0))
        self._days_cache = {}
        self._lock = threading.Lock()

    @property
    def nbytes(self):
        return self.ids.nbytes + self.t0.nbytes + self.ip.nbytes + self.day.nbytes + self.order.nbytes

    def mask(self, ip=None, start=None, end=None):
        keep = np.ones(self.ids.size, dtype=bool)
        if ip is not None:
            code = self.codes.get(ip)
            if code is None:
                return np.zeros(self.ids.size, dtype=bool)
            keep &= self.ip == code
        if start is not None:
            keep &= self.t0 >= start
        if end is not None:
            keep &= self.t0 <= end
        return keep

    def select(self, ip=None, start=None, end=None, *, last=False, limit=None):
        """``(id, t0)`` pairs in ``ORDER BY t0, id``; ``last`` keeps only the newest."""
        keep = self.mask(ip, start, end)
        chosen = self.order[keep[self.order]]
        if last:
            chosen = chosen[-1:]
        elif limit is not None:
            chosen = chosen[:limit]
        return list(zip(self.ids[chosen].tolist(), self.t0[chosen].tolist()))

    def board_ips(self, ids):
        """Board IP of each listed row."""
        return [self.ips[code] for code in self.ip[np.searchsorted(self.ids, ids)].tolist()]

    def saved_days(self, ips):
        """``date(t0,'unixepoch')`` groups of the listed boards, newest day first."""
        key = tuple(ips)
        with self._lock:
            if key in self._days_cache:
                return self._days_cache[key]
        codes = [self.codes[ip] for ip in ips if ip in self.codes]
        keep = np.isin(self.ip, codes)
        groups = {}
        for code, stamp in zip(self.day[keep].tolist(), self.t0[keep].tolist()):
            entry = groups.get(code)
            if entry is None:
                groups[code] = [1, stamp, stamp]
            else:
                entry[0] += 1
                entry[1] = min(entry[1], stamp)
                entry[2] = max(entry[2], stamp)
        # SQLite orders NULL first ascending, so last for DESC.
        ordered = sorted(groups, key=lambda c: (self.days[c] is not None, self.days[c] or ''), reverse=True)
        result = [dict(day=self.days[c], reads=groups[c][0], first=groups[c][1], last=groups[c][2]) for c in ordered]
        with self._lock:
            self._days_cache[key] = result
        return result


class SnapReadIndex:
    """Incrementally updated :class:`Snapshot` of the ``snap_read`` manifest.

    Uses its own short read-only connection, so building never holds the
    shared reader's lock. One refresh runs at a time; callers share it.
    """

    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._snapshot = None
        self.rebuilds = 0  # full scans, for tests and diagnostics

    def _connect(self):
        connection = sqlite3.connect(self.db_path.resolve().as_uri() + '?mode=ro', uri=True,
                                     timeout=15, isolation_level=None)
        connection.execute('PRAGMA query_only=ON')
        return connection

    @staticmethod
    def _ip(connection, row_id):
        try:
            with connection.blobopen('shards', 'meta', row_id, readonly=True) as blob:
                value = ip_from_prefix(blob.read(PREFIX_BYTES))
            if value is not None:
                return value
        except sqlite3.Error:
            pass  # NULL or non-text meta: the SQL lookup decides
        found = connection.execute("SELECT json_extract(meta,'$.ip') FROM shards WHERE id=?", (row_id,)).fetchone()
        return found[0] if found else None

    def snapshot(self, force=False):
        with self._lock:
            old = None if force else self._snapshot
            connection = self._connect()
            try:
                connection.execute('BEGIN')  # one read snapshot for every statement below
                count, max_id = connection.execute(
                    "SELECT COUNT(*), MAX(id) FROM shards WHERE stream='snap_read'").fetchone()
                if old is not None and old.generation == (count, max_id):
                    return old
                query = "SELECT id, t0, date(t0,'unixepoch') FROM shards WHERE stream='snap_read'"
                rows = []
                if old is not None and old.generation[1] is not None:
                    rows = connection.execute(query + ' AND id > ? ORDER BY id', (old.generation[1],)).fetchall()
                    if old.ids.size + len(rows) != count:
                        old = None  # A deleted row cannot be patched out incrementally.
                else:
                    old = None
                if old is None:
                    self.rebuilds += 1
                    rows = connection.execute(query + ' ORDER BY id').fetchall()
                ip_codes = {v: k for k, v in enumerate(old.ips)} if old is not None else {}
                day_codes = {v: k for k, v in enumerate(old.days)} if old is not None else {}
                ip_new = np.empty(len(rows), dtype=np.int32)
                day_new = np.empty(len(rows), dtype=np.int32)
                for n, (row_id, _, day) in enumerate(rows):
                    ip_new[n] = ip_codes.setdefault(self._ip(connection, row_id), len(ip_codes))
                    day_new[n] = day_codes.setdefault(day, len(day_codes))
                connection.execute('COMMIT')
            finally:
                connection.close()
            ids = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
            t0 = np.fromiter((r[1] for r in rows), dtype=np.float64, count=len(rows))
            if old is not None:
                ids, t0 = np.concatenate([old.ids, ids]), np.concatenate([old.t0, t0])
                ip_new, day_new = np.concatenate([old.ip, ip_new]), np.concatenate([old.day, day_new])
            self._snapshot = Snapshot((count, max_id), ids, t0, ip_new, day_new,
                                      tuple(sorted(ip_codes, key=ip_codes.get)),
                                      tuple(sorted(day_codes, key=day_codes.get)))
            return self._snapshot
