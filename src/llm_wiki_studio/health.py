"""Health of the authority and of the state derived from it.

Authority is the record store plus the stored artifact HTML. Its defects (unreadable
records, references to records that do not exist, artifact files that are missing or no
longer match their recorded hash) cannot be repaired by a rebuild: they need a verified
backup. Everything else is derived: the vault projection, the engine's index and link
graph inside it (`.llmwiki/`), and its memory-strength table. Drift there is repaired by
`llm-wiki-studio recover`, which rebuilds it from the authority.

Checking never writes: the vault is compared, file by file, with a fresh projection of
the records into a temporary directory, and the engine is opened only when the vault
exists. The report holds counts, statuses and hashes, never record text, names or ids.
"""

from __future__ import annotations

import hashlib
import tempfile
from collections import Counter
from pathlib import Path
from typing import Literal

from llmwiki.core.harness import ContextMemoryHarness
from pydantic import BaseModel, ValidationError

from llm_wiki_studio.artifacts import ArtifactIntegrityError
from llm_wiki_studio.backup import KINDS, BackupError, snapshot
from llm_wiki_studio.lifecycle import held_captures, note_key
from llm_wiki_studio.memory import (
    CaptureStats,
    ConflictStats,
    NoteStats,
    RecallStats,
    capture_stats,
    note_stats,
)
from llm_wiki_studio.models import (
    Artifact,
    ArtifactVersion,
    Capture,
    CompiledNote,
    Conflict,
    Stored,
)
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.wiki import engine_config

ENGINE_FILES = ("SCHEMA.md",)  # written by the engine itself, besides `.llmwiki/`
INDEX_STATE = ".llmwiki/index_state.json"  # llmwiki-harness 0.6 keeps its index state here
RESTORE = (
    "Restore the authority from a verified backup into a new data directory "
    "(llm-wiki-studio restore); a rebuild cannot repair it."
)
RECOVER = "Rebuild the derived vault, index and graph from the authority (llm-wiki-studio recover)."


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
    status: Literal["ok", "missing", "pending"]  # "pending": refreshed on the next recall


class GraphHealth(BaseModel):
    status: Literal["ok", "missing", "drift", "unknown"]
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


class _Records:
    """The readable records, by kind, and the count of unreadable ones."""

    def __init__(self, studio: Studio) -> None:
        self.by_kind: dict[str, list[Stored]] = {}
        self.unreadable = 0
        for kind, _, data in studio.stock.store.rows():
            cls = KINDS.get(kind)
            try:
                if cls is None:
                    raise ValueError(kind)
                self.by_kind.setdefault(kind, []).append(cls.model_validate_json(data))
            except (ValueError, ValidationError):
                self.unreadable += 1

    def of[T: Stored](self, cls: type[T]) -> list[T]:
        return [r for r in self.by_kind.get(cls.kind, []) if isinstance(r, cls)]


def _defects(studio: Studio, records: _Records) -> Counter[str]:
    found: Counter[str] = Counter()
    found["record-unreadable"] = records.unreadable
    captures = {c.id: c for c in records.of(Capture)}
    notes = {n.id: n for n in records.of(CompiledNote)}
    for note in notes.values():
        if sum(r.valid_to is None for r in note.revisions) != 1:
            found["note-timeline"] += 1
        if any(cid not in captures for r in note.revisions for cid in r.capture_ids):
            found["note-capture-missing"] += 1
    found["capture-note-missing"] = sum(
        any(k not in notes for k in c.note_ids) for c in captures.values()
    )
    for conflict in records.of(Conflict):
        target = notes.get(conflict.note_id)
        revisions = {r.id for r in target.revisions} if target else set()
        if (
            conflict.capture_id not in captures
            or conflict.revision_id not in revisions
            or (conflict.applied_revision_id and conflict.applied_revision_id not in revisions)
        ):
            found["conflict-reference-missing"] += 1
    versions = records.of(ArtifactVersion)
    for artifact in records.of(Artifact):
        own = {v.version: v for v in versions if v.artifact_id == artifact.id}
        latest = own.get(artifact.current_version)
        if sorted(own) != list(range(1, artifact.current_version + 1)) or (
            latest is None or latest.content_hash != artifact.current_hash
        ):
            found["artifact-version-missing"] += 1
    for version in versions:
        try:
            html = studio.stock.artifacts.content(version.artifact_id, version.version)
        except ArtifactIntegrityError:
            found["artifact-file-modified"] += 1
            continue
        if html is None:
            found["artifact-file-missing"] += 1
    return +found  # drops zero counts


