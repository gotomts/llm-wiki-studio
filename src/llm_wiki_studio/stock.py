"""The knowledge stock: topics curated from conversations, their evidence and artifacts."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Literal

from llmwiki.search.base import query_tokens
from pydantic import BaseModel

from llm_wiki_studio.artifacts import DEFAULT_MAX_BYTES, ArtifactRepository
from llm_wiki_studio.curation import Curation
from llm_wiki_studio.hermes_export import ExportedSession, discord_jump_url
from llm_wiki_studio.ideas import Ideas
from llm_wiki_studio.lifecycle import FOLDERS, mentions
from llm_wiki_studio.models import (
    Artifact,
    CompiledNote,
    Evidence,
    Idea,
    KnowledgeItem,
    NoteType,
    SourceRef,
    Topic,
    content_hash,
    stable_id,
    utcnow,
)
from llm_wiki_studio.store import RecordStore
from llm_wiki_studio.wiki import NOTES_DIR, WikiProjection

# Topic fields re-read from Hermes on every ingest; everything else is Studio's own state.
SOURCE_FIELDS = (
    "source_title",
    "platform",
    "chat_id",
    "chat_name",
    "source_url",
    "last_message_at",
    "synced_at",
    "content_hash",
)


class NoteResult(BaseModel):
    """A compiled Wiki note as a current search result: its current revision only.
    Superseded names, text, sources and history stay on the note's own page."""

    id: str
    type: NoteType
    name: str
    content: str
    links: list[str]
    revision: str
    valid_from: datetime
    capture_ids: list[str]
    updated_at: datetime

    @classmethod
    def of(cls, note: CompiledNote) -> NoteResult:
        current = note.current
        return cls(
            id=note.id,
            type=current.type,
            name=current.name,
            content=current.content,
            links=current.links,
            revision=current.id,
            valid_from=current.valid_from,
            capture_ids=current.capture_ids,
            updated_at=note.updated_at,
        )


class SearchHit(BaseModel):
    kind: Literal["topic", "note", "artifact", "idea"]
    via: Literal["stock", "conversation"] = "stock"
    topic: Topic | None = None
    note: NoteResult | None = None
    artifact: Artifact | None = None
    idea: Idea | None = None


class RecentItem(BaseModel):
    at: datetime
    topic: Topic | None = None
    note: CompiledNote | None = None
    artifact: Artifact | None = None
    idea: Idea | None = None


def topic_id_for(session: ExportedSession) -> str:
    """One topic per Discord thread/chat; a session without a chat is its own topic."""
    platform = re.sub(r"[^a-z0-9]", "", session.platform.lower()) or "chat"
    if session.channel_id and session.channel_id.isdigit():
        return f"{platform}-{session.channel_id}"
    return f"{platform}-{re.sub(r'[^a-z0-9_-]', '-', session.session_id.lower())}"[:128]


def source_title(session: ExportedSession) -> str:
    """The thread name ("channel / thread" keeps only the thread), else the session title."""
    name = (session.chat_name or "").rsplit(" / ", 1)[-1].strip()
    return name or session.title


