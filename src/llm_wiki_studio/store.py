"""SQLite persistence for the authoritative structured memory."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from llm_wiki_studio.models import Correction, Evidence, Fact, Question, StoredRecord, Topic

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS records_kind ON records(kind);
"""


class RecordStore:
    """Stores each record as validated JSON keyed by its deterministic id."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.executescript(SCHEMA)
        self._lock = threading.Lock()

    def insert_if_absent(self, record: StoredRecord) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO records (id, kind, data) VALUES (?, ?, ?)",
                (record.id, record.kind, record.model_dump_json()),
            )
            return cur.rowcount == 1

    def put_many(self, *records: StoredRecord) -> None:
        """Insert or replace records atomically."""
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO records (id, kind, data) VALUES (?, ?, ?)",
                [(r.id, r.kind, r.model_dump_json()) for r in records],
            )

    def get[T: (Evidence, Fact, Question, Correction, Topic)](
        self, cls: type[T], record_id: str
    ) -> T | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM records WHERE id = ? AND kind = ?", (record_id, cls.kind)
            ).fetchone()
        return cls.model_validate_json(row[0]) if row else None

    def all[T: (Evidence, Fact, Question, Correction, Topic)](self, cls: type[T]) -> list[T]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM records WHERE kind = ? ORDER BY rowid", (cls.kind,)
            ).fetchall()
        return [cls.model_validate_json(row[0]) for row in rows]
