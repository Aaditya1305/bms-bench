"""I2C rows stored as column-wise blocks (schema "5-blocks", table i2c_blocks).

One database row holds up to BLOCK_ROWS consecutive I2C rows, encoded by
codec.encode_block. The newest ("open") block is rewritten at every flush, so
a crash loses at most the rows since the last flush, as before, while a full
block costs a few bytes a row instead of a database row each.

Rows come back in stored order (the order of the global `seq`).
"""
from __future__ import annotations

from datetime import datetime

from . import codec

BLOCK_ROWS = 512

DDL = """
    CREATE TABLE IF NOT EXISTS i2c_blocks (
        id INTEGER PRIMARY KEY,
        n INTEGER NOT NULL,
        seq0 INTEGER NOT NULL,
        seq1 INTEGER NOT NULL,
        t0_ms INTEGER NOT NULL,
        t1_ms INTEGER NOT NULL,
        data BLOB NOT NULL
    );
"""


def has_blocks(con) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='i2c_blocks'").fetchone() is not None


def count(con) -> int:
    return int(con.execute("SELECT COALESCE(SUM(n), 0) FROM i2c_blocks").fetchone()[0])


def max_seq(con) -> int:
    return int(con.execute("SELECT COALESCE(MAX(seq1), 0) FROM i2c_blocks").fetchone()[0])


def decode(data) -> list:
    """Rows of one block; a corrupt block gives no rows."""
    try:
        return codec.decode_block(data)
    except ValueError:
        return []


def row_ms(row: dict, default: float = 0.0) -> float:
    try:
        return datetime.fromisoformat(row["ts"]).timestamp() * 1000.0
    except (KeyError, TypeError, ValueError):
        return default


def iter_rows(con):
    """Every stored I2C row in order."""
    for (data,) in con.execute("SELECT data FROM i2c_blocks ORDER BY id"):
        yield from decode(data)


class BlockWriter:
    """Collects rows and writes them as blocks. Not thread safe: the Sink calls
    it with its database lock held."""

    def __init__(self, db):
        self.db = db
        self.entries: list = []
        self.rowid: int | None = None
        self.dirty = False
        self.t0 = self.t1 = self.s0 = self.s1 = 0

    def add(self, row: dict, ms: int) -> None:
        seq = row.get("seq")
        seq = seq if isinstance(seq, int) and not isinstance(seq, bool) else 0
        if not self.entries:
            self.t0, self.s0 = ms, seq
        self.t1, self.s1 = ms, max(seq, self.s1) if self.entries else seq
        self.entries.append((row, codec.block_fields(row)))
        self.dirty = True
        if len(self.entries) >= BLOCK_ROWS:
            self.write()

    def write(self) -> None:
        if not self.dirty:
            return
        data = codec.encode_block(self.entries)
        args = (len(self.entries), self.s0, self.s1, self.t0, self.t1, data)
        if self.rowid is None:
            self.rowid = self.db.execute(
                "INSERT INTO i2c_blocks(n, seq0, seq1, t0_ms, t1_ms, data) VALUES(?, ?, ?, ?, ?, ?)",
                args).lastrowid
        else:
            self.db.execute("UPDATE i2c_blocks SET n=?, seq0=?, seq1=?, t0_ms=?, t1_ms=?, data=? WHERE id=?",
                            args + (self.rowid,))
        self.dirty = False
        if len(self.entries) >= BLOCK_ROWS:        # full: the next row opens a new block
            self.entries, self.rowid = [], None
