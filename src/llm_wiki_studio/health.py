"""Health of the authority and of the state derived from it.

Authority is the record store plus the stored artifact HTML. Its defects (unreadable
records, references to records that do not exist, artifact files that are missing or no
longer match their recorded hash) cannot be repaired by a rebuild: they need a verified
backup. Everything else is derived: the vault projection, the engine's `SCHEMA.md`, index
state and link graph (`.llmwiki/`), and the memory-strength table in that graph. Drift
there is repaired by `llm-wiki-studio recover`, which rebuilds it from the authority.

Checking never writes and never constructs the engine, which would create, update or
repair what it opens. The vault is compared, file by file, with a fresh projection of the
records into a temporary directory; the index state is read as JSON and the link graph
through a read-only SQLite connection. Missing, unreadable or unsupported engine state is
reported as drift. The report holds counts, statuses and hashes, never record text,
names or ids.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from llm_wiki_studio.artifacts import ArtifactIntegrityError
from llm_wiki_studio.backup import BackupError, snapshot
from llm_wiki_studio.graph import compiled_key
from llm_wiki_studio.integrity import Records, reference_defects
from llm_wiki_studio.lifecycle import CHRONICLE, FOLDERS, held_captures, note_key
from llm_wiki_studio.memory import (
    CaptureStats,
    ConflictStats,
    NoteStats,
    RecallStats,
    capture_stats,
    note_stats,
)
from llm_wiki_studio.models import Artifact, ArtifactVersion, Capture, CompiledNote, Conflict
from llm_wiki_studio.studio import Studio

# The on-disk layout of llmwiki-harness 0.6, inspected without the engine.
SCHEMA_FILE = "SCHEMA.md"
INDEX_STATE = ".llmwiki/index_state.json"
GRAPH_DB = ".llmwiki/graph.db"
INDEXED_DIRS = (CHRONICLE, *FOLDERS.values())  # the engine's index covers these folders
RESTORE = (
    "Restore the authority from a verified backup into a new data directory "
    "(llm-wiki-studio restore); a rebuild cannot repair it."
)
RECOVER = (
    "Rebuild the derived vault, index and graph from the authority "
    "(llm-wiki-studio recover); memory strength is reset."
)
Derived = Literal["ok", "missing", "pending", "unknown"]


class AuthorityHealth(BaseModel):
    status: Literal["ok", "defect"]
    records: dict[str, int]  # readable records per kind
    captures: CaptureStats
    notes: NoteStats
    conflicts: ConflictStats
    artifacts: dict[str, int]
    defects: dict[str, int]  # defect code -> count
    sha256: str | None  # the backup manifest hash; None while the authority is defective


class VaultHealth(BaseModel):
    status: Literal["ok", "missing", "drift", "unknown"]
    expected: int  # files the records project
    missing: int
    unexpected: int
    changed: int


class IndexHealth(BaseModel):
    # "pending": present but behind the vault, refreshed on the next recall;
    # "missing" and "unknown" (unreadable or unsupported) are drift.
    status: Derived


class GraphHealth(BaseModel):
    status: Literal["ok", "missing", "pending", "drift", "unknown"]
    notes: int
    links: int
    expected_links: int  # current explicit links between existing notes, per the records
    dead_links: int
    orphans: int


class DerivedHealth(BaseModel):
    status: Literal["ok", "drift"]
    vault: VaultHealth
    index: IndexHealth
    graph: GraphHealth
    cache: Literal["disabled"] = "disabled"  # Studio runs the engine without its cache
    recall: RecallStats | None  # memory strength, kept in the engine's graph database


class Health(BaseModel):
    status: Literal["ok", "drift", "defect"]
    authority: AuthorityHealth
    derived: DerivedHealth
    actions: list[str]


def _authority(studio: Studio) -> tuple[AuthorityHealth, Records]:
    rows = studio.stock.store.rows()
    records = Records(rows)
    defects = reference_defects(records)
    for version in records.of(ArtifactVersion):
        try:
            if studio.stock.artifacts.read(version) is None:
                defects["artifact-file-missing"] += 1
        except ArtifactIntegrityError:
            defects["artifact-file-modified"] += 1
    sha256 = None
    if not defects:
        try:
            sha256 = snapshot(studio.stock, rows).sha256
        except BackupError:
            defects["record-unreadable"] += 1
    conflicts = Counter(c.status for c in records.of(Conflict))
    health = AuthorityHealth(
        status="defect" if defects else "ok",
        records={kind: len(found) for kind, found in sorted(records.by_kind.items())},
        captures=capture_stats(records.of(Capture), held_captures(records.of(Conflict))),
        notes=note_stats(records.of(CompiledNote)),
        conflicts=ConflictStats(
            open=conflicts["open"], applied=conflicts["applied"], stale=conflicts["stale"]
        ),
        artifacts={
            "artifacts": len(records.of(Artifact)),
            "versions": len(records.of(ArtifactVersion)),
        },
        defects=dict(sorted(defects.items())),
        sha256=sha256,
    )
    return health, records


def authority(studio: Studio) -> AuthorityHealth:
    """Only the authority: what `recover` checks before it rebuilds anything."""
    return _authority(studio)[0]


def _files(root: Path) -> dict[str, str]:
    """{relative path: SHA-256} of the projection files under `root`."""
    found = {}
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if path.is_file() and not rel.parts[0].startswith(".") and rel.as_posix() != SCHEMA_FILE:
            found[rel.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def _vault(studio: Studio) -> tuple[VaultHealth, dict[str, str]]:
    """The vault against a fresh projection; also the projected files, by hash."""
    root = studio.stock.wiki.vault_path
    with tempfile.TemporaryDirectory(prefix="llm-wiki-studio-health-") as tmp:
        try:
            studio.project_into(Path(tmp))
        except (ValueError, ValidationError):  # unreadable records cannot be projected
            unknown = VaultHealth(status="unknown", expected=0, missing=0, unexpected=0, changed=0)
            return unknown, {}
        expected = _files(Path(tmp))
    actual = _files(root) if root.is_dir() else {}
    missing = len(expected.keys() - actual.keys()) + (not (root / SCHEMA_FILE).is_file())
    unexpected = len(actual.keys() - expected.keys())
    changed = sum(1 for p in expected.keys() & actual.keys() if expected[p] != actual[p])
    status: Literal["ok", "missing", "drift", "unknown"] = "ok"
    if not root.is_dir():
        status = "missing"
    elif missing or unexpected or changed:
        status = "drift"
    health = VaultHealth(
        status=status,
        expected=len(expected) + 1,  # the projection plus the engine's SCHEMA.md
        missing=missing,
        unexpected=unexpected,
        changed=changed,
    )
    return health, actual


def _mtimes(root: Path, dirs: tuple[str, ...] | None = None) -> dict[str, float]:
    """{relative path: mtime} of the vault's Markdown files, as the engine scans them."""
    found = {}
    for path in root.rglob("*.md"):
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts) or rel.as_posix() == SCHEMA_FILE:
            continue
        if dirs is None or any(rel.as_posix().startswith(f"{d}/") for d in dirs):
            found[rel.as_posix()] = path.stat().st_mtime
    return found


