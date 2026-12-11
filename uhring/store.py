"""Local SQLite storage for ring records."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from .protocol import Record

DEFAULT_DB = Path.home() / ".uhring" / "ring.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    ring_serial      TEXT    NOT NULL,
    idx              INTEGER NOT NULL,
    ts               INTEGER NOT NULL,  -- unix seconds, UTC (best of ts_a/b/c)
    ts_a             INTEGER,
    ts_b             INTEGER,
    ts_c             INTEGER,
    hr               INTEGER,
    hrv              INTEGER,
    spo2             INTEGER,
    measurement_type INTEGER,
    skin_temp_max    REAL,
    skin_temp_min    REAL,
    activity         INTEGER,
    steps            INTEGER,
    stress           INTEGER,
    raw              TEXT    NOT NULL,  -- original 32 bytes, hex, for re-decoding later
    synced_at        INTEGER NOT NULL,
    PRIMARY KEY (ring_serial, ts, idx)
);
CREATE INDEX IF NOT EXISTS records_ts ON records (ts);

CREATE TABLE IF NOT EXISTS raw_frames (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ring_serial TEXT,
    received_at INTEGER NOT NULL,
    frame       TEXT NOT NULL,
    note        TEXT
);

CREATE TABLE IF NOT EXISTS sync_state (
    ring_serial   TEXT PRIMARY KEY,
    last_index    INTEGER,
    last_sync_at  INTEGER,
    device_info   TEXT
);
"""

_COLS = ("idx", "ts", "ts_a", "ts_b", "ts_c", "hr", "hrv", "spo2", "measurement_type", "skin_temp_max",
         "skin_temp_min", "activity", "steps", "stress", "raw")


class Store:
    def __init__(self, path: Path | str = DEFAULT_DB):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(records)")}
        if "ts_a" not in cols:  # databases created by v0.1.0
            self.db.execute("ALTER TABLE records ADD COLUMN ts_a INTEGER")
            self.db.commit()

    def close(self) -> None:
        self.db.close()

    def save_records(self, serial: str, records: list[Record]) -> int:
        now = int(time.time())
        before = self.db.total_changes
        self.db.executemany(
            f"INSERT OR IGNORE INTO records (ring_serial, {', '.join(_COLS)}, synced_at) "
            f"VALUES (?, {', '.join('?' * len(_COLS))}, ?)",
            [
                (serial, r.index, r.ts, r.ts_a, r.ts_b, r.ts_c, r.hr, r.hrv, r.spo2, r.measurement_type,
                 r.skin_temp_max, r.skin_temp_min, r.activity, r.steps, r.stress, r.raw, now)
                for r in records
            ],
        )
        self.db.commit()
        return self.db.total_changes - before

    def save_raw_frame(self, serial: str | None, frame: bytes, note: str | None = None) -> None:
        self.db.execute(
            "INSERT INTO raw_frames (ring_serial, received_at, frame, note) VALUES (?, ?, ?, ?)",
            (serial, int(time.time()), frame.hex(), note),
        )
        self.db.commit()

    def last_index(self, serial: str) -> int | None:
        row = self.db.execute("SELECT last_index FROM sync_state WHERE ring_serial = ?", (serial,)).fetchone()
        return row[0] if row else None

    def set_sync_state(self, serial: str, last_index: int | None, device_info: str) -> None:
        self.db.execute(
            "INSERT INTO sync_state (ring_serial, last_index, last_sync_at, device_info) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(ring_serial) DO UPDATE SET last_index = excluded.last_index, "
            "last_sync_at = excluded.last_sync_at, device_info = excluded.device_info",
            (serial, last_index, int(time.time()), device_info),
        )
        self.db.commit()

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM records").fetchone()[0]

    def time_range(self) -> tuple[int | None, int | None]:
        return self.db.execute("SELECT MIN(ts), MAX(ts) FROM records").fetchone()
