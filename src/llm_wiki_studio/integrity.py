"""Integrity of the authoritative records, checked over one snapshot of the store's rows.

Shared by health (which reports defects), backup (which refuses to archive them) and
restore (which refuses to restore them). A defect is counted by code; no record text,
name or id leaves this module.
"""

from __future__ import annotations

from collections import Counter

from pydantic import ValidationError

from llm_wiki_studio.models import (
    Artifact,
    ArtifactVersion,
    Capture,
    CompiledNote,
    Conflict,
    Evidence,
    Idea,
    Stored,
    Topic,
)

KINDS: dict[str, type[Stored]] = {cls.kind: cls for cls in Stored.__subclasses__()}
Rows = list[tuple[str, str, str]]  # (kind, id, JSON) as `RecordStore.rows` returns them


class Records:
    """The readable records of one rows snapshot, by kind, and the unreadable count."""

    def __init__(self, rows: Rows) -> None:
        self.by_kind: dict[str, list[Stored]] = {}
        self.unreadable = 0
        for kind, _, data in rows:
            cls = KINDS.get(kind)
            try:
                if cls is None:
                    raise ValueError(kind)
                self.by_kind.setdefault(kind, []).append(cls.model_validate_json(data))
            except (ValueError, ValidationError):
                self.unreadable += 1

    def of[T: Stored](self, cls: type[T]) -> list[T]:
        return [r for r in self.by_kind.get(cls.kind, []) if isinstance(r, cls)]


def reference_defects(records: Records) -> Counter[str]:
    """Unreadable records and references between records that name nothing."""
    found: Counter[str] = Counter()
    found["record-unreadable"] = records.unreadable
    topics = {t.id for t in records.of(Topic)}
    captures = {c.id: c for c in records.of(Capture)}
    notes = {n.id: n for n in records.of(CompiledNote)}
    found["evidence-topic-missing"] = sum(e.topic_id not in topics for e in records.of(Evidence))
    found["capture-topic-missing"] = sum(
        c.topic_id is not None and c.topic_id not in topics for c in captures.values()
    )
    found["capture-note-missing"] = sum(
        any(k not in notes for k in c.note_ids) for c in captures.values()
    )
    for note in notes.values():
        if sum(r.valid_to is None for r in note.revisions) != 1:
            found["note-timeline"] += 1
        if any(cid not in captures for r in note.revisions for cid in r.capture_ids):
            found["note-capture-missing"] += 1
    for conflict in records.of(Conflict):
        target = notes.get(conflict.note_id)
        revisions = {r.id for r in target.revisions} if target else set()
        if (
            conflict.capture_id not in captures
            or conflict.revision_id not in revisions
            or (conflict.applied_revision_id and conflict.applied_revision_id not in revisions)
        ):
            found["conflict-reference-missing"] += 1
    artifacts = {a.id: a for a in records.of(Artifact)}
    versions = records.of(ArtifactVersion)
    found["artifact-version-orphan"] = sum(v.artifact_id not in artifacts for v in versions)
    for artifact in artifacts.values():
        own = {v.version: v for v in versions if v.artifact_id == artifact.id}
        latest = own.get(artifact.current_version)
        if sorted(own) != list(range(1, artifact.current_version + 1)) or (
            latest is None or latest.content_hash != artifact.current_hash
        ):
            found["artifact-version-missing"] += 1
    for idea in records.of(Idea):
        if not idea.history or idea.history[-1].status != idea.status:
            found["idea-history"] += 1
        if not (topics.issuperset(idea.topic_ids) and artifacts.keys() >= {*idea.artifact_ids}):
            found["idea-reference-missing"] += 1
    return +found  # drops zero counts
