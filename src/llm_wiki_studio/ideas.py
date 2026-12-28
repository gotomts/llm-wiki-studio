"""Ideas: uncommitted proposals of any project, kept apart from the wiki.

An Idea is a record of its own kind in the record store and nowhere else: it is never
projected into the vault, so search over the wiki, recall, curation and conflict detection
never see it. Nothing here creates an Issue, a note or work: `adopted` only records what
the owner decided. The web forms, the CLI and the MCP tools all write through this module.
"""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime
from typing import Annotated

from llmwiki.search.base import query_tokens
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from llm_wiki_studio.lifecycle import mentions
from llm_wiki_studio.models import (
    Artifact,
    Idea,
    IdeaStatus,
    IdeaTransition,
    SourceRef,
    Stored,
    Topic,
    utcnow,
)
from llm_wiki_studio.store import RecordStore

STRICT = ConfigDict(extra="forbid")
MAX_TITLE, MAX_BODY, MAX_SCOPE, MAX_REASON, MAX_ISSUE = 200, 20_000, 100, 1000, 500
MAX_LINKS = 20
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class IdeaError(ValueError):
    """The Idea does not exist, or the change to it is refused; `field` is what to fix."""

    def __init__(self, message: str, field: str = "id") -> None:
        super().__init__(message)
        self.field = field


def _newlines(value: object) -> object:
    """Browsers submit CRLF line breaks; stored text has plain ones."""
    return value.replace("\r\n", "\n").replace("\r", "\n") if isinstance(value, str) else value


def _one_line(value: object) -> object:
    return " ".join(value.split()) if isinstance(value, str) else value


def _printable(value: str) -> str:
    if CONTROL.search(value):
        raise ValueError("must not contain control characters")
    return value


Line = Annotated[str, BeforeValidator(_one_line), AfterValidator(_printable)]
Text = Annotated[str, BeforeValidator(_newlines), AfterValidator(_printable)]
Title = Annotated[Line, Field(min_length=1, max_length=MAX_TITLE)]
Body = Annotated[Text, Field(max_length=MAX_BODY)]
Scope = Annotated[Line, Field(max_length=MAX_SCOPE)]
Reason = Annotated[Text, Field(max_length=MAX_REASON)]
Issue = Annotated[Line, Field(max_length=MAX_ISSUE)]
Id = Annotated[str, Field(min_length=1, max_length=128)]
Speaker = Annotated[
    str, AfterValidator(_printable), Field(min_length=1, max_length=200, pattern=r"\S")
]
Links = Annotated[list[Id], Field(max_length=MAX_LINKS)]


class IdeaSource(BaseModel):
    """The conversation message an Idea came from. Pass only what is exactly known."""

    model_config = STRICT

    session_id: Id | None = None
    message_uid: Id | None = None
    platform: Annotated[str, Field(min_length=1, max_length=40)] | None = Field(
        default=None, description="for example 'discord'"
    )
    speaker: Speaker | None = Field(
        default=None, description="name of who said it, only if known; never guess"
    )
    speaker_id: Speaker | None = Field(
        default=None, description="their user id on the platform, only if known"
    )
    chat_id: Id | None = Field(default=None, description="Discord thread or channel id")
    platform_message_id: Id | None = Field(default=None, description="Discord message id")
    url: Annotated[str, Field(max_length=500, pattern=r"^https://\S+$")] | None = None
    timestamp: AwareDatetime | None = None

    @model_validator(mode="after")
    def _names_something(self) -> IdeaSource:
        if not self.model_dump(exclude_none=True):
            raise ValueError("a source needs at least one known field")
        return self

    def ref(self) -> SourceRef:
        at: datetime | None = self.timestamp and self.timestamp.astimezone(UTC)
        return SourceRef(**{**self.model_dump(), "timestamp": at})


Sources = Annotated[list[IdeaSource], Field(max_length=MAX_LINKS)]


class IdeaCreate(BaseModel):
    model_config = STRICT

    title: Title
    body: Body = ""
    scope: Scope = Field(
        default="", description="project, product or theme as free text; blank is unclassified"
    )
    sources: Sources = Field(default=[], description="where it was said; only known fields")
    topic_ids: Links = Field(default=[], description="existing related Studio topic ids")
    artifact_ids: Links = Field(default=[], description="existing related Studio artifact keys")


class IdeaQuery(BaseModel):
    model_config = STRICT

    query: str = Field(default="", max_length=500, description="words in title, body or scope")
    status: IdeaStatus | None = None
    scope: str = Field(default="", max_length=MAX_SCOPE, description="text the scope contains")
    limit: int = Field(default=20, ge=1, le=100)


