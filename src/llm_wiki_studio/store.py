"""SQLite persistence for the authoritative structured memory."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from llm_wiki_studio.models import Stored

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    id TEXT NOT NULL,
    kind TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (kind, id)
);
"""


class RecordStore:
    """Stores each record as validated JSON keyed by (kind, deterministic id).

    The Studio server, its sync thread and the CLI may write concurrently, so the
    database runs in WAL mode and multi-step writes use `transaction()`.
    """

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            path, check_same_thread=False, isolation_level=None, timeout=30
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._lock = threading.RLock()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """One atomic write transaction across processes; nested calls join the outer one."""
        with self._lock:
            if self._conn.in_transaction:
                yield
                return
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def insert_if_absent(self, record: Stored) -> bool:
        with self.transaction():
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO records (id, kind, data) VALUES (?, ?, ?)",
                (record.id, record.kind, record.model_dump_json()),
            )
            return cur.rowcount == 1

    def put(self, *records: Stored) -> None:
        with self.transaction():
            self._conn.executemany(
                "INSERT OR REPLACE INTO records (id, kind, data) VALUES (?, ?, ?)",
                [(r.id, r.kind, r.model_dump_json()) for r in records],
            )

    def get[T: Stored](self, cls: type[T], record_id: str) -> T | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM records WHERE kind = ? AND id = ?", (cls.kind, record_id)
            ).fetchone()
        return cls.model_validate_json(row[0]) if row else None

    def all[T: Stored](self, cls: type[T]) -> list[T]:
        # ponytail: full-kind scans; add indexed columns once a kind holds many thousands.
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM records WHERE kind = ? ORDER BY rowid", (cls.kind,)
            ).fetchall()
        return [cls.model_validate_json(row[0]) for row in rows]
