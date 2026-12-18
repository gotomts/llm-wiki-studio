"""Authority/provenance layer: ingestion, correction, search and recall."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from llm_wiki_studio.hermes_export import ExportedMessage, ExportedSession
from llm_wiki_studio.models import (
    Correction,
    Evidence,
    Fact,
    Question,
    SourceRef,
    Topic,
    TopicSummary,
    content_hash,
    stable_id,
    utcnow,
)
from llm_wiki_studio.store import RecordStore
from llm_wiki_studio.wiki import WikiProjection

# ponytail: facts are extracted deterministically: one fact per substantive owner
# statement. Short acknowledgements ("go ahead") stay evidence only. Swap in an
# LLM extraction step behind `_statement` when heuristic facts stop being enough.
MIN_FACT_CHARS = 20
MAX_STATEMENT_CHARS = 280
OWNER_STATEMENT_CONFIDENCE = 0.6


class CorrectionError(ValueError):
    """A correction request cannot be applied."""


class IngestResult(BaseModel):
    topic_id: str
    evidence_added: int
    facts_added: int
    evidence_total: int
    facts_total: int


class SearchHit(BaseModel):
    fact: Fact
    replaces: str | None = None  # set when a matched superseded fact surfaced its replacement


def _statement(text: str) -> str:
    first_line = next((line for line in text.splitlines() if line.strip()), "")
    statement = " ".join(first_line.split())
    if len(statement) > MAX_STATEMENT_CHARS:
        statement = statement[: MAX_STATEMENT_CHARS - 1] + "…"
    return statement


class Memory:
    def __init__(self, data_dir: Path, *, project: str) -> None:
        self.project = project
        self.store = RecordStore(data_dir / "studio.db")
        self.wiki = WikiProjection(data_dir / "vault")

    # -- ingestion ---------------------------------------------------------

    def ingest(self, session: ExportedSession) -> IngestResult:
        now = utcnow()
        topic = Topic(
            id=session.session_id,
            title=session.title,
            platform=session.platform,
            chat_name=session.chat_name,
            started_at=session.started_at,
        )
        self.store.insert_if_absent(topic)
        evidence_added = facts_added = 0
        for message in session.messages:
            evidence = self._evidence(session, message, now)
            evidence_added += self.store.insert_if_absent(evidence)
            statement = _statement(message.text)
            if message.is_owner_statement and len(statement) >= MIN_FACT_CHARS:
                facts_added += self.store.insert_if_absent(self._fact(evidence, statement, now))
        self.wiki.write_facts(self.facts(topic.id), {topic.id: topic.title})
        return IngestResult(
            topic_id=topic.id,
            evidence_added=evidence_added,
            facts_added=facts_added,
            evidence_total=len(self.evidence(topic.id)),
            facts_total=len(self.facts(topic.id)),
        )

    def _evidence(
        self, session: ExportedSession, message: ExportedMessage, now: datetime
    ) -> Evidence:
        ref = SourceRef(
            kind="hermes-message",
            session_id=session.session_id,
            message_uid=message.uid,
            platform=session.platform,
            platform_message_id=message.platform_message_id,
            url=message.url,
            timestamp=message.timestamp,
            label=session.chat_name,
        )
        evidence_id = stable_id("ev", "hermes", session.session_id, message.uid)
        ref.evidence_id = evidence_id
        return Evidence(
            id=evidence_id,
            authority="hermes-export",
            valid_from=message.timestamp,
            confidence=1.0,
            project=self.project,
            source_refs=[ref],
            content_hash=content_hash(message.text),
            ingested_at=now,
            topic_id=session.session_id,
            role=message.role,
            speaker=message.speaker,
            text=message.text,
        )

    def _fact(self, evidence: Evidence, statement: str, now: datetime) -> Fact:
        return Fact(
            id=stable_id("fact", evidence.id, "owner-statement"),
            authority="owner-statement",
            valid_from=evidence.valid_from,
            confidence=OWNER_STATEMENT_CONFIDENCE,
            project=self.project,
            source_refs=list(evidence.source_refs),
            content_hash=content_hash(statement),
            ingested_at=now,
            topic_id=evidence.topic_id,
            statement=statement,
        )

    # -- reads -------------------------------------------------------------

    def topics(self) -> list[Topic]:
        return sorted(self.store.all(Topic), key=lambda t: t.started_at)

    def topic(self, topic_id: str) -> Topic | None:
        return self.store.get(Topic, topic_id)

    def topic_summaries(self) -> list[TopicSummary]:
        facts, evidence = self.facts(), self.evidence()
        return [
            TopicSummary(
                topic=t,
                evidence_count=sum(e.topic_id == t.id for e in evidence),
                current_count=sum(f.topic_id == t.id and f.status == "current" for f in facts),
                superseded_count=sum(
                    f.topic_id == t.id and f.status == "superseded" for f in facts
                ),
            )
            for t in self.topics()
        ]

    def evidence(self, topic_id: str | None = None) -> list[Evidence]:
        records = self.store.all(Evidence)
        return sorted(
            (e for e in records if topic_id in (None, e.topic_id)), key=lambda e: e.valid_from
        )

    def facts(self, topic_id: str | None = None) -> list[Fact]:
        records = self.store.all(Fact)
        return sorted(
            (f for f in records if topic_id in (None, f.topic_id)), key=lambda f: f.valid_from
        )

    def get_fact(self, fact_id: str) -> Fact | None:
        return self.store.get(Fact, fact_id)

    def get_evidence(self, evidence_id: str) -> Evidence | None:
        return self.store.get(Evidence, evidence_id)

    def corrections(self) -> list[Correction]:
        return sorted(self.store.all(Correction), key=lambda c: c.corrected_at, reverse=True)

    def questions(self) -> list[Question]:
        return sorted(self.store.all(Question), key=lambda q: q.ingested_at, reverse=True)

    def add_question(self, question: Question) -> None:
        self.store.put_many(question)

    # -- history and correction -------------------------------------------

    def current_of(self, fact: Fact) -> Fact:
        while fact.superseded_by and (nxt := self.get_fact(fact.superseded_by)):
            fact = nxt
        return fact

    def history(self, fact_id: str) -> list[Fact]:
        """The full supersession chain that contains `fact_id`, oldest first."""
        fact = self.get_fact(fact_id)
        if fact is None:
            return []
        predecessors = {f.superseded_by: f for f in self.store.all(Fact) if f.superseded_by}
        while fact.id in predecessors:
            fact = predecessors[fact.id]
        chain = [fact]
        while fact.superseded_by and (nxt := self.get_fact(fact.superseded_by)):
            chain.append(fact := nxt)
        return chain

    def correct(self, fact_id: str, statement: str, *, reason: str) -> Correction:
        old = self.get_fact(fact_id)
        if old is None:
            raise CorrectionError(f"unknown fact {fact_id}")
        if old.status != "current":
            raise CorrectionError(f"fact {fact_id} is already superseded by {old.superseded_by}")
        statement = " ".join(statement.split())
        reason = " ".join(reason.split()) or "Owner correction"
        if not statement or statement == old.statement:
            raise CorrectionError("the correction must change the statement")
        now = utcnow()
        digest = content_hash(statement)
        new_id = stable_id("fact", old.id, digest)
        correction = Correction(
            id=stable_id("corr", old.id, new_id),
            original_id=old.id,
            replacement_id=new_id,
            reason=reason,
            corrected_at=now,
        )
        replacement = Fact(
            id=new_id,
            authority="owner-correction",
            valid_from=now,
            confidence=1.0,
            project=old.project,
            source_refs=[
                *old.source_refs,
                SourceRef(kind="studio-correction", timestamp=now, label=reason),
            ],
            content_hash=digest,
            ingested_at=now,
            topic_id=old.topic_id,
            statement=statement,
        )
        superseded = old.model_copy(update={"valid_to": now, "superseded_by": new_id})
        self.store.put_many(superseded, replacement, correction)
        topic = self.topic(old.topic_id)
        self.wiki.write_facts(
            [superseded, replacement], {old.topic_id: topic.title if topic else ""}
        )
        return correction

    # -- search and recall --------------------------------------------------

    def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """llmwiki-harness recall, re-ranked so current replacements come first."""
        current: list[SearchHit] = []
        history: list[SearchHit] = []
        seen: set[str] = set()
        for fact_id in self.wiki.search(query, top_k=limit * 2):
            fact = self.get_fact(fact_id)
            if fact is None:
                continue
            head = self.current_of(fact)
            if head.id not in seen:
                seen.add(head.id)
                current.append(SearchHit(fact=head, replaces=None if head is fact else fact.id))
            if fact.status == "superseded" and fact.id not in seen:
                seen.add(fact.id)
                history.append(SearchHit(fact=fact))
        return (current + history)[:limit]

    def recall(self, query: str, limit: int = 5) -> list[Fact]:
        """Current facts relevant to `query`, falling back to the most recent current facts."""
        hits = [h.fact for h in self.search(query, limit) if h.fact.status == "current"]
        if hits:
            return hits[:limit]
        recent = [f for f in self.facts() if f.status == "current"]
        return list(reversed(recent))[:limit]
