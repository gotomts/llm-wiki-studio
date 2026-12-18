"""The baseline benchmark: Wiki recall disabled vs enabled over a synthetic corpus.

The corpus (`fixtures/benchmark_corpus.json`) is built into a throwaway data directory
through the production paths: turns are captured and curated by the lifecycle, with the
corpus naming what the curator returns for each turn; contradictions are claimed through
the memory protocol and either corrected (authorized) or left open. Nothing from the
owner's data directory is read or written.

Each question is then answered twice:

- disabled: no Wiki recall, so the agent gets no context at all (an honest baseline);
- enabled: the agent memory protocol's `recall`, without recording memory strength, so
  repeated runs rank identically.

No model answer is generated or judged. Every metric is measured from the assembled
context text and checked against the records: a claim counts only when it appears in the
current text of a context entry whose source marker names a real current revision and the
captured turn the claim came from.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from llm_wiki_studio.config import Settings
from llm_wiki_studio.conflicts import Claim
from llm_wiki_studio.lifecycle import note_key
from llm_wiki_studio.memory import CaptureInput, CorrectInput, MemoryService, RecallInput
from llm_wiki_studio.recall import HISTORY_MARK
from llm_wiki_studio.studio import Studio

CORPUS = Path(__file__).parent / "fixtures" / "benchmark_corpus.json"
STRICT = ConfigDict(extra="forbid")
RunName = Literal["disabled", "enabled"]


class CorpusNote(BaseModel):
    model_config = STRICT
    type: str
    name: str
    content: str


class Contradiction(BaseModel):
    model_config = STRICT
    note: str
    statement: str


class Turn(BaseModel):
    model_config = STRICT
    id: str
    at: datetime
    user: str
    assistant: str
    notes: list[CorpusNote] = []
    contradicts: Contradiction | None = None
    correct: bool = False


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    claim: str
    turn: str = Field(alias="from")  # the turn the claim was stated in


class Question(BaseModel):
    model_config = STRICT
    id: str
    query: str
    budget: int
    expect: list[Expected] = []
    stale: list[str] = []  # superseded statements that must never appear as current
    conflicts: list[str] = []  # note keys whose open conflict recall must surface


class Corpus(BaseModel):
    model_config = STRICT
    format: Literal["llm-wiki-studio-benchmark-corpus"]
    version: Literal[1]
    name: str
    description: str
    session: str
    turns: list[Turn]
    questions: list[Question]


class ClaimResult(BaseModel):
    claim: str
    turn: str
    covered: bool
    note: str | None  # the note whose entry held it; None for a chronicle entry or a miss


class StaleResult(BaseModel):
    claim: str
    present: bool  # found in an entry's current text


class QuestionResult(BaseModel):
    id: str
    query: str
    budget: int
    tokens_used: int
    entries: int
    provenanced: int  # entries whose source marker checks out against the records
    included: list[str]
    claims: list[ClaimResult]
    stale: list[StaleResult]
    conflicts_expected: list[str]
    conflicts_surfaced: list[str]  # every open conflict the recall returned
    conflicts_missed: list[str]  # expected, not returned
    conflicts_unexpected: list[str]  # returned, not expected
    context_sha256: str
    context: str


class Metrics(BaseModel):
    retrieval_coverage: float
    provenance_coverage: float | None  # None when nothing was recalled
    stale_exclusion: float
    conflict_detection: float  # expected conflicts returned / expected
    conflict_precision: float | None  # expected conflicts returned / returned; None if none
    token_budget_compliance: float
    claims: int
    covered: int
    entries: int
    provenanced: int
    conflicts_expected: int
    conflicts_surfaced: int
    conflicts_unexpected: int


class Run(BaseModel):
    metrics: Metrics
    questions: list[QuestionResult]


class Check(BaseModel):
    """One gate: `actual` must equal `required` exactly."""

    name: str
    run: RunName
    metric: str
    required: float
    actual: float | None
    passed: bool


# The intended standard for the fixed corpus, absolute: an improvement over the disabled
# baseline is not enough.
GATES: tuple[tuple[str, RunName, str, float], ...] = (
    ("recall covers every expected claim", "enabled", "retrieval_coverage", 1.0),
    ("the disabled baseline covers no claim", "disabled", "retrieval_coverage", 0.0),
    ("every recalled entry has provenance", "enabled", "provenance_coverage", 1.0),
    ("no superseded statement appears as current", "enabled", "stale_exclusion", 1.0),
    ("every expected open conflict is surfaced", "enabled", "conflict_detection", 1.0),
    ("no unexpected conflict is surfaced", "enabled", "conflicts_unexpected", 0),
    ("every context fits its token budget", "enabled", "token_budget_compliance", 1.0),
)


class BenchmarkResult(BaseModel):
    format: Literal["llm-wiki-studio-benchmark-result"] = "llm-wiki-studio-benchmark-result"
    version: Literal[1] = 1
    corpus: dict[str, object]
    runs: dict[RunName, Run]
    improvement: dict[str, float | None]
    checks: list[Check]
    passed: bool
    sha256: str = ""

    def digest(self) -> str:
        """The hash of everything but the hash itself."""
        body = self.model_dump(mode="json", exclude={"sha256"})
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


def load_corpus(path: Path = CORPUS) -> tuple[Corpus, str]:
    raw = path.read_bytes()
    return Corpus.model_validate_json(raw), hashlib.sha256(raw).hexdigest()


# -- building the corpus --------------------------------------------------------------


def build(studio: Studio, corpus: Corpus) -> dict[str, str]:
    """Capture and curate the corpus in order; returns {turn id: capture id}."""
    memory = MemoryService(studio)
    captures: dict[str, str] = {}
    for turn in corpus.turns:
        claims = []
        if turn.contradicts:
            note = studio.lifecycle.note(note_key(turn.contradicts.note))
            if note is None:
                raise ValueError(f"turn {turn.id} contradicts an unknown note")
            claims = [
                Claim(
                    note=turn.contradicts.note,
                    revision=note.current.id,  # an agent that recalled the current note
                    statement=turn.contradicts.statement,
                )
            ]
        captured = memory.capture(
            CaptureInput(
                session_id=corpus.session,
                turn_id=turn.id,
                user=turn.user,
                assistant=turn.assistant,
                occurred_at=turn.at,
                url=f"https://chat.example/benchmark/{turn.id}",
                contradicts=claims,
            )
        )
        if captured.id is None:
            raise ValueError(f"turn {turn.id} was not captured: {captured.reason}")
        captures[turn.id] = captured.id
        if turn.contradicts:
            if turn.correct:
                conflict = captured.conflicts[0]
                memory.correct(
                    CorrectInput(
                        conflict_id=conflict.id or "",
                        revision=conflict.revision or "",
                        authorized=True,
                    )
                )
            continue
        reply = json.dumps([n.model_dump() for n in turn.notes])
        if studio.lifecycle.curate(_Reply(reply), limit=1).curated != 1:
            raise ValueError(f"turn {turn.id} was not curated")
    return captures


class _Reply:
    """The curator for one corpus turn: it returns the items the corpus names."""

    def __init__(self, text: str) -> None:
        self.text = text

    def __call__(self, prompt: str) -> str:
        return self.text


@contextmanager
def built(corpus_path: Path = CORPUS) -> Iterator[tuple[Studio, dict[str, str]]]:
    """A Studio over a throwaway data directory holding the built corpus."""
    corpus, _ = load_corpus(corpus_path)
    with tempfile.TemporaryDirectory(prefix="llm-wiki-studio-benchmark-") as tmp:
        studio = Studio(Settings(data_dir=Path(tmp), curator="deterministic"))
        try:
            yield studio, build(studio, corpus)
        finally:
            studio.stock.store.close()


# -- measuring a context --------------------------------------------------------------


class _Entry(BaseModel):
    note: str | None
    captures: list[str]
    current: str  # the entry's text, without its superseded-history section
    verified: bool


def _entries(studio: Studio, context: str) -> list[_Entry]:
    """The context's entries, each checked against the records."""
    found = []
    for chunk in context.split("\n### ")[1:]:
        lines = chunk.split("\n")
        fields = lines[1].split(" · ") if len(lines) > 1 else []
        note_id = next((f[5:] for f in fields if f.startswith("note ")), None)
        revision = next((f[9:] for f in fields if f.startswith("revision ")), None)
        captures = next((f[9:].split(", ") for f in fields if f.startswith("captures ")), [])
        text = "\n".join(lines[2:]).split(HISTORY_MARK)[0]
        known = {c.id for c in studio.lifecycle.captures()}
        verified = bool(captures) and set(captures) <= known
        if note_id is not None:
            note = studio.lifecycle.note(note_id)
            verified = verified and bool(
                note
                and revision == note.current.id
                and set(captures) <= set(note.current.capture_ids)
            )
        found.append(_Entry(note=note_id, captures=captures, current=text, verified=verified))
    return found