def _authority(studio: Studio) -> tuple[AuthorityHealth, _Records]:
    records = _Records(studio)
    defects = _defects(studio, records)
    conflicts = Counter(c.status for c in records.of(Conflict))
    sha256 = None
    if not defects:
        try:
            sha256 = snapshot(studio.stock).sha256
        except BackupError:
            defects["record-unreadable"] += 1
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


def _files(root: Path) -> dict[str, str]:
    """{relative path: SHA-256} of the projection files under `root`."""
    found = {}
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if (
            path.is_file()
            and not rel.parts[0].startswith(".")
            and rel.as_posix() not in ENGINE_FILES
        ):
            found[rel.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def _vault(studio: Studio) -> VaultHealth:
    root = studio.stock.wiki.vault_path
    with tempfile.TemporaryDirectory(prefix="llm-wiki-studio-health-") as tmp:
        try:
            studio.project_into(Path(tmp))
        except (ValueError, ValidationError):  # unreadable records cannot be projected
            return VaultHealth(status="unknown", expected=0, missing=0, unexpected=0, changed=0)
        expected = _files(Path(tmp))
    actual = _files(root) if root.is_dir() else {}
    missing = len(expected.keys() - actual.keys())
    unexpected = len(actual.keys() - expected.keys())
    changed = sum(1 for p in expected.keys() & actual.keys() if expected[p] != actual[p])
    status: Literal["ok", "missing", "drift", "unknown"] = "ok"
    if not root.is_dir():
        status = "missing"
    elif missing or unexpected or changed:
        status = "drift"
    return VaultHealth(
        status=status,
        expected=len(expected),
        missing=missing,
        unexpected=unexpected,
        changed=changed,
    )


def _index(root: Path) -> IndexHealth:
    state = root / INDEX_STATE
    if not state.is_file():
        return IndexHealth(status="missing")
    built = state.stat().st_mtime
    files = (root / name for name in _files(root))
    return IndexHealth(status="pending" if any(p.stat().st_mtime > built for p in files) else "ok")


def _graph(studio: Studio, notes: list[CompiledNote], present: bool) -> GraphHealth:
    keys = {n.id for n in notes}
    expected = {
        (n.id, k) for n in notes for name in n.current.links if (k := note_key(name)) in keys
    } - {(k, k) for k in keys}
    if not present:
        return GraphHealth(
            status="missing",
            notes=0,
            links=0,
            expected_links=len(expected),
            dead_links=0,
            orphans=0,
        )
    try:
        graph = studio.graph.wiki()
    except ValidationError:  # an unreadable note record
        return GraphHealth(
            status="unknown",
            notes=0,
            links=0,
            expected_links=len(expected),
            dead_links=0,
            orphans=0,
        )
    edges = {(e.source, e.target) for e in graph.edges}
    drift = edges != expected or {n.key for n in graph.nodes} != keys
    return GraphHealth(
        status="drift" if drift else "ok",
        notes=len(graph.nodes),
        links=len(edges),
        expected_links=len(expected),
        dead_links=len(graph.dead_links),
        orphans=len(graph.orphans),
    )


def _recall(root: Path) -> RecallStats:
    with ContextMemoryHarness(config=engine_config(root)) as harness:
        counts = harness.graph.recall_counts()
    return RecallStats(
        recalled_notes=sum(1 for n in counts.values() if n), total_recalls=sum(counts.values())
    )


def check(studio: Studio) -> Health:
    authority, records = _authority(studio)
    ok = authority.status == "ok"
    root = studio.stock.wiki.vault_path
    present = root.is_dir()
    vault = _vault(studio)
    graph = _graph(studio, records.of(CompiledNote), present)
    drift = vault.status != "ok" or graph.status != "ok"
    derived = DerivedHealth(
        status="drift" if drift else "ok",
        vault=vault,
        index=_index(root) if present else IndexHealth(status="missing"),
        graph=graph,
        recall=_recall(root) if present else None,
    )
    actions = [RECOVER] if ok and drift else [] if ok else [RESTORE]
    return Health(
        status="ok" if ok and not drift else "drift" if ok else "defect",
        authority=authority,
        derived=derived,
        actions=actions,
    )
