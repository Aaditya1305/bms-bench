"""Saved runs: list run folders, load one quickly from telemetry.sqlite3,
and read/write annotations."""
from __future__ import annotations

import heapq
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import blocks, codec
from .engine import Engine
from .replay import BackgroundJob

DB_NAME = "telemetry.sqlite3"
# by_type logs re-fed on load so threads, modules and crash evidence come back
REFEED_KINDS = ("MCU_PREVIOUS_SNAPSHOT_V1", "MCU_CRASH_V1", "MCU_FLOW_PREV_V1",
                "MCU_SCHED_PREV_V1", "THREAD_HEALTH_V1", "MODULE_HEALTH",
                "RAM_HEALTH", "MODEM_LOCAL_STATUS")


def _table(con) -> tuple[str, str]:
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return ("telemetry_v3", "payload_blob") if "telemetry_v3" in names else ("telemetry", "payload_json")


def decode_payload(value, compact: bool = False) -> dict:
    try:
        data = codec.decode(value) if compact else json.loads(value)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


@dataclass
class RunInfo:
    path: Path
    name: str
    started_at: str | None
    samples: int
    health: int
    incidents: int
    first_utc_s: float | None
    last_utc_s: float | None
    size_bytes: int
    has_raw: bool
    has_db: bool
    crashes: int
    source: str = ""

    @property
    def duration_s(self) -> float | None:
        if self.first_utc_s is None or self.last_utc_s is None:
            return None
        return self.last_utc_s - self.first_utc_s


def _ro(db: Path):
    """Read-only connection that is closed (not just committed) on exit."""
    return closing(sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5))


@contextmanager
def _rw(db: Path):
    """Read-write connection: commit on success, always close."""
    with closing(sqlite3.connect(db, timeout=5)) as con:
        with con:
            yield con


def run_info(d: Path) -> RunInfo:
    db = d / DB_NAME
    counts = {"sample": 0, "health": 0, "incident": 0}
    started = first = last = None
    source = ""
    if db.is_file():
        try:
            with _ro(db) as con:
                table, _payload = _table(con)
                compact = table == "telemetry_v3"
                for kind, n in con.execute(f"SELECT kind, COUNT(*) FROM {table} GROUP BY kind"):
                    counts[kind] = n
                meta = dict(con.execute("SELECT key, value FROM session_meta"))
                started = meta.get("started_at")
                source = meta.get("source", "")
                if compact:
                    lo, hi = con.execute("SELECT MIN(utc_ms), MAX(utc_ms) FROM telemetry_v3 WHERE kind='sample'").fetchone()
                else:
                    lo, hi = con.execute(
                        "SELECT MIN(json_extract(payload_json, '$.utc_ms')), "
                        "MAX(json_extract(payload_json, '$.utc_ms')) FROM telemetry "
                        "WHERE kind='sample'").fetchone()
                first = lo / 1000.0 if lo is not None else None
                last = hi / 1000.0 if hi is not None else None
        except sqlite3.Error:
            pass
    size = sum(p.stat().st_size for p in d.rglob("*") if p.is_file())
    return RunInfo(d, d.name, started, counts["sample"], counts["health"], counts["incident"],
                   first, last, size, (d / "raw.log").is_file(), db.is_file(),
                   len(list(d.glob("crash_*.json"))) + _diagnostic_crashes(db), source)


def _diagnostic_crashes(db: Path) -> int:
    try:
        with _ro(db) as con:
            return int(con.execute("SELECT COUNT(*) FROM diagnostics WHERE kind='crash'").fetchone()[0])
    except sqlite3.Error:
        return 0


def list_runs(out_dir) -> list[RunInfo]:
    """Run folders under out_dir, newest first."""
    base = Path(out_dir)
    if not base.is_dir():
        return []
    dirs = [d for d in base.iterdir() if d.is_dir() and d.name.startswith("run_")]
    return [run_info(d) for d in sorted(dirs, key=lambda p: p.name, reverse=True)]