def evaluate(
    studio: Studio,
    captures: dict[str, str],
    question: Question,
    context: str,
    conflicts: list[str],
    tokens_used: int = 0,
    included: list[str] | None = None,
) -> QuestionResult:
    entries = _entries(studio, context)
    claims = []
    for expected in question.expect:
        holder = next(
            (
                e
                for e in entries
                if e.verified
                and captures.get(expected.turn) in e.captures
                and normalize(expected.claim) in normalize(e.current)
            ),
            None,
        )
        claims.append(
            ClaimResult(
                claim=expected.claim,
                turn=expected.turn,
                covered=holder is not None,
                note=holder.note if holder else None,
            )
        )
    return QuestionResult(
        id=question.id,
        query=question.query,
        budget=question.budget,
        tokens_used=tokens_used,
        entries=len(entries),
        provenanced=sum(e.verified for e in entries),
        included=included or [],
        claims=claims,
        stale=[
            StaleResult(
                claim=claim,
                present=any(normalize(claim) in normalize(e.current) for e in entries),
            )
            for claim in question.stale
        ],
        conflicts_expected=sorted(set(question.conflicts)),
        conflicts_surfaced=sorted(set(conflicts)),
        conflicts_missed=sorted(set(question.conflicts) - set(conflicts)),
        conflicts_unexpected=sorted(set(conflicts) - set(question.conflicts)),
        context_sha256=hashlib.sha256(context.encode()).hexdigest(),
        context=context,
    )


