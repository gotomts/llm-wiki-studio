"""Multi-strategy retrieval and token-budget recall over the compiled wiki.

The strategies are llmwiki-harness's own: `Retriever.retrieve` runs keyword, graph
(link neighborhood of keyword seeds) and temporal (recent chronicle days) search, fuses
several with Reciprocal Rank Fusion, and boosts notes by memory strength. Studio adds
what the derived vault cannot know:

- Authority. Every engine result is checked against the records. A compiled-note path
  must name a current note in its current folder; its title, text and provenance come
  from the current revision. A keyword hit whose current text holds no query token
  matched only superseded history (the vault keeps it under "## History") and is
  dropped. A chronicle day is rebuilt from its captured turns, leaving out turns whose
  every compiled revision is superseded. History is opt-in and kept apart.
- A hard token budget. The context block is measured with the engine's own
  `estimate_tokens` as a whole, so it never exceeds the requested budget, and each
  entry carries a source marker that truncation never cuts.
- Evidence coverage. Results are ordered by the share of query tokens one piece of
  evidence holds, then in fused order. That evidence is a note's current text, or one
  captured turn of a chronicle day: a day pools every turn of that day, any project's,
  and must not be credited with tokens that only different turns hold together. A note
  reached only through links has the coverage of the best matching note linking it.
- Bookkeeping after the fact. Recall is recorded in the engine's memory-strength table
  only for results actually returned or assembled, never for dropped ones, and never
  in a record: memory strength is derived engine metadata.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any, Literal

from llmwiki.core.assembler import estimate_tokens
from llmwiki.core.harness import ContextMemoryHarness
from llmwiki.search.base import query_tokens
from pydantic import BaseModel, Field, field_validator

from llm_wiki_studio.curation import clip
from llm_wiki_studio.graph import _update, compiled_key
from llm_wiki_studio.lifecycle import (
    CHRONICLE,
    CONTEXT_HEADER,
    FOLDERS,
    Lifecycle,
    _day,
    mentions,
    note_key,
)
from llm_wiki_studio.models import Capture, CompiledNote, NoteRevision
from llm_wiki_studio.wiki import WikiProjection, engine_config

Strategy = Literal["keyword", "graph", "temporal"]
STRATEGIES: tuple[Strategy, ...] = ("keyword", "graph", "temporal")
SNIPPET_CHARS = 400
MIN_SNIPPET_CHARS = 20  # a truncated entry keeps at least this much text, else stops
OVERFETCH = 3  # engine results per wanted one: stock, stale and history hits are dropped
HEADER = CONTEXT_HEADER
HISTORY_MARK = "Superseded, not current:"


class RecallQuery(BaseModel):
    query: str = Field(min_length=1, max_length=500, pattern=r"\S")
    strategies: list[Strategy] = Field(default=list(STRATEGIES), min_length=1)
    top_k: int = Field(default=5, ge=1, le=50)
    days_back: int = Field(default=7, ge=1, le=365)
    include_history: bool = False

    @field_validator("strategies")
    @classmethod
    def _canonical(cls, value: list[Strategy]) -> list[Strategy]:
        return [s for s in STRATEGIES if s in value]


class ContextQuery(RecallQuery):
    token_budget: int = Field(default=1000, ge=50, le=16_000)


class Provenance(BaseModel):
    """Where a result's text comes from in the records, as ids and Studio links."""

    note: str | None = None  # canonical key of the compiled note
    revision: str | None = None  # id of the note's current revision the text comes from
    captures: list[str] = []
    topics: list[str] = []
    urls: list[str] = []  # source links of those turns
    links: list[str] = []  # Studio pages: the note, then each captured turn


class RecallHit(BaseModel):
    kind: Literal["note", "chronicle"]
    path: str  # the engine's vault path
    title: str
    snippet: str
    score: float
    via: list[Strategy]
    strength: float | None  # the engine's memory strength; None if never recalled
    coverage: float  # share of query tokens in its best single piece of evidence
    provenance: Provenance
    history: list[NoteRevision] = []  # superseded revisions, only when requested


class Retrieval(RecallQuery):
    query_tokens: list[str]  # what the engine matches: words, CJK runs as bigrams
    fusion: Literal["rrf", "none"]
    results: list[RecallHit]
    recorded: bool


class RecallContext(Retrieval):
    token_budget: int
    tokens_used: int
    included: list[str]  # paths of the results in the context, in order
    context: str


