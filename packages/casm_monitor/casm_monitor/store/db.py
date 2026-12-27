"""The monitor store: a thin, explicit wrapper over one SQLite file.

The collector process opens it read-write, the job worker opens it read-write
(jobs table only), and the web process opens two handles: a read-only one for
every GET and a narrow read-write one used solely to submit/cancel jobs and to
append events.

All methods are safe to call from several threads of one process (the collector
runs its collectors in a thread pool), guarded by one lock around a single
connection.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from .schema import SCHEMA, SCHEMA_VERSION

JobState = str
Severity = str


def _jdump(obj: Any) -> str | None:
    return None if obj is None else json.dumps(obj, default=str)


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _jload(text: Any) -> Any:
    if text is None or text == "":
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


class Store:
    """SQLite-backed history store."""

    def __init__(
        self,
        db_path: str | os.PathLike[str],
        *,
        read_only: bool = False,
        store_root: str | os.PathLike[str] | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.db_path = Path(db_path)
        self.read_only = read_only
        self.store_root = Path(store_root) if store_root is not None else self.db_path.parent
        self._lock = threading.Lock()

        if read_only:
            uri = f"file:{self.db_path}?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True, timeout=timeout, check_same_thread=False)
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.db_path), timeout=timeout, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if not read_only:
            with self._lock:
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
                self._conn.executescript(SCHEMA)
                self._migrate()
                self._conn.execute(
                    "INSERT OR REPLACE INTO store_meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
                self._conn.commit()

    def _migrate(self) -> None:
        """Add columns a live store predates (``CREATE TABLE IF NOT EXISTS``
        never alters an existing table).

        Only additive column adds: the service is running against a store that
        already holds M0-M3 history, so a schema bump must not require a
        rebuild. Called with ``self._lock`` held, inside ``__init__``'s
        transaction.
        """
        have = {
            str(r["name"])
            for r in self._conn.execute("PRAGMA table_info(uploads)").fetchall()
        }
        for name, ddl in (
            ("state", "ALTER TABLE uploads ADD COLUMN state TEXT NOT NULL DEFAULT 'started'"),
            ("auth_id", "ALTER TABLE uploads ADD COLUMN auth_id INTEGER"),
            ("registry", "ALTER TABLE uploads ADD COLUMN registry TEXT"),
            ("hashes", "ALTER TABLE uploads ADD COLUMN hashes TEXT"),
        ):
            if name not in have:
                self._conn.execute(ddl)

    # -- lifecycle ------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- low level ------------------------------------------------------
    def query(self, sql: str, args: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(args)).fetchall()

    def execute(self, sql: str, args: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(args))
            self._conn.commit()
            return cur

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> int:
        """One statement over many rows in ONE transaction; returns the count.

        A collector that ingests a batch (the search tailer inserts a whole
        gulp of candidate rows per tick) must not pay a commit per row: at 40k
        rows that is 40k fsyncs. Empty input is a no-op, not an empty commit.
        """
        payload = [tuple(row) for row in rows]
        if not payload:
            return 0
        with self._lock:
            self._conn.executemany(sql, payload)
            self._conn.commit()
        return len(payload)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One ``BEGIN IMMEDIATE`` transaction spanning several statements.

        Yields the raw connection (already holding ``self._lock``, which is
        not reentrant, so the body must call ``conn.execute``/``executemany``
        directly rather than going back through ``Store.execute`` et al.).
        Commits on a clean exit, rolls back and re-raises on any exception --
        the caller's writes (e.g. candidate rows, a binned histogram upsert
        and the byte watermark that made them possible) either all land or
        none do, so a failure never leaves the watermark ahead of what is
        actually stored.
        """
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except Exception:
                self._conn.rollback()
                raise
            else:
                self._conn.commit()

    # -- scalars --------------------------------------------------------
    def put_scalar(
        self,
        name: str,
        value: float | int | str | None,
        *,
        ts: float | None = None,
        tags: dict[str, Any] | None = None,
    ) -> None:
        self.put_scalars([(name, value, tags)], ts=ts)

    def put_scalars(
        self,
        rows: Iterable[tuple[str, float | int | str | None, dict[str, Any] | None]],
        *,
        ts: float | None = None,
    ) -> None:
        t = time.time() if ts is None else ts
        payload = [(t, name, _jdump(tags), value) for name, value, tags in rows]
        if not payload:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT INTO scalars (ts, name, tags, value) VALUES (?, ?, ?, ?)", payload
            )
            self._conn.commit()

    def latest_scalar(self, name: str) -> dict[str, Any] | None:
        rows = self.query(
            "SELECT ts, name, tags, value FROM scalars WHERE name = ? ORDER BY ts DESC, rowid DESC LIMIT 1",
            (name,),
        )
        if not rows:
            return None
        r = rows[0]
        return {"ts": r["ts"], "name": r["name"], "tags": _jload(r["tags"]), "value": r["value"]}

    def latest_scalars(self) -> dict[str, dict[str, Any]]:
        """Newest row per name by (ts, rowid), matching ``latest_scalar``.

        Walk distinct names with index seeks, then seek each name's last row.
        GROUP BY / DISTINCT would scan every retained historical sample on
        each status poll. This uses the existing (name, ts) index without a
        schema change, cached values or a freshness window that drops old keys.
        """
        rows = self.query(
            "WITH RECURSIVE names(name) AS ("
            "SELECT MIN(name) FROM scalars UNION ALL "
            "SELECT (SELECT MIN(name) FROM scalars WHERE name > names.name) "
            "FROM names WHERE name IS NOT NULL) "
            "SELECT s.ts, s.name, s.tags, s.value FROM names "
            "JOIN scalars s ON s.rowid = ("
            "SELECT rowid FROM scalars WHERE name = names.name "
            "ORDER BY ts DESC, rowid DESC LIMIT 1)"
        )
        return {
            r["name"]: {
                "ts": r["ts"],
                "name": r["name"],
                "tags": _jload(r["tags"]),
                "value": r["value"],
            }
            for r in rows
        }

    def series(
        self,
        name: str,
        *,
        t0: float | None = None,
        t1: float | None = None,
        max_points: int = 2000,
    ) -> tuple[list[float], list[Any]]:
        """Time series for one scalar, decimated to at most ``max_points``.

        Decimation is a uniform stride, applied in SQL so we never pull every
        matching row into Python just to throw most of them away. The last
        point is always kept, so a plotted trend keeps its endpoints.
        """
        where_sql = " WHERE name = ?"
        args: list[Any] = [name]
        if t0 is not None:
            where_sql += " AND ts >= ?"
            args.append(t0)
        if t1 is not None:
            where_sql += " AND ts <= ?"
            args.append(t1)

        count_rows = self.query(f"SELECT COUNT(*) AS n FROM scalars{where_sql}", args)
        n = int(count_rows[0]["n"]) if count_rows else 0
        if n == 0:
            return [], []

        if max_points <= 0 or n <= max_points:
            rows = self.query(f"SELECT ts, value FROM scalars{where_sql} ORDER BY ts ASC", args)
            return [r["ts"] for r in rows], [r["value"] for r in rows]

        stride = (n + max_points - 1) // max_points
        sql = (
            "SELECT ts, value FROM ("
            f"  SELECT ts, value, ROW_NUMBER() OVER (ORDER BY ts ASC) AS rn FROM scalars{where_sql}"
            ") WHERE (rn - 1) % ? = 0 OR rn = ? ORDER BY ts ASC"
        )
        rows = self.query(sql, [*args, stride, n])
        return [r["ts"] for r in rows], [r["value"] for r in rows]

    # -- events ---------------------------------------------------------
    def add_event(
        self,
        kind: str,
        *,
        severity: Severity = "info",
        subject: str | None = None,
        detail: dict[str, Any] | None = None,
        ts: float | None = None,
    ) -> int:
        if severity not in ("info", "warn", "error"):
            raise ValueError(f"bad severity {severity!r}")
        t = time.time() if ts is None else ts
        cur = self.execute(
            "INSERT INTO events (ts, kind, severity, subject, detail) VALUES (?, ?, ?, ?, ?)",
            (t, kind, severity, subject, _jdump(detail)),
        )
        return int(cur.lastrowid or 0)

    def events(
        self,
        *,
        since: float | None = None,
        kind: str | None = None,
        severity: Severity | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        sql = "SELECT id, ts, kind, severity, subject, detail FROM events WHERE 1=1"
        args: list[Any] = []
        if since is not None:
            sql += " AND ts > ?"
            args.append(since)
        if kind:
            # Prefix match: the Events page filters as the operator types.
            sql += " AND kind LIKE ? || '%'"
            args.append(kind)
        if severity:
            sql += " AND severity = ?"
            args.append(severity)
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        args.append(int(limit))
        return [
            {
                "id": r["id"],
                "ts": r["ts"],
                "kind": r["kind"],
                "severity": r["severity"],
                "subject": r["subject"],
                "detail": _jload(r["detail"]),
            }
            for r in self.query(sql, args)
        ]

    # -- watermarks -----------------------------------------------------
    def get_watermark(self, stream: str, key: str, default: Any = None) -> Any:
        rows = self.query(
            "SELECT value FROM watermarks WHERE stream = ? AND key = ?", (stream, key)
        )
        if not rows:
            return default
        return _jload(rows[0]["value"])

    def set_watermark(self, stream: str, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO watermarks (stream, key, value) VALUES (?, ?, ?) "
            "ON CONFLICT(stream, key) DO UPDATE SET value = excluded.value",
            (stream, key, _jdump(value)),
        )

    # -- collector heartbeat -------------------------------------------
    def heartbeat_ok(self, name: str, ts: float | None = None) -> None:
        t = time.time() if ts is None else ts
        self.execute(
            "INSERT INTO collector_heartbeat (name, last_ok) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET last_ok = excluded.last_ok",
            (name, t),
        )

    def heartbeat_err(self, name: str, err: str, ts: float | None = None) -> None:
        t = time.time() if ts is None else ts
        self.execute(
            "INSERT INTO collector_heartbeat (name, last_err, last_err_ts) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET last_err = excluded.last_err, "
            "last_err_ts = excluded.last_err_ts",
            (name, err[:2000], t),
        )

    def heartbeats(self) -> dict[str, dict[str, Any]]:
        return {
            r["name"]: {
                "last_ok": r["last_ok"],
                "last_err": r["last_err"],
                "last_err_ts": r["last_err_ts"],
            }
            for r in self.query("SELECT name, last_ok, last_err, last_err_ts FROM collector_heartbeat")
        }

    # -- shards (manifest side; writing lives in shards.py) -------------
    def register_shard(
        self,
        *,
        stream: str,
        t0: float,
        t1: float,
        path: str,
        dtype: str,
        shape: Sequence[int],
        meta: dict[str, Any] | None,
        committed_ts: float | None = None,
    ) -> int:
        cur = self.execute(
            "INSERT INTO shards (stream, t0, t1, path, dtype, shape, meta, committed_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                stream,
                t0,
                t1,
                path,
                dtype,
                json.dumps(list(shape)),
                _jdump(meta),
                time.time() if committed_ts is None else committed_ts,
            ),
        )
        return int(cur.lastrowid or 0)

    def list_shards(
        self,
        stream: str | None = None,
        *,
        t0: float | None = None,
        t1: float | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return committed shards only. An unpublished temp directory has no row."""
        sql = (
            "SELECT id, stream, t0, t1, path, dtype, shape, meta, committed_ts FROM shards WHERE 1=1"
        )
        args: list[Any] = []
        if stream:
            sql += " AND stream = ?"
            args.append(stream)
        if t0 is not None:
            sql += " AND t1 >= ?"
            args.append(t0)
        if t1 is not None:
            sql += " AND t0 <= ?"
            args.append(t1)
        sql += " ORDER BY t0 ASC, id ASC"
        if limit:
            sql += " LIMIT ?"
            args.append(int(limit))
        return [
            {
                "id": r["id"],
                "stream": r["stream"],
                "t0": r["t0"],
                "t1": r["t1"],
                "path": r["path"],
                "dtype": r["dtype"],
                "shape": _jload(r["shape"]),
                "meta": _jload(r["meta"]) or {},
                "committed_ts": r["committed_ts"],
            }
            for r in self.query(sql, args)
        ]

    def shard_state(self, stream: str, t0: float, t1: float) -> list[tuple[Any, ...]]:
        """What list_shards would read, not decoded: equal while no listed shard changed.
        A tenth of its cost, so a caller can keep a decoded list and check it here."""
        return [
            tuple(r)
            for r in self.query(
                "SELECT id, t0, t1, path, dtype, shape, meta, committed_ts FROM shards"
                " WHERE stream = ? AND t1 >= ? AND t0 <= ? ORDER BY t0 ASC, id ASC",
                (stream, t0, t1),
            )
        ]

    def shard_counts(self) -> dict[str, int]:
        return {
            r["stream"]: r["n"]
            for r in self.query("SELECT stream, COUNT(*) AS n FROM shards GROUP BY stream")
        }

    # -- jobs -----------------------------------------------------------
    def submit_job(self, kind: str, params: dict[str, Any] | None = None) -> int:
        cur = self.execute(
            "INSERT INTO jobs (kind, params, state, created) VALUES (?, ?, 'queued', ?)",
            (kind, _jdump(params or {}), time.time()),
        )
        return int(cur.lastrowid or 0)

    def submit_job_atomic(
        self,
        kind: str,
        params: dict[str, Any] | None = None,
        *,
        refuse_if_pending: bool = True,
        lease: tuple[str, str] | None = None,
        rate_limit: tuple[str, str, float] | None = None,
        claim_slot: tuple[str, str, float] | None = None,
        require_slot: bool = False,
        stamp: Sequence[tuple[str, str, Any]] = (),
        now: float | None = None,
    ) -> tuple[int | None, dict[str, Any] | None]:
        """Check the guards, stamp the watermarks and insert the job in ONE
        ``BEGIN IMMEDIATE`` transaction; returns ``(job_id, None)`` or
        ``(None, refusal)``.

        This exists because "may I?" and "then do it" as separate transactions
        is a race: two clicks (or a click and the scheduler) both passed the
        checks and both enqueued a read, which the one-reader-at-a-time rule
        forbids. SQLite serialises writers, so of two callers racing here
        exactly one commits and the other sees the first one's effects.

        Guards, in the order the caller cares about:

        * ``refuse_if_pending``: a job of the same ``kind`` is queued/running;
        * ``lease``: ``(stream, key)`` of a lease watermark
          (``{"expires": ...}``, see :mod:`casm_monitor.jobs.snap_read`): a live
          lease means the work is already running;
        * ``rate_limit``: ``(stream, key, min_interval_s)`` refuses while that
          timestamp watermark is younger than ``min_interval_s``;
        * ``claim_slot``: ``(stream, key, min_interval_s)`` of a shared slot
          (the hourly the SNAP gateway contact). It is claimed (stamped with ``now``)
          when it is free; when it is not, the submit is refused only if
          ``require_slot`` is set, otherwise it proceeds without re-claiming.

        ``stamp`` is applied only on success, so a refused call writes nothing.
        """
        t = time.time() if now is None else now
        refusal: dict[str, Any] | None = None
        job_id: int | None = None

        def _watermark(stream: str, key: str) -> Any:
            row = self._conn.execute(
                "SELECT value FROM watermarks WHERE stream = ? AND key = ?", (stream, key)
            ).fetchone()
            return None if row is None else _jload(row["value"])

        def _set(stream: str, key: str, value: Any) -> None:
            self._conn.execute(
                "INSERT INTO watermarks (stream, key, value) VALUES (?, ?, ?) "
                "ON CONFLICT(stream, key) DO UPDATE SET value = excluded.value",
                (stream, key, _jdump(value)),
            )

        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                if refuse_if_pending:
                    row = self._conn.execute(
                        "SELECT id, state FROM jobs WHERE kind = ? "
                        "AND state IN ('queued', 'running') ORDER BY id DESC LIMIT 1",
                        (kind,),
                    ).fetchone()
                    if row is not None:
                        refusal = {
                            "reason": "pending",
                            "job_id": int(row["id"]),
                            "state": str(row["state"]),
                            "retry_after_s": 10,
                        }
                if refusal is None and lease is not None:
                    holder = _watermark(*lease)
                    if isinstance(holder, dict):
                        try:
                            expires = float(holder.get("expires") or 0.0)
                        except (TypeError, ValueError):
                            expires = 0.0
                        if expires > t:
                            refusal = {
                                "reason": "locked",
                                "holder": holder.get("holder"),
                                "retry_after_s": max(1, int(round(expires - t))),
                            }
                if refusal is None and rate_limit is not None:
                    stream, key, min_interval = rate_limit
                    last = _as_float(_watermark(stream, key))
                    if last is not None and t - last < float(min_interval):
                        refusal = {
                            "reason": "rate_limited",
                            "age_s": round(t - last, 1),
                            "min_interval_s": float(min_interval),
                            "retry_after_s": max(1, int(round(float(min_interval) - (t - last)))),
                        }
                if refusal is None and claim_slot is not None:
                    stream, key, min_interval = claim_slot
                    last = _as_float(_watermark(stream, key))
                    if last is None or t - last >= float(min_interval):
                        _set(stream, key, t)
                    elif require_slot:
                        refusal = {
                            "reason": "slot_taken",
                            "slot": f"{stream}/{key}",
                            "age_s": round(t - last, 1),
                            "retry_after_s": max(
                                1, int(round(float(min_interval) - (t - last)))
                            ),
                        }
                if refusal is None:
                    for stream, key, value in stamp:
                        _set(stream, key, value)
                    cur = self._conn.execute(
                        "INSERT INTO jobs (kind, params, state, created) VALUES (?, ?, 'queued', ?)",
                        (kind, _jdump(params or {}), t),
                    )
                    job_id = int(cur.lastrowid or 0)
                    self._conn.commit()
                else:
                    self._conn.rollback()
            except Exception:
                self._conn.rollback()
                raise
        return job_id, refusal

    # -- upload authorizations ------------------------------------------
    def submit_upload_job_authorized(
        self,
        kind: str,
        *,
        build_tag: str,
        confirm_tag: str,
        stage_digest: str,
        note: str | None = None,
        save_defaults: bool = False,
        refuse_if_pending: bool = True,
        now: float | None = None,
    ) -> tuple[int | None, int | None, dict[str, Any] | None]:
        """Create a single-use upload authorization AND the job that may spend
        it, in ONE ``BEGIN IMMEDIATE`` transaction; returns
        ``(job_id, auth_id, refusal)``.

        The two must be atomic: an authorization with no job is a live
        capability nobody is watching, and a job with no authorization is a job
        that fails at run time for a reason the operator never saw. The job's
        params carry ONLY the authorization id (plus ``build_tag``, which the
        job list displays and the worker checks against the row). The worker
        reads the authorization row or derives values from disk to decide
        whether to upload
        (2026-09-09 security review, finding 1).
        """
        t = time.time() if now is None else now
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                if refuse_if_pending:
                    row = self._conn.execute(
                        "SELECT id, state FROM jobs WHERE kind = ? "
                        "AND state IN ('queued', 'running') ORDER BY id DESC LIMIT 1",
                        (kind,),
                    ).fetchone()
                    if row is not None:
                        self._conn.rollback()
                        return None, None, {
                            "reason": "pending",
                            "job_id": int(row["id"]),
                            "state": str(row["state"]),
                            "retry_after_s": 10,
                        }
                cur = self._conn.execute(
                    "INSERT INTO upload_authorizations "
                    "(build_tag, stage_digest, confirm_tag, note, save_defaults, created) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        str(build_tag),
                        str(stage_digest),
                        str(confirm_tag),
                        None if note is None else str(note),
                        1 if save_defaults else 0,
                        t,
                    ),
                )
                auth_id = int(cur.lastrowid or 0)
                cur = self._conn.execute(
                    "INSERT INTO jobs (kind, params, state, created) VALUES (?, ?, 'queued', ?)",
                    (
                        kind,
                        _jdump({"authorization_id": auth_id, "build_tag": str(build_tag)}),
                        t,
                    ),
                )
                job_id = int(cur.lastrowid or 0)
                self._conn.execute(
                    "UPDATE upload_authorizations SET job_id = ? WHERE id = ?", (job_id, auth_id)
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return job_id, auth_id, None

    def consume_upload_authorization(
        self, auth_id: int, *, now: float | None = None
    ) -> dict[str, Any] | None:
        """Spend an authorization exactly once; returns the row, or None.

        The UPDATE carries the ``consumed IS NULL`` predicate, so of any number
        of claimants (a replayed job, a hand-inserted row, two workers) exactly
        one sees ``rowcount == 1`` and gets the row back; every other one gets
        None and must refuse.
        """
        t = time.time() if now is None else now
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                cur = self._conn.execute(
                    "UPDATE upload_authorizations SET consumed = ? "
                    "WHERE id = ? AND consumed IS NULL",
                    (t, int(auth_id)),
                )
                if cur.rowcount != 1:
                    self._conn.rollback()
                    return None
                row = self._conn.execute(
                    "SELECT * FROM upload_authorizations WHERE id = ?", (int(auth_id),)
                ).fetchone()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        if row is None:
            return None
        out = dict(row)
        out["save_defaults"] = bool(out.get("save_defaults"))
        return out

    def upload_authorization(self, auth_id: int) -> dict[str, Any] | None:
        """The authorization row as it stands, consumed or not (read-only)."""
        rows = self.query("SELECT * FROM upload_authorizations WHERE id = ?", (int(auth_id),))
        if not rows:
            return None
        out = dict(rows[0])
        out["save_defaults"] = bool(out.get("save_defaults"))
        return out

    # -- weights upload audit -------------------------------------------
    def add_upload(
        self,
        build_tag: str,
        *,
        job_id: int | None = None,
        note: str | None = None,
        md5s: dict[str, str] | None = None,
        command: Sequence[str] | None = None,
        exit_code: int | None = None,
        output_tail: str | None = None,
        product_id: str | None = None,
        save_defaults: bool = False,
        scale: int | None = None,
        ib_scale: int | None = None,
        ts: float | None = None,
        state: str = "started",
        auth_id: int | None = None,
        registry: str | None = None,
        hashes: dict[str, Any] | None = None,
    ) -> int:
        """Record one Upload click (see the ``uploads`` table comment).

        Written whether the deploy tool succeeded or not, and written BEFORE
        the tool runs (``state='started'``, no exit code yet): the question the
        row answers is "who pushed which bytes, when, and what came back", and
        an upload whose worker died mid-push is exactly the case where that
        question matters most (2026-09-09 security review, finding 7).
        :meth:`update_upload` finalises it.
        """
        cur = self.execute(
            "INSERT INTO uploads (ts, build_tag, job_id, note, md5s, command, exit_code, "
            "output_tail, product_id, save_defaults, scale, ib_scale, state, auth_id, "
            "registry, hashes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                time.time() if ts is None else float(ts),
                str(build_tag),
                None if job_id is None else int(job_id),
                note,
                _jdump(md5s or {}),
                _jdump(list(command or [])),
                None if exit_code is None else int(exit_code),
                output_tail,
                product_id,
                1 if save_defaults else 0,
                None if scale is None else int(scale),
                None if ib_scale is None else int(ib_scale),
                str(state),
                None if auth_id is None else int(auth_id),
                registry,
                _jdump(hashes) if hashes is not None else None,
            ),
        )
        return int(cur.lastrowid or 0)

    def update_upload(
        self,
        upload_id: int,
        *,
        state: str,
        exit_code: int | None = None,
        output_tail: str | None = None,
        product_id: str | None = None,
        registry: str | None = None,
        hashes: dict[str, Any] | None = None,
    ) -> None:
        """Finalise the audit row that was written before the deploy tool ran.

        Only outcome fields move: ``ts``, ``command``, ``md5s`` and the
        pre-exec part of ``hashes`` were written before the push and are never
        rewritten into a different story than the one the row started with.
        """
        self.execute(
            "UPDATE uploads SET state = ?, exit_code = ?, output_tail = ?, "
            "product_id = COALESCE(?, product_id), registry = COALESCE(?, registry), "
            "hashes = COALESCE(?, hashes) WHERE id = ?",
            (
                str(state),
                None if exit_code is None else int(exit_code),
                output_tail,
                product_id,
                registry,
                _jdump(hashes) if hashes is not None else None,
                int(upload_id),
            ),
        )

    def uploads(self, *, build_tag: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM uploads"
        args: list[Any] = []
        if build_tag:
            sql += " WHERE build_tag = ?"
            args.append(build_tag)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        rows = []
        for r in self.query(sql, args):
            row = dict(r)
            row["md5s"] = _jload(row.get("md5s")) or {}
            row["command"] = _jload(row.get("command")) or []
            row["hashes"] = _jload(row.get("hashes")) or {}
            row["save_defaults"] = bool(row.get("save_defaults"))
            rows.append(row)
        return rows

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        rows = self.query("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return self._job_row(rows[0]) if rows else None

    def list_jobs(self, *, state: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM jobs"
        args: list[Any] = []
        if state:
            sql += " WHERE state = ?"
            args.append(state)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        return [self._job_row(r) for r in self.query(sql, args)]

    @staticmethod
    def _job_row(r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        d["params"] = _jload(d.get("params"))
        d["result"] = _jload(d.get("result"))
        return d

    def claim_next_job(
        self, worker: str | None = None, lease_s: float = 60.0,
        *, kinds: Sequence[str] | None = None,
    ) -> dict[str, Any] | None:
        """Atomically lease the oldest eligible job; leave other kinds queued.

        ``None`` accepts every kind; an empty sequence accepts none.
        """
        if kinds is not None and not kinds:
            return None
        sql = "SELECT id FROM jobs WHERE state = 'queued'"
        args = tuple(kinds or ())
        if kinds is not None:
            sql += " AND kind IN (" + ",".join("?" for _ in args) + ")"
        sql += " ORDER BY id ASC LIMIT 1"
        who = worker or f"{socket.gethostname()}:{os.getpid()}"
        now = time.time()
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute(sql, args).fetchone()
                if row is None:
                    self._conn.rollback()
                    return None
                job_id = int(row["id"])
                self._conn.execute(
                    "UPDATE jobs SET state = 'running', started = ?, lease_until = ?, worker = ? "
                    "WHERE id = ? AND state = 'queued'",
                    (now, now + lease_s, who, job_id),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job_row(row)

    def renew_lease(self, job_id: int, lease_s: float = 60.0) -> None:
        self.execute(
            "UPDATE jobs SET lease_until = ? WHERE id = ? AND state = 'running'",
            (time.time() + lease_s, job_id),
        )

    def set_job_log(self, job_id: int, log_path: str) -> None:
        self.execute("UPDATE jobs SET log_path = ? WHERE id = ?", (log_path, job_id))

    def finish_job(
        self,
        job_id: int,
        state: JobState,
        result: dict[str, Any] | None = None,
    ) -> None:
        if state not in ("done", "failed", "cancelled"):
            raise ValueError(f"bad terminal state {state!r}")
        self.execute(
            "UPDATE jobs SET state = ?, finished = ?, lease_until = NULL, result = ? WHERE id = ?",
            (state, time.time(), _jdump(result), job_id),
        )

    def cancel_job(self, job_id: int) -> str:
        """Cancel a job. Returns the resulting state, or '' if unknown.

        A queued job is cancelled outright; a running one is flipped to
        ``cancelled`` and the worker, which polls the state, kills the
        subprocess and stamps ``finished``.
        """
        job = self.get_job(job_id)
        if job is None:
            return ""
        if job["state"] in ("done", "failed", "cancelled"):
            return job["state"]
        if job["state"] == "queued":
            self.execute(
                "UPDATE jobs SET state = 'cancelled', finished = ?, result = ? WHERE id = ?",
                (time.time(), _jdump({"reason": "cancelled while queued"}), job_id),
            )
        else:
            self.execute("UPDATE jobs SET state = 'cancelled' WHERE id = ?", (job_id,))
        return "cancelled"

    def reconcile_orphaned_jobs(
        self, now: float | None = None, *, kinds: Sequence[str] | None = None,
    ) -> list[int]:
        """Fail expired jobs in this worker's scope, atomically with lease checks."""
        if kinds is not None and not kinds:
            return []
        t = time.time() if now is None else now
        sql = "SELECT id FROM jobs WHERE state = 'running' AND (lease_until IS NULL OR lease_until < ?)"
        args: list[Any] = [t]
        if kinds is not None:
            sql += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
            args.extend(kinds)
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                ids = [int(r["id"]) for r in self._conn.execute(sql, args).fetchall()]
                for job_id in ids:
                    self._conn.execute(
                        "UPDATE jobs SET state = 'failed', finished = ?, lease_until = NULL, result = ? "
                        "WHERE id = ?",
                        (t, _jdump({"reason": "orphaned"}), job_id),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        for job_id in ids:
            self.add_event(
                "job_orphaned",
                severity="warn",
                subject=f"job {job_id}",
                detail={"job_id": job_id, "reason": "orphaned"},
                ts=t,
            )
        return ids