def _ratio(part: int, whole: int) -> float:
    """part / whole; vacuously 1.0 when there is nothing to measure."""
    return round(part / whole, 4) if whole else 1.0


def _metrics(questions: list[QuestionResult]) -> Metrics:
    claims = [c for q in questions for c in q.claims]
    stale = [s for q in questions for s in q.stale]
    expected = sum(len(q.conflicts_expected) for q in questions)
    surfaced = sum(len(q.conflicts_surfaced) for q in questions)
    unexpected = sum(len(q.conflicts_unexpected) for q in questions)
    found = surfaced - unexpected
    entries = sum(q.entries for q in questions)
    provenanced = sum(q.provenanced for q in questions)
    covered = sum(c.covered for c in claims)
    return Metrics(
        retrieval_coverage=_ratio(covered, len(claims)),
        provenance_coverage=_ratio(provenanced, entries) if entries else None,
        stale_exclusion=_ratio(sum(not s.present for s in stale), len(stale)),
        conflict_detection=_ratio(found, expected),
        conflict_precision=_ratio(found, surfaced) if surfaced else None,
        token_budget_compliance=_ratio(
            sum(q.tokens_used <= q.budget for q in questions), len(questions)
        ),
        claims=len(claims),
        covered=covered,
        entries=entries,
        provenanced=provenanced,
        conflicts_expected=expected,
        conflicts_surfaced=surfaced,
        conflicts_unexpected=unexpected,
    )


def run(corpus_path: Path = CORPUS) -> BenchmarkResult:
    corpus, digest = load_corpus(corpus_path)
    with built(corpus_path) as (studio, captures):
        memory = MemoryService(studio)
        disabled, enabled = [], []
        for q in corpus.questions:
            disabled.append(evaluate(studio, captures, q, "", []))
            found = memory.recall(RecallInput(query=q.query, token_budget=q.budget), record=False)
            enabled.append(
                evaluate(
                    studio,
                    captures,
                    q,
                    found.context,
                    [c.note for c in found.conflicts],
                    found.tokens_used,
                    found.included,
                )
            )
        notes = studio.lifecycle.notes()
        summary: dict[str, object] = {
            "name": corpus.name,
            "sha256": digest,
            "turns": len(corpus.turns),
            "questions": len(corpus.questions),
            "notes": len(notes),
            "superseded_revisions": sum(len(n.history) for n in notes),
            "conflicts": memory.conflicts.counts(),
        }
    runs: dict[RunName, Run] = {
        "disabled": Run(metrics=_metrics(disabled), questions=disabled),
        "enabled": Run(metrics=_metrics(enabled), questions=enabled),
    }
    off, on = runs["disabled"].metrics, runs["enabled"].metrics
    improvement: dict[str, float | None] = {}
    for name in (
        "retrieval_coverage",
        "provenance_coverage",
        "stale_exclusion",
        "conflict_detection",
        "conflict_precision",
        "token_budget_compliance",
    ):
        a, b = getattr(off, name), getattr(on, name)
        improvement[name] = None if a is None or b is None else round(b - a, 4)
    checks = []
    for name, run_name, metric, required in GATES:
        actual = getattr(runs[run_name].metrics, metric)
        checks.append(
            Check(
                name=name,
                run=run_name,
                metric=metric,
                required=required,
                actual=actual,
                passed=actual is not None and actual == required,
            )
        )
    result = BenchmarkResult(
        corpus=summary,
        runs=runs,
        improvement=improvement,
        checks=checks,
        passed=all(c.passed for c in checks),
    )
    result.sha256 = result.digest()
    return result