class IdeaRead(BaseModel):
    model_config = STRICT

    id: Id


class IdeaUpdate(BaseModel):
    """Only the fields given change; an omitted (null) field is left as it is."""

    model_config = STRICT

    id: Id
    title: Title | None = None
    body: Body | None = None
    scope: Scope | None = Field(default=None, description="blank makes it unclassified")
    status: IdeaStatus | None = Field(
        default=None, description="only the status the owner chose; it starts no work"
    )
    reason: Reason = Field(default="", description="why the status changes, if the owner said")
    adopted_issue: Issue | None = Field(
        default=None, description="an existing Issue the owner named; blank removes it"
    )
    topic_ids: Links | None = Field(default=None, description="replaces the related topics")
    artifact_ids: Links | None = Field(default=None, description="replaces the related artifacts")
    add_sources: Sources = Field(default=[], description="further sources; none is ever removed")


class IdeaList(BaseModel):
    total: int  # matching Ideas, of which at most `limit` are returned
    ideas: list[Idea]


class Ideas:
    def __init__(self, store: RecordStore) -> None:
        self.store = store

    # -- writes ----------------------------------------------------------------

    def create(self, item: IdeaCreate) -> Idea:
        now = utcnow()
        with self.store.transaction():
            idea = Idea(
                id=f"idea_{secrets.token_hex(8)}",
                title=item.title,
                body=item.body,
                scope=item.scope,
                sources=_merged([], item.sources),
                topic_ids=self._known(Topic, item.topic_ids),
                artifact_ids=self._known(Artifact, item.artifact_ids),
                history=[IdeaTransition(status="inbox", at=now)],
                created_at=now,
                updated_at=now,
            )
            self.store.put(idea)
        return idea

    def update(self, change: IdeaUpdate) -> Idea:
        with self.store.transaction():
            old = self.require(change.id)
            fields = change.model_dump(
                include={"title", "body", "scope", "status"}, exclude_none=True
            )
            if change.adopted_issue is not None:
                fields["adopted_issue"] = change.adopted_issue or None
            if change.topic_ids is not None:
                fields["topic_ids"] = self._known(Topic, change.topic_ids)
            if change.artifact_ids is not None:
                fields["artifact_ids"] = self._known(Artifact, change.artifact_ids)
            fields["sources"] = _merged(old.sources, change.add_sources)
            now = utcnow()
            if change.status not in (None, old.status):
                step = IdeaTransition(status=change.status, reason=change.reason, at=now)
                fields["history"] = [*old.history, step]
            elif change.reason:
                raise IdeaError("a reason needs a change to another status", "status")
            idea = old.model_copy(update=fields)
            if idea == old:
                return old
            idea = idea.model_copy(update={"updated_at": now})
            self.store.put(idea)
        return idea

    def _known(self, cls: type[Stored], ids: list[str]) -> list[str]:
        for record_id in ids:
            if self.store.get(cls, record_id) is None:
                raise IdeaError(f"unknown {cls.kind} {record_id!r}", f"{cls.kind}_ids")
        return list(dict.fromkeys(ids))

    # -- reads -----------------------------------------------------------------

    def get(self, idea_id: str) -> Idea | None:
        return self.store.get(Idea, idea_id)

    def require(self, idea_id: str) -> Idea:
        idea = self.get(idea_id)
        if idea is None:
            raise IdeaError(f"unknown Idea {idea_id!r}")
        return idea

    def read(self, request: IdeaRead) -> Idea:
        return self.require(request.id)

    def all(self) -> list[Idea]:
        return sorted(self.store.all(Idea), key=lambda i: i.updated_at, reverse=True)

    def find(self, query: str = "", status: str | None = None, scope: str = "") -> list[Idea]:
        """Newest updated first. A query matches as in the stock search: any of its words
        in the title, body or scope. A scope filter is text the Idea's scope contains."""
        tokens, part = query_tokens(query), scope.strip().casefold()
        return [
            i
            for i in self.all()
            if (not query.strip() or mentions(tokens, i.title, i.body, i.scope))
            and (not status or i.status == status)
            and part in i.scope.casefold()
        ]

    def list(self, request: IdeaQuery) -> IdeaList:
        found = self.find(request.query, request.status, request.scope)
        return IdeaList(total=len(found), ideas=found[: request.limit])


def _merged(known: list[SourceRef], added: list[IdeaSource]) -> list[SourceRef]:
    merged = [*known]
    for source in added:
        if (ref := source.ref()) not in merged:
            merged.append(ref)
    return merged
