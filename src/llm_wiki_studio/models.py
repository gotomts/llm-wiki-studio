"""Typed records of the authoritative structured memory.

Every durable record carries the authority/provenance contract. HTML and the
llmwiki-harness vault are projections of these records, never the source of truth.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import ClassVar, Literal

from pydantic import BaseModel, Field, computed_field


def utcnow() -> datetime:
    return datetime.now(UTC)


def content_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


def stable_id(prefix: str, *parts: str) -> str:
    return f"{prefix}_{hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()[:16]}"


class SourceRef(BaseModel):
    kind: Literal["hermes-message", "studio-correction", "studio-question"]
    session_id: str | None = None
    message_uid: str | None = None
    platform: str | None = None
    platform_message_id: str | None = None
    url: str | None = None
    timestamp: datetime | None = None
    evidence_id: str | None = None
    label: str | None = None


class Record(BaseModel):
    """The authority/provenance contract shared by every durable record."""

    kind: ClassVar[str]

    id: str
    authority: str
    valid_from: datetime
    valid_to: datetime | None = None
    superseded_by: str | None = None
    confidence: float = Field(ge=0, le=1)
    project: str
    source_refs: list[SourceRef]
    content_hash: str
    ingested_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def status(self) -> Literal["current", "superseded"]:
        return "superseded" if self.superseded_by else "current"


class Evidence(Record):
    """Verbatim raw evidence copied from an agent session."""

    kind: ClassVar[str] = "evidence"

    topic_id: str
    role: str
    speaker: str | None
    text: str


class Fact(Record):
    """A durable fact derived from evidence or from an owner correction."""

    kind: ClassVar[str] = "fact"

    topic_id: str
    statement: str


class Question(Record):
    """A Studio question sent to Hermes and its persisted response."""

    kind: ClassVar[str] = "question"

    question: str
    answer: str | None
    error: str | None = None
    hermes_session_id: str | None = None
    context_fact_ids: list[str] = []


class Correction(BaseModel):
    """History entry linking a superseded fact to its current replacement."""

    kind: ClassVar[str] = "correction"

    id: str
    original_id: str
    replacement_id: str
    reason: str
    corrected_at: datetime


class Topic(BaseModel):
    """One ingested source session, shown as a topic of the project map."""

    kind: ClassVar[str] = "topic"

    id: str
    title: str
    platform: str
    chat_name: str | None
    started_at: datetime


class TopicSummary(BaseModel):
    """Counts derived from the records of one topic."""

    topic: Topic
    evidence_count: int
    current_count: int
    superseded_count: int


StoredRecord = Evidence | Fact | Question | Correction | Topic