class Stock:
    def __init__(
        self,
        data_dir: Path,
        *,
        max_artifact_bytes: int = DEFAULT_MAX_BYTES,
        vault: Path | None = None,  # another place to project into (health checks)
    ) -> None:
        self.store = RecordStore(data_dir / "studio.db")
        self.wiki = WikiProjection(vault or data_dir / "vault")
        self.artifacts = ArtifactRepository(
            self.store, self.wiki, data_dir / "artifacts", max_bytes=max_artifact_bytes
        )
        self.ideas = Ideas(self.store)  # no wiki: Ideas are never projected

    # -- writes ----------------------------------------------------------------

    def ingest(self, session: ExportedSession) -> str:
        """Store new evidence of one session and refresh its topic; returns the topic id."""
        topic_id = topic_id_for(session)
        now = utcnow()
        new: list[Evidence] = []
        with self.store.transaction():
            for message in session.messages:
                evidence = Evidence(
                    id=stable_id("ev", session.session_id, message.uid),
                    topic_id=topic_id,
                    role=message.role,
                    speaker=message.speaker,
                    from_owner=message.is_owner_statement,
                    text=message.text,
                    source=SourceRef(
                        session_id=session.session_id,
                        message_uid=message.uid,
                        platform=session.platform,
                        chat_id=session.channel_id,
                        platform_message_id=message.platform_message_id,
                        url=message.url,
                        timestamp=message.timestamp,
                    ),
                    content_hash=content_hash(message.text),
                    ingested_at=now,
                )
                if self.store.insert_if_absent(evidence):
                    new.append(evidence)
            evidence_all = self.evidence(topic_id)
            digest = content_hash(json.dumps([[e.id, e.content_hash] for e in evidence_all]))
            last = max(
                (e.source.timestamp for e in evidence_all if e.source.timestamp), default=None
            )
            name = source_title(session)
            topic = Topic(
                id=topic_id,
                title=name,  # replaced by curation
                source_title=name,
                platform=session.platform,
                chat_id=session.channel_id,
                chat_name=session.chat_name,
                source_url=discord_jump_url(session.guild_id, session.channel_id)
                if session.platform == "discord"
                else None,
                session_ids=[session.session_id],
                started_at=session.started_at,
                last_message_at=last or session.started_at,
                created_at=now,
                updated_at=now,
                synced_at=now,
                content_hash=digest,
            )
            if (old := self.topic(topic_id)) is not None:
                # Keep identity, curation and history; refresh what the source says.
                refreshed = {k: getattr(topic, k) for k in SOURCE_FIELDS}
                topic = old.model_copy(
                    update={
                        **refreshed,
                        "session_ids": list(dict.fromkeys([*old.session_ids, session.session_id])),
                        "started_at": min(old.started_at, session.started_at),
                        "updated_at": now if old.content_hash != digest else old.updated_at,
                    }
                )
            self.store.put(topic)
        for evidence in new:
            self._project_evidence(evidence)
        self._project(topic)
        return topic_id

    def apply_curation(
        self,
        topic_id: str,
        curation: Curation,
        *,
        by: Literal["hermes", "deterministic"],
        curated_hash: str | None,
    ) -> Topic:
        """Replace the current knowledge; statements no longer current become history."""
        now = utcnow()
        with self.store.transaction():
            topic = self.topic(topic_id)
            if topic is None:
                raise KeyError(topic_id)
            live = {content_hash(k.statement): k for k in topic.current_knowledge}
            current: list[KnowledgeItem] = []
            for item in curation.knowledge:
                digest = content_hash(item.statement)
                if any(content_hash(k.statement) == digest for k in current):
                    continue
                prev = live.get(digest)
                if prev is not None:
                    current.append(
                        prev.model_copy(
                            update={
                                "kind": item.kind,
                                "source_message_uids": item.sources or prev.source_message_uids,
                            }
                        )
                    )
                    continue
                # A statement that returns after becoming history is a new occurrence;
                # its earlier entry keeps its own validity interval.
                occurrence = sum(content_hash(k.statement) == digest for k in topic.knowledge)
                current.append(
                    KnowledgeItem(
                        id=stable_id("k", topic_id, digest, str(occurrence)),
                        kind=item.kind,
                        statement=item.statement,
                        source_message_uids=item.sources,
                        valid_from=now,
                    )
                )
            keep = {k.id for k in current}
            history = [
                k if not k.is_current else k.model_copy(update={"valid_to": now})
                for k in topic.knowledge
                if k.id not in keep
            ]
            changed = (curation.title, curation.summary, [k.id for k in current]) != (
                topic.title,
                topic.summary,
                [k.id for k in topic.current_knowledge],
            )
            topic = topic.model_copy(
                update={
                    "title": curation.title,
                    "summary": curation.summary,
                    "knowledge": current + history,
                    "curated_by": by,
                    "curated_hash": curated_hash,
                    "curated_at": now,
                    "updated_at": now if changed else topic.updated_at,
                }
            )
            self.store.put(topic)
        self._project(topic)
        return topic

    def project_all(self) -> None:
        """Project every stock record into the vault again (see `Studio.rebuild_vault`)."""
        for evidence in self.store.all(Evidence):
            self._project_evidence(evidence)
        for topic in self.store.all(Topic):
            self._project(topic)
        for artifact in self.artifacts.all():
            self.artifacts.project(artifact)

    def _project_evidence(self, evidence: Evidence) -> None:
        self.wiki.write_note(
            f"evidence.{evidence.id}",
            evidence.speaker or evidence.role,
            evidence.text,
            {"id": evidence.id, "kind": "evidence", "topic": evidence.topic_id},
        )

    def _project(self, topic: Topic) -> None:
        body = "\n".join(
            [
                topic.source_title,
                topic.summary,
                *(f"- {k.statement}" for k in topic.current_knowledge),
            ]
        )
        self.wiki.write_note(
            f"topic.{topic.id}", topic.title, body, {"id": topic.id, "kind": "topic"}
        )

    # -- reads -----------------------------------------------------------------

    def topic(self, topic_id: str) -> Topic | None:
        return self.store.get(Topic, topic_id)

    def topics(self) -> list[Topic]:
        return sorted(self.store.all(Topic), key=lambda t: t.updated_at, reverse=True)

    def evidence(self, topic_id: str) -> list[Evidence]:
        found = [e for e in self.store.all(Evidence) if e.topic_id == topic_id]
        return sorted(found, key=lambda e: (e.source.timestamp is None, e.source.timestamp))

    def artifacts_for(self, topic: Topic) -> list[Artifact]:
        """Artifacts linked to the topic, or registered from one of its sessions/threads."""
        return [
            a
            for a in self.artifacts.all()
            if topic.id in a.topic_ids
            or any(
                (s.session_id and s.session_id in topic.session_ids)
                or (s.chat_id and s.chat_id == topic.chat_id)
                for s in a.sources
            )
        ]

    def topics_for(self, artifact: Artifact) -> list[Topic]:
        return [t for t in self.topics() if artifact in self.artifacts_for(t)]

    def related_topics(self, topic: Topic) -> list[Topic]:
        """Other topics that share an artifact with this one."""
        shared = {t.id: t for a in self.artifacts_for(topic) for t in self.topics_for(a)}
        shared.pop(topic.id, None)
        return list(shared.values())

    def search(self, query: str, limit: int = 20) -> list[SearchHit]:
        """Topics, current compiled Wiki notes and artifacts matching the query, in engine
        order. A conversation match surfaces its topic. A compiled note counts only in its
        current folder and only when its current revision matches: text kept in its history
        is not a current result. Captured chronicle turns are never results.

        Matching Ideas follow, newest first and up to `limit` of their own, read from their
        records: they are not in the wiki index and never displace a result from it."""
        tokens = query_tokens(query)
        hits: dict[str, SearchHit] = {}  # keeps first-ranked order
        for found in self.wiki.search(query, top_k=limit * 3):
            folder, _, name = found.partition("/")
            kind, dot, record_id = name.partition(".")
            hit: SearchHit | None = None
            if not dot:  # compiled note keys never contain "."
                note = self.store.get(CompiledNote, name)
                if (
                    note
                    and folder == FOLDERS[note.current.type]
                    and mentions(tokens, note.current.name, note.current.content)
                ):
                    hit = SearchHit(kind="note", note=NoteResult.of(note))
            elif folder != NOTES_DIR:
                continue
            elif kind == "topic" and (topic := self.topic(record_id)):
                hit = SearchHit(kind="topic", topic=topic)
            elif kind == "evidence" and (ev := self.store.get(Evidence, record_id)):
                if topic := self.topic(ev.topic_id):
                    hit = SearchHit(kind="topic", via="conversation", topic=topic)
            elif kind == "artifact" and (artifact := self.artifacts.get(record_id)):
                hit = SearchHit(kind="artifact", artifact=artifact)
            if hit is None:
                continue
            key = f"{hit.kind}:{hit.topic.id if hit.topic else name}"
            if key not in hits:
                hits[key] = hit
            elif hit.via == "stock":  # the curated topic itself matched, not only a message
                hits[key].via = "stock"
        ideas = [SearchHit(kind="idea", idea=i) for i in self.ideas.find(query)[:limit]]
        return [*list(hits.values())[:limit], *ideas]

    def recent(self, limit: int = 8) -> list[RecentItem]:
        items = [
            *(RecentItem(at=t.updated_at, topic=t) for t in self.topics()),
            *(RecentItem(at=n.updated_at, note=n) for n in self.store.all(CompiledNote)),
            *(RecentItem(at=a.updated_at, artifact=a) for a in self.artifacts.all()),
            *(RecentItem(at=i.updated_at, idea=i) for i in self.ideas.all()),
        ]
        return sorted(items, key=lambda i: i.at, reverse=True)[:limit]