class Recall:
    def __init__(self, wiki: WikiProjection, lifecycle: Lifecycle) -> None:
        self.wiki = wiki
        self.lifecycle = lifecycle

    def retrieve(self, query: RecallQuery, *, record: bool = True) -> Retrieval:
        """Ranked current results; `record` stamps their recall in the engine."""
        with ContextMemoryHarness(config=engine_config(self.wiki.vault_path)) as harness:
            found = self._retrieve(harness, query)
            if record and found.results:
                harness.graph.record_recall([h.path for h in found.results])
                found.recorded = True
        return found

    def context(self, query: ContextQuery, *, record: bool = True) -> RecallContext:
        """The results as one context block within the token budget; `record` stamps
        recall for the results the block actually holds."""
        with ContextMemoryHarness(config=engine_config(self.wiki.vault_path)) as harness:
            found = self._retrieve(harness, query)
            text, included = assemble(found.results, query.token_budget)
            if record and included:
                harness.graph.record_recall(included)
        return RecallContext(
            **{**found.model_dump(), "recorded": bool(record and included)},
            token_budget=query.token_budget,
            tokens_used=estimate_tokens(text),
            included=included,
            context=text,
        )

    def _retrieve(self, harness: ContextMemoryHarness, query: RecallQuery) -> Retrieval:
        harness.index.update_incremental()
        _update(harness.graph)
        # ponytail: overfetch then filter; a stock-heavy vault can still crowd out notes.
        raw: list[dict[str, Any]] = harness.retriever.retrieve(
            query.query,
            top_k=query.top_k * OVERFETCH,
            strategies=list(query.strategies),
            fusion="rrf",
            days_back=query.days_back,
        )
        authority = _Authority(self.lifecycle, query_tokens(query.query), query.include_history)
        hits = [hit for r in raw if (hit := authority.hit(r)) is not None]
        hits.sort(key=lambda hit: -hit.coverage)  # stable: fused order within a coverage
        return Retrieval(
            **query.model_dump(),
            query_tokens=query_tokens(query.query),
            fusion="rrf" if any(r.get("fusion") == "rrf" for r in raw) else "none",
            results=hits[: query.top_k],
            recorded=False,
        )


class _Authority:
    """Engine results checked against, and rewritten from, the current records."""

    def __init__(self, lifecycle: Lifecycle, tokens: list[str], history: bool) -> None:
        self.notes = {n.id: n for n in lifecycle.notes()}
        self.captures = lifecycle.captures()
        self.tokens = list(dict.fromkeys(tokens))
        self.history = history
        self._reach: dict[str, float] | None = None

    def hit(self, result: dict[str, Any]) -> RecallHit | None:
        path = str(result.get("path", ""))
        via: list[Strategy] = [s for s in STRATEGIES if s in result.get("via", [])]
        common = {
            "path": path,
            "score": float(result.get("score", 0.0)),
            "via": via,
            "strength": result.get("strength"),
        }
        if path.startswith(f"{CHRONICLE}/"):
            return self._day(Path(path).stem, common)
        key = compiled_key(path)
        note = self.notes.get(key) if key else None
        if note is None or path.split("/")[0] != FOLDERS[note.current.type]:
            return None  # not a compiled note, or a stale projection of one
        return self._note(note, common)

    def _matches(self, *texts: str) -> bool:
        return mentions(self.tokens, *texts)

    def _coverage(self, *texts: str) -> float:
        """The share of query tokens the texts hold, by the engine's keyword match."""
        lowered = "\n".join(texts).lower()
        return sum(t in lowered for t in self.tokens) / len(self.tokens) if self.tokens else 0.0

    def _seed(self, note: CompiledNote) -> float:
        """How much of the query the note's current text (or, if asked, its history)
        holds; 0 when it does not match."""
        current = note.current
        found = self._coverage(current.name, current.content)
        if self.history:  # the vault's history lists each superseded name and text
            found = max([found, *(self._coverage(r.name, r.content) for r in note.history)])
        return found

    def _reachable(self) -> dict[str, float]:
        """Notes the engine's graph strategy may reach from a matching note through
        current explicit links (forward links, backlinks and links of forward links),
        each with the best coverage of a matching note that reaches it. A seed the
        engine found in a stale file or in history reaches nothing."""
        if self._reach is None:
            forward = {
                k: {note_key(name) for name in n.current.links} - {k} for k, n in self.notes.items()
            }
            self._reach = {}
            for seed, note in self.notes.items():
                if not (found := self._seed(note)):
                    continue
                hop1 = forward[seed]
                hop2 = {t for f in hop1 for t in forward.get(f, set())}
                back = {k for k, targets in forward.items() if seed in targets}
                for key in hop1 | hop2 | back:
                    self._reach[key] = max(found, self._reach.get(key, 0.0))
        return self._reach

    def _note(self, note: CompiledNote, common: dict[str, Any]) -> RecallHit | None:
        current = note.current
        coverage = self._seed(note)
        if not coverage and "graph" in common["via"]:
            coverage = self._reachable().get(note.id, 0.0)
        if not coverage:
            return None  # matched only superseded history, or reached from a stale seed
        captures = [c for c in self.captures if c.id in current.capture_ids]
        return RecallHit(
            kind="note",
            title=current.name,
            snippet=clip(current.content, SNIPPET_CHARS),
            provenance=_provenance(note.id, captures, current.id),
            history=note.history if self.history else [],
            coverage=coverage,
            **common,
        )

    def _day(self, stem: str, common: dict[str, Any]) -> RecallHit | None:
        try:
            day = date.fromisoformat(stem)
        except ValueError:
            return None
        turns = [
            c
            for c in reversed(self.captures)  # oldest first
            if _day(c) == day
            and not self._superseded(c)  # history is only ever shown marked, on notes
            and self._matches(c.user, c.assistant)
        ]
        if not turns:
            return None
        coverage = {c.id: self._coverage(c.user, c.assistant) for c in turns}
        best = max(turns, key=lambda c: coverage[c.id])  # the oldest of the best turns
        return RecallHit(
            kind="chronicle",
            title=f"Chronicle {stem}",
            snippet=clip(f"User: {best.user} Assistant: {best.assistant}", SNIPPET_CHARS),
            provenance=_provenance(None, turns),
            coverage=coverage[best.id],
            **common,
        )

    def _superseded(self, capture: Capture) -> bool:
        """True when the turn was compiled and no current revision still states it."""
        current = [n.current for k in capture.note_ids if (n := self.notes.get(k))]
        return bool(capture.note_ids) and not any(capture.id in r.capture_ids for r in current)


