"""SQLite storage. Every state change is a write, so an order resumes where it stopped."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    zone TEXT NOT NULL,
    client_name TEXT NOT NULL DEFAULT '',
    venue_name TEXT NOT NULL DEFAULT '',
    vibe TEXT NOT NULL DEFAULT '',
    musical_key TEXT NOT NULL DEFAULT '',
    tempo_bpm REAL,
    length_unit TEXT NOT NULL,          -- 's' or 'beats', one unit per order
    generative_on INTEGER NOT NULL,     -- 0 closes the Gemini lane (plan section 09, rule 01)
    target TEXT NOT NULL,               -- 'venue' or 'phone'
    notes TEXT NOT NULL DEFAULT '',
    -- House format, added 3 Dec 2026. Orders made before keep their old behaviour (stereo,
    -- no high-pass), so the defaults here are those; new orders always write them.
    channels INTEGER NOT NULL DEFAULT 2,
    highpass_hz REAL,
    highpass_slope INTEGER NOT NULL DEFAULT 12,
    pocket_json TEXT,
    factory_project TEXT NOT NULL DEFAULT '',
    factory_zone TEXT NOT NULL DEFAULT '',
    factory_lengths_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS cards (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    role TEXT NOT NULL,
    length_value REAL NOT NULL,
    length_samples INTEGER NOT NULL,
    pool_size INTEGER NOT NULL,
    target_lufs REAL NOT NULL,
    instruments TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    matches_factory INTEGER NOT NULL DEFAULT 0,
    UNIQUE(order_id, role)
);
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt TEXT NOT NULL,
    n_takes INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    simulated INTEGER NOT NULL,         -- 1 when the fake generator made it: nothing charged
    status TEXT NOT NULL,               -- queued, done, failed
    error TEXT
);
CREATE TABLE IF NOT EXISTS takes (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    order_id INTEGER NOT NULL REFERENCES orders(id),
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    sample_rate INTEGER NOT NULL,
    channels INTEGER NOT NULL,
    duration_s REAL NOT NULL,
    source_format TEXT NOT NULL,
    split_info_json TEXT,               -- splitter, model, settings and timings
    raw_path TEXT,                      -- the bytes as they came, when the take was lossy
    raw_sha256 TEXT,
    change_json TEXT,                   -- a Change asked of the take: new prompt, new takes
    status TEXT NOT NULL,               -- new, kept, tossed
    decided_by TEXT,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS splits (
    id INTEGER PRIMARY KEY,
    take_id INTEGER NOT NULL REFERENCES takes(id),
    stem_name TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    rms_dbfs REAL NOT NULL,
    hidden INTEGER NOT NULL,            -- near-silent stems are hidden from the ticket
    suggested_role TEXT,
    status TEXT NOT NULL,               -- new, ticked, unticked
    role TEXT,
    decided_by TEXT,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS loops (
    id INTEGER PRIMARY KEY,
    split_id INTEGER NOT NULL REFERENCES splits(id),
    order_id INTEGER NOT NULL REFERENCES orders(id),
    role TEXT NOT NULL,
    origin TEXT NOT NULL,               -- 'gemini' for this lane (engine manifest 1.1)
    path TEXT,
    sha256 TEXT,
    length_samples INTEGER,
    sample_rate INTEGER,
    channels INTEGER,
    readings_json TEXT,
    processing_json TEXT,
    status TEXT NOT NULL,               -- review, accepted, rejected, failed, changed
    error TEXT,
    parent_id INTEGER,                  -- the version this one was changed from (A of A and B)
    round INTEGER NOT NULL DEFAULT 0,   -- Change rounds behind this version
    settings_json TEXT,                 -- the conform settings used
    change_json TEXT,                   -- the Change that made this version
    decided_by TEXT,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    kind TEXT NOT NULL,                 -- take_audition, stem_pick, loop_review
    ref_id INTEGER NOT NULL,            -- batch id for take_audition, take id otherwise
    status TEXT NOT NULL,               -- open, done
    created_at TEXT NOT NULL,
    done_by TEXT,
    done_at TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,                 -- generate (network), split, conform_take (heavy)
    heavy INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,               -- queued, running, done, failed
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    not_before TEXT,                    -- a retry waits until this time
    progress REAL                       -- 0 to 1, where a step reports it (splits)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    person TEXT NOT NULL,
    order_id INTEGER,
    what TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);
-- Append-only: rows are inserted, never changed or removed (tests/test_rules.py checks).
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    loop_id INTEGER NOT NULL,
    entry_json TEXT NOT NULL
);
"""


MIGRATIONS = [("takes", "split_info_json", "TEXT"), ("jobs", "not_before", "TEXT"),
              ("takes", "raw_path", "TEXT"), ("takes", "raw_sha256", "TEXT"),
              ("batches", "error", "TEXT"),
              ("orders", "channels", "INTEGER NOT NULL DEFAULT 2"),
              ("orders", "highpass_hz", "REAL"),
              ("orders", "highpass_slope", "INTEGER NOT NULL DEFAULT 12"),
              ("orders", "pocket_json", "TEXT"),
              ("orders", "factory_project", "TEXT NOT NULL DEFAULT ''"),
              ("orders", "factory_zone", "TEXT NOT NULL DEFAULT ''"),
              ("orders", "factory_lengths_json", "TEXT NOT NULL DEFAULT '[]'"),
              ("cards", "matches_factory", "INTEGER NOT NULL DEFAULT 0"),
              ("jobs", "progress", "REAL"),
              ("loops", "parent_id", "INTEGER"),
              ("loops", "round", "INTEGER NOT NULL DEFAULT 0"),
              ("loops", "settings_json", "TEXT"),
              ("loops", "change_json", "TEXT"),
              ("takes", "change_json", "TEXT")]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today_prefix() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class Db:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.conn() as c:
            c.executescript(SCHEMA)
            # Columns added after a database was first made (stop 2).
            for table, column, decl in MIGRATIONS:
                have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
                if column not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def one(self, sql: str, *args: Any) -> sqlite3.Row | None:
        with self.conn() as c:
            return c.execute(sql, args).fetchone()

    def all(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        with self.conn() as c:
            return c.execute(sql, args).fetchall()

    def run(self, sql: str, *args: Any) -> int:
        with self.conn() as c:
            cur = c.execute(sql, args)
            return cur.lastrowid

    def event(self, person: str, what: str, order_id: int | None = None, **detail: Any) -> None:
        self.run(
            "INSERT INTO events(at, person, order_id, what, detail_json) VALUES (?,?,?,?,?)",
            now(),
            person,
            order_id,
            what,
            json.dumps(detail, sort_keys=True),
        )