def _records(con, table: str, payload_col: str, compact: bool):
    """(kind, row) in recorded order. I2C blocks are merged into the other rows
    by time, since UART and I2C samples feed one series."""
    if not (compact and blocks.has_blocks(con)):
        for kind, payload in con.execute(f"SELECT kind, {payload_col} FROM {table} ORDER BY id"):
            yield kind, decode_payload(payload, compact)
        return

    def telemetry():
        for ms, kind, payload in con.execute(f"SELECT received_ms, kind, {payload_col} FROM {table} ORDER BY id"):
            yield ms, kind, decode_payload(payload, compact)

    def i2c():
        ms = 0.0
        for row in blocks.iter_rows(con):
            ms = blocks.row_ms(row, ms)
            yield ms, "i2c", row

    for _ms, kind, row in heapq.merge(telemetry(), i2c(), key=lambda t: t[0]):
        yield kind, row


class LoadJob(BackgroundJob):
    """Load a run folder into an engine without reparsing raw.log."""

    def __init__(self, engine: Engine, run_dir):
        super().__init__()
        self.engine, self.run_dir = engine, Path(run_dir)
        self.rows = 0

    def work(self):
        eng = self.engine
        eng.mark_stopped("LOADING")
        db = self.run_dir / DB_NAME
        if not db.is_file():
            raise FileNotFoundError(f"{db} not found (use Open log on raw.log instead)")
        with _ro(db) as con:
            table, payload_col = _table(con)
            compact = table == "telemetry_v3"
            total = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if compact and blocks.has_blocks(con):
                total += blocks.count(con)
            total = total or 1
            for kind, row in _records(con, table, payload_col, compact):
                if self.cancel_evt.is_set():
                    break
                if kind == "sample":
                    eng.load_sample(row)
                elif kind == "i2c":
                    eng.load_i2c(row)
                elif kind == "health":
                    eng.load_health(row)
                elif kind == "incident":
                    eng.load_incident(row)
                elif kind == "flow":
                    eng.load_flow(row)
                self.rows += 1
                if not self.rows & 0x3FF:
                    self.progress = 0.95 * self.rows / total
            if compact:
                for boot_id, payload in con.execute(
                        "SELECT boot_id, payload_blob FROM diagnostics WHERE kind='crash' ORDER BY id"):
                    eng.load_crash(boot_id, decode_payload(payload, True))
        for kind in REFEED_KINDS:
            path = self.run_dir / "by_type" / f"{kind}.log"
            if self.cancel_evt.is_set() or not path.is_file():
                continue
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    eng.feed_line(line.rstrip("\r\n"), eng.now)
        self.progress = 1.0
        eng.mark_stopped("LOAD CANCELLED" if self.cancelled else f"LOADED {self.run_dir.name}")


def ensure_annotations(db: Path) -> None:
    with _rw(db) as con:
        con.execute("CREATE TABLE IF NOT EXISTS annotations (id INTEGER PRIMARY KEY, "
                    "axis TEXT NOT NULL, x REAL NOT NULL, text TEXT NOT NULL, "
                    "created_at TEXT NOT NULL)")


def add_annotation(run_dir, axis: str, x: float, text: str) -> dict:
    db = Path(run_dir) / DB_NAME
    ensure_annotations(db)
    created = datetime.now().astimezone().isoformat(timespec="seconds")
    with _rw(db) as con:
        cur = con.execute("INSERT INTO annotations(axis, x, text, created_at) VALUES(?, ?, ?, ?)",
                          (axis, float(x), text, created))
        return {"id": cur.lastrowid, "axis": axis, "x": float(x), "text": text,
                "created_at": created}


def read_annotations(run_dir) -> list[dict]:
    db = Path(run_dir) / DB_NAME
    if not db.is_file():
        return []
    try:
        with _ro(db) as con:
            rows = con.execute("SELECT id, axis, x, text, created_at FROM annotations ORDER BY x")
            return [dict(zip(("id", "axis", "x", "text", "created_at"), r)) for r in rows]
    except sqlite3.Error:
        return []


def delete_annotation(run_dir, ann_id: int) -> None:
    with _rw(Path(run_dir) / DB_NAME) as con:
        con.execute("DELETE FROM annotations WHERE id = ?", (int(ann_id),))
