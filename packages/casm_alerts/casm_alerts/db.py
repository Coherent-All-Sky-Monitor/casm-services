"""SQLite store: every notice with its decision, the Slack outbox, the read positions.

A notice, its queued posts and the next read position are written in one
transaction, so a crash neither loses a notice nor handles one twice.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS notices (
  id INTEGER PRIMARY KEY,
  topic TEXT NOT NULL, partition INTEGER NOT NULL, offset INTEGER NOT NULL,
  issued_utc TEXT NOT NULL,          -- when GCN received it (Kafka timestamp)
  stored_utc TEXT NOT NULL,
  event_key TEXT, source TEXT, event_id TEXT, alert_type TEXT, stage TEXT, test INTEGER,
  event_utc TEXT, ra_deg REAL, dec_deg REAL, err_deg REAL, snr REAL, dm REAL, known_source TEXT,
  far_per_yr REAL, p_ns REAL,
  alt_deg REAL, az_deg REAL, beam INTEGER, beam_sep_deg REAL, sky_fraction REAL, area90_deg2 REAL,
  rule_pass INTEGER,                 -- the rules alone, also for test notices
  reason TEXT,
  outcome TEXT NOT NULL,             -- post | reply | rejected | test | stale | unchanged | parse_error
  raw TEXT,
  UNIQUE (topic, partition, offset));
CREATE INDEX IF NOT EXISTS notices_event ON notices (event_key);
CREATE INDEX IF NOT EXISTS notices_time ON notices (event_utc);
CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY,
  event_key TEXT NOT NULL,
  kind TEXT NOT NULL,                -- main | reply | copy (to #candidates) | ops
  text TEXT NOT NULL, broadcast INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,              -- pending | sent | dry_run | failed
  created_utc TEXT NOT NULL, sent_utc TEXT, channel TEXT, ts TEXT,
  attempts INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL DEFAULT 0, error TEXT);
CREATE INDEX IF NOT EXISTS posts_event ON posts (event_key);
CREATE TABLE IF NOT EXISTS offsets (
  topic TEXT NOT NULL, partition INTEGER NOT NULL, next_offset INTEGER NOT NULL,
  PRIMARY KEY (topic, partition));
"""


def connect(path: str | Path) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


def insert(con: sqlite3.Connection, table: str, row: dict) -> int:
    cols = ", ".join(row)
    return con.execute(f"INSERT INTO {table} ({cols}) VALUES ({', '.join('?' * len(row))})",
                       list(row.values())).lastrowid
