"""Typed records of the authoritative structured memory.

The SQLite record store is the source of truth. HTML pages and the llmwiki-harness
vault are projections of these records, never the only copy of a fact.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import ClassVar, Literal

from pydantic import BaseModel


def utcnow() -> datetime:
    return datetime.now(UTC)


def content_hash(text: str | bytes) -> str:
    data = text if isinstance(text, bytes) else " ".join(text.split()).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def stable_id(prefix: str, *parts: str) -> str:
    return f"{prefix}_{hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()[:16]}"


class SourceRef(BaseModel):
    """Where a record came from: a Hermes session/message and its Discord location."""

    session_id: str | None = None
    message_uid: str | None = None
    platform: str | None = None
    speaker: str | None = None  # who said it, only when explicitly given; never inferred
    speaker_id: str | None = None  # their user id on the platform
    chat_id: str | None = None
    platform_message_id: str | None = None
    url: str | None = None
    timestamp: datetime | None = None


class Stored(BaseModel):
    """A record persisted in the record store under its deterministic id."""

    kind: ClassVar[str]
    id: str


class Evidence(Stored):
    """One verbatim conversational message, kept for provenance only."""

    kind: ClassVar[str] = "evidence"

    topic_id: str
    role: str
    speaker: str | None
    from_owner: bool = False
    text: str
    source: SourceRef
    content_hash: str
    ingested_at: datetime


KnowledgeKind = Literal["decision", "knowledge", "open-question"]


class KnowledgeItem(BaseModel):
    """A curated statement about a topic; `valid_to` marks it as history."""

    id: str
    kind: KnowledgeKind
    statement: str
    source_message_uids: list[str] = []
    valid_from: datetime
    valid_to: datetime | None = None

    @property
    def is_current(self) -> bool:
        return self.valid_to is None


class Topic(Stored):
    """A durable unit of stock: one Discord thread (or chat) and what it established."""

    kind: ClassVar[str] = "topic"

    title: str
    source_title: str
    summary: str = ""
    knowledge: list[KnowledgeItem] = []
    platform: str
    chat_id: str | None
    chat_name: str | None
    session_ids: list[str] = []
    source_url: str | None = None
    started_at: datetime
    last_message_at: datetime
    created_at: datetime
    updated_at: datetime
    synced_at: datetime
    content_hash: str
    curated_hash: str | None = None
    curated_by: Literal["hermes", "deterministic"] | None = None
    curated_at: datetime | None = None

    @property
    def current_knowledge(self) -> list[KnowledgeItem]:
        return [k for k in self.knowledge if k.is_current]

    @property
    def past_knowledge(self) -> list[KnowledgeItem]:
        return [k for k in self.knowledge if not k.is_current]


ArtifactSourceType = Literal["hermes", "import", "manual"]


class Artifact(Stored):
    """A stable, versioned visual HTML artifact. `id` is the caller's artifact key."""

    kind: ClassVar[str] = "artifact"

    title: str
    description: str = ""
    topic_ids: list[str] = []
    sources: list[SourceRef] = []
    source_type: ArtifactSourceType
    created_at: datetime
    updated_at: datetime
    current_version: int
    current_hash: str


class ArtifactVersion(Stored):
    """One immutable stored HTML revision of an artifact."""

    kind: ClassVar[str] = "artifact-version"

    artifact_id: str
    version: int
    title: str
    content_hash: str
    size_bytes: int
    filename: str
    source_type: ArtifactSourceType
    source: SourceRef | None = None
    created_at: datetime


class Capture(Stored):
    """One meaningful agent turn in the chronological capture layer, stored verbatim."""

    kind: ClassVar[str] = "capture"

    source: SourceRef
    topic_id: str | None = None
    user: str
    assistant: str
    content_hash: str
    captured_at: datetime
    curated_at: datetime | None = None
    attempted_at: datetime | None = None  # the last curation attempt, failed or not
    curation_error: str | None = None
    note_ids: list[str] = []


NoteType = Literal["entity", "concept", "comparison", "project", "query"]


class NoteRevision(BaseModel):
    """One state of a compiled note; `valid_to` marks a superseded revision as history."""

    id: str
    type: NoteType
    name: str
    content: str
    links: list[str] = []
    capture_ids: list[str] = []
    valid_from: datetime
    valid_to: datetime | None = None
    recorded_at: datetime


class CompiledNote(Stored):
    """An atomic compiled wiki note; `id` is its canonical key."""

    kind: ClassVar[str] = "compiled-note"

    revisions: list[NoteRevision]
    created_at: datetime
    updated_at: datetime
    curated_at: datetime

    @property
    def current(self) -> NoteRevision:
        return next(r for r in reversed(self.revisions) if r.valid_to is None)

    @property
    def history(self) -> list[NoteRevision]:
        return [r for r in self.revisions if r.valid_to is not None]

    @property
    def aliases(self) -> list[str]:
        """Other names this note was curated under (the current name is its title)."""
        title = self.current.name
        return list(dict.fromkeys(r.name for r in self.revisions if r.name != title))


ConflictStatus = Literal["open", "applied", "stale"]


class Conflict(Stored):
    """Newer owner input that contradicts a note's current revision.

    The turn stating it stays held from curation while the conflict is open, so the note
    is superseded only by an authorized correction naming this conflict and revision.
    """

    kind: ClassVar[str] = "conflict"

    note_id: str
    revision_id: str  # the revision the owner input contradicts
    capture_id: str  # the owner's turn
    proposed: str
    status: ConflictStatus = "open"
    created_at: datetime
    resolved_at: datetime | None = None
    applied_revision_id: str | None = None


IdeaStatus = Literal["inbox", "considering", "adopted", "parked", "rejected"]


class IdeaTransition(BaseModel):
    """The Idea entered `status` at this time; the first entry is its creation."""

    status: IdeaStatus
    reason: str = ""  # only what was given; never inferred
    at: datetime


class Idea(Stored):
    """An uncommitted proposal, never projected into the wiki or read by recall and
    curation. No status, `adopted` included, authorizes any work."""

    kind: ClassVar[str] = "idea"

    title: str
    body: str = ""
    scope: str = ""  # free text; blank is unclassified
    status: IdeaStatus = "inbox"
    sources: list[SourceRef] = []
    topic_ids: list[str] = []
    artifact_ids: list[str] = []
    adopted_issue: str | None = None  # stored only when explicitly given
    history: list[IdeaTransition]
    created_at: datetime
    updated_at: datetime


class SyncCursor(Stored):
    """What sync last saw of one Hermes session. `id` is the Hermes session id."""

    kind: ClassVar[str] = "sync-cursor"

    source: str
    chat_ids: list[str]
    change_key: str | None = None
    topic_id: str | None = None
    checked_at: datetime


class StudioSession(Stored):
    """A Hermes session Studio itself created (curation); never synchronized back."""

    kind: ClassVar[str] = "studio-session"

    created_at: datetime


class SyncRun(Stored):
    """Outcome of the most recent synchronization pass (`id` is always "last")."""

    kind: ClassVar[str] = "sync-run"

    started_at: datetime
    finished_at: datetime
    listed: int = 0
    matched: int = 0
    changed: int = 0
    excluded: int = 0
    curated: int = 0
    errors: list[str] = []