def _provenance(
    note: str | None, captures: Iterable[Capture], revision: str | None = None
) -> Provenance:
    turns = list(captures)
    return Provenance(
        note=note,
        revision=revision,
        captures=[c.id for c in turns],
        topics=list(dict.fromkeys(c.topic_id for c in turns if c.topic_id)),
        urls=list(dict.fromkeys(c.source.url for c in turns if c.source.url)),
        links=[*([f"/notes/{note}"] if note else []), *(f"/captures#{c.id}" for c in turns)],
    )


# -- context assembly -------------------------------------------------------------


def _marker(hit: RecallHit) -> str:
    where = hit.provenance.links[0]
    what = f"note {hit.provenance.note}" if hit.provenance.note else "chronicle"
    parts = [f"Source: {where}", what]
    if hit.provenance.captures:
        parts.append("captures " + ", ".join(hit.provenance.captures))
    parts += hit.provenance.urls
    parts.append("via " + ", ".join(hit.via))
    if hit.provenance.revision:
        parts.append(f"revision {hit.provenance.revision}")
    return " · ".join(parts)


def _entry(hit: RecallHit, text: str) -> str:
    lines = [f"### {hit.title}", _marker(hit), text]
    if hit.history:
        lines.append(HISTORY_MARK)
        lines += [
            f"- ({r.valid_from:%Y-%m-%d} to {r.valid_to:%Y-%m-%d}) {r.name}: {r.content}"
            for r in hit.history
            if r.valid_to
        ]
    return "\n".join(lines) + "\n"


def assemble(hits: list[RecallHit], budget: int) -> tuple[str, list[str]]:
    """The context block and the paths it holds; never over `budget` tokens.

    Results go in ranked order. The first one that does not fit whole is cut to the
    longest text prefix that fits (if at least `MIN_SNIPPET_CHARS`), and assembly stops.
    """
    block, included = HEADER, list[str]()
    for hit in hits:
        whole = block + "\n" + _entry(hit, hit.snippet)
        if estimate_tokens(whole) <= budget:
            block, included = whole, [*included, hit.path]
            continue
        lo, hi = MIN_SNIPPET_CHARS, len(hit.snippet) - 1
        best = None
        while lo <= hi:  # longest prefix that fits
            mid = (lo + hi) // 2
            cut = block + "\n" + _entry(hit, hit.snippet[:mid].rstrip() + "…")
            if estimate_tokens(cut) <= budget:
                best, lo = cut, mid + 1
            else:
                hi = mid - 1
        if best is not None:
            block, included = best, [*included, hit.path]
        break
    return (block, included) if included else ("", [])