def _index(root: Path) -> IndexHealth:
    state = root / INDEX_STATE
    if not state.is_file():
        return IndexHealth(status="missing")
    try:
        indexed = json.loads(state.read_text(encoding="utf-8"))
        if not isinstance(indexed, dict):
            raise ValueError("index state is not an object")
        behind = any(
            mtime > float(indexed.get(rel, 0)) for rel, mtime in _mtimes(root, INDEXED_DIRS).items()
        )
    except (ValueError, TypeError, OSError, UnicodeDecodeError):
        return IndexHealth(status="unknown")
    return IndexHealth(status="pending" if behind else "ok")


def _read_graph(root: Path) -> tuple[dict[str, float], list[tuple[str, str]], dict[str, int]]:
    """Tracked files, resolved edges and recall counts, read without writing anything."""
    uri = f"{(root / GRAPH_DB).as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        files = {str(p): float(m) for p, m in conn.execute("SELECT path, mtime FROM files")}
        edges = [
            (str(s), str(t))
            for s, t in conn.execute("SELECT source, target FROM edges WHERE resolved = 1")
        ]
        counts = {
            str(p): int(n) for p, n in conn.execute("SELECT path, recall_count FROM note_meta")
        }
    finally:
        conn.close()
    return files, edges, counts


def _graph(root: Path, notes: list[CompiledNote]) -> tuple[GraphHealth, RecallStats | None]:
    keys = {n.id for n in notes}
    links = {n.id: {note_key(name) for name in n.current.links} - {n.id} for n in notes}
    expected = {(s, t) for s, targets in links.items() for t in targets if t in keys}
    common = {
        "expected_links": len(expected),
        "dead_links": sum(len(targets - keys) for targets in links.values()),
        "orphans": len(keys - {t for _, t in expected}),
    }
    if not (root / GRAPH_DB).is_file():
        return GraphHealth(status="missing", notes=0, links=0, **common), None
    try:
        files, edges, counts = _read_graph(root)
    except sqlite3.Error:  # not a database, or not the engine's schema
        return GraphHealth(status="unknown", notes=0, links=0, **common), None
    recall = RecallStats(
        recalled_notes=sum(1 for n in counts.values() if n), total_recalls=sum(counts.values())
    )
    nodes = {k for path in files if (k := compiled_key(path))}
    resolved = {
        (s, compiled_key(t) or note_key(Path(t).stem))
        for source, t in edges
        if (s := compiled_key(source))
    }
    found = len(expected & resolved)
    vault = _mtimes(root)
    if vault.keys() != files.keys() or any(m > files[p] for p, m in vault.items()):
        status: Literal["ok", "pending", "drift"] = "pending"  # read on the next graph use
    else:
        status = "ok" if nodes == keys and expected <= resolved else "drift"
    return GraphHealth(status=status, notes=len(nodes), links=found, **common), recall


def check(studio: Studio) -> Health:
    authority, records = _authority(studio)
    ok = authority.status == "ok"
    root = studio.stock.wiki.vault_path
    vault, _ = _vault(studio)
    graph, recall = _graph(root, records.of(CompiledNote))
    index = _index(root)
    drift = (
        vault.status != "ok"
        or graph.status in ("missing", "drift", "unknown")
        or index.status in ("missing", "unknown")
    )
    derived = DerivedHealth(
        status="drift" if drift else "ok", vault=vault, index=index, graph=graph, recall=recall
    )
    actions = [RECOVER] if ok and drift else [] if ok else [RESTORE]
    return Health(
        status="ok" if ok and not drift else "drift" if ok else "defect",
        authority=authority,
        derived=derived,
        actions=actions,
    )
