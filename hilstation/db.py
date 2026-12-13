"""SQLite results store.

One database can hold many runs (a whole batch, several stations). WAL
mode and a busy timeout let parallel station processes write to the same
file.

Schema:
  runs(run_id PK, serial, batch_id, station_id, part, limits_rev, fw_version,
       started_utc, finished_utc, duration_s, result, first_fail, abort_reason,
       unit_params JSON, report_path)
  steps(run_id, step, seq, outcome, duration_s, message)
  measurements(run_id, step, name, attempt, value, text_value, lo, hi,
       expected, units, verdict, critical, final, t_utc)
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id        TEXT PRIMARY KEY,
    serial        TEXT NOT NULL,
    batch_id      TEXT,
    station_id    TEXT,
    part          TEXT,
    limits_rev    TEXT,
    fw_version    TEXT,
    started_utc   TEXT NOT NULL,
    finished_utc  TEXT,
    duration_s    REAL,
    result        TEXT NOT NULL DEFAULT 'RUNNING',
    first_fail    TEXT,
    abort_reason  TEXT,
    unit_params   TEXT,
    report_path   TEXT
);
CREATE TABLE IF NOT EXISTS steps (
    run_id      TEXT NOT NULL REFERENCES runs(run_id),
    step        TEXT NOT NULL,
    seq         INTEGER NOT NULL,
    outcome     TEXT NOT NULL,
    duration_s  REAL,
    message     TEXT,
    PRIMARY KEY (run_id, step)
);
CREATE TABLE IF NOT EXISTS measurements (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL REFERENCES runs(run_id),
    step        TEXT NOT NULL,
    name        TEXT NOT NULL,
    attempt     INTEGER NOT NULL,
    value       REAL,
    text_value  TEXT,
    lo          REAL,
    hi          REAL,
    expected    TEXT,
    units       TEXT,
    verdict     TEXT NOT NULL,
    critical    INTEGER NOT NULL,
    final       INTEGER NOT NULL,
    t_utc       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_meas_name ON measurements(name, final);
CREATE INDEX IF NOT EXISTS idx_runs_batch ON runs(batch_id);
"""


class ResultsDB:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # Several station processes write to one database during a batch.
        # WAL lets readers run alongside the writer; synchronous=NORMAL skips
        # the fsync on every commit (in WAL mode a power loss can drop the
        # last commits but cannot corrupt the file), so a write lock is held
        # for microseconds instead of a disk flush. On a host with heavy disk
        # I/O the per-commit fsync made other stations wait past the busy
        # timeout ("database is locked"); the timeout is generous as well.
        self.conn = sqlite3.connect(self.path, timeout=120.0)
        self.conn.row_factory = sqlite3.Row
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    @contextmanager
    def tx(self):
        try:
            yield self.conn
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    # -- writers ----------------------------------------------------------
    def start_run(self, run_id: str, serial: str, started_utc: str, *, batch_id=None,
                  station_id=None, part=None, limits_rev=None, unit_params=None) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO runs (run_id, serial, batch_id, station_id, part, limits_rev,"
                " started_utc, unit_params) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, serial, batch_id, station_id, part, limits_rev, started_utc,
                 json.dumps(unit_params, sort_keys=True) if unit_params is not None else None),
            )

    def finish_run(self, run_id: str, *, result: str, finished_utc: str, duration_s: float,
                   fw_version=None, first_fail=None, abort_reason=None, report_path=None) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE runs SET result=?, finished_utc=?, duration_s=?, fw_version=?,"
                " first_fail=?, abort_reason=?, report_path=? WHERE run_id=?",
                (result, finished_utc, duration_s, fw_version, first_fail, abort_reason,
                 report_path, run_id),
            )

    def add_step(self, run_id: str, step: str, seq: int, outcome: str, duration_s: float,
                 message: str = "") -> None:
        with self.tx() as c:
            c.execute(
                "INSERT OR REPLACE INTO steps (run_id, step, seq, outcome, duration_s, message)"
                " VALUES (?,?,?,?,?,?)",
                (run_id, step, seq, outcome, duration_s, message),
            )

    def add_measurement(self, run_id: str, m) -> None:
        """``m`` is a :class:`hilstation.results.Measurement`."""
        num = m.value if isinstance(m.value, (int, float)) and not isinstance(m.value, bool) \
            else None
        txt = None if num is not None else (None if m.value is None else str(m.value))
        with self.tx() as c:
            c.execute(
                "INSERT INTO measurements (run_id, step, name, attempt, value, text_value, lo,"
                " hi, expected, units, verdict, critical, final, t_utc)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, m.step, m.name, m.attempt, num, txt, m.lo, m.hi, m.expected, m.units,
                 m.verdict, int(m.critical), int(m.final), m.t_utc),
            )

    # -- readers ----------------------------------------------------------
    def runs(self, batch_id: str | None = None) -> list[dict]:
        q = "SELECT * FROM runs"
        args: tuple = ()
        if batch_id is not None:
            q += " WHERE batch_id=?"
            args = (batch_id,)
        return [dict(r) for r in self.conn.execute(q + " ORDER BY started_utc", args)]

    def run(self, run_id: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return dict(r) if r else None

    def steps(self, run_id: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM steps WHERE run_id=? ORDER BY seq", (run_id,))]

    def measurements(self, run_id: str | None = None, name: str | None = None,
                     final_only: bool = True, batch_id: str | None = None) -> list[dict]:
        q = ("SELECT m.*, r.serial, r.batch_id FROM measurements m"
             " JOIN runs r ON r.run_id = m.run_id WHERE 1=1")
        args: list = []
        if run_id is not None:
            q += " AND m.run_id=?"
            args.append(run_id)
        if name is not None:
            q += " AND m.name=?"
            args.append(name)
        if batch_id is not None:
            q += " AND r.batch_id=?"
            args.append(batch_id)
        if final_only:
            q += " AND m.final=1"
        q += " ORDER BY r.started_utc, m.id"
        return [dict(r) for r in self.conn.execute(q, args)]

    def close(self) -> None:
        self.conn.close()
