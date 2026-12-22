"""The agent memory protocol over the Studio records, independent of any transport.

Tools equivalent to llmwiki-harness's own `memory_search`, `memory_recall`,
`memory_capture`, `memory_curate` and `memory_stats`, plus `memory_correct` for an
owner-authorized correction. Inputs are strict (unknown fields are refused) and every
answer is a structured model. `mcp_server.py` exposes exactly these methods.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from llmwiki.core.harness import ContextMemoryHarness
from pydantic import BaseModel, ConfigDict, Field

from llm_wiki_studio.conflicts import (
    MAX_CLAIMS,
    Claim,
    Conflicts,
    ConflictView,
    Correction,
    CorrectionError,
)
from llm_wiki_studio.lifecycle import MAX_BATCH, CaptureResult, CurationRun, TurnInput
from llm_wiki_studio.models import Capture, CompiledNote
from llm_wiki_studio.recall import ContextQuery, RecallContext, RecallQuery, Retrieval
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.wiki import engine_config

__all__ = ["CorrectionError", "MemoryService"]

STRICT = ConfigDict(extra="forbid")
DEFAULT_CURATE_LIMIT = 5


class SearchInput(RecallQuery):
    model_config = STRICT


class RecallInput(ContextQuery):
    model_config = STRICT


class CaptureInput(BaseModel):
    model_config = STRICT

    session_id: str = Field(min_length=1, max_length=128, description="the Hermes session id")
    turn_id: str | None = Field(
        default=None,
        max_length=128,
        description="stable id of the turn; default: a hash of its text, so a retry is a no-op",
    )
    user: str = Field(max_length=20_000, description="the owner's message, verbatim")
    assistant: str = Field(max_length=50_000, description="the answer just given, verbatim")
    occurred_at: datetime | None = None
    source: str = Field(
        default="hermes", min_length=1, max_length=40, description="the Hermes session source"
    )
    context: str = Field(
        default="primary",
        max_length=40,
        description="'primary' for a conversation with the owner; anything else is not stored",
    )
    url: str | None = Field(default=None, max_length=500, pattern=r"^https://")
    contradicts: list[Claim] = Field(
        default=[],
        max_length=MAX_CLAIMS,
        description="recalled notes the owner's message contradicts, with the recalled revision",
    )


class CaptureOutput(CaptureResult):
    conflicts: list[ConflictView] = []
    curation_requested: bool = False  # bounded curation started, or left to the run under way


class RecallOutput(RecallContext):
    conflicts: list[ConflictView] = []  # open conflicts on recalled notes: not settled yet


class CurateInput(BaseModel):
    model_config = STRICT

    limit: int = Field(default=DEFAULT_CURATE_LIMIT, ge=1, le=MAX_BATCH)


class CurateOutput(CurationRun):
    pending: int  # turns still waiting for curation (held turns not counted)


class CorrectInput(BaseModel):
    model_config = STRICT

    conflict_id: str = Field(min_length=1, max_length=128)
    revision: str = Field(
        min_length=1, max_length=128, description="the exact revision the owner authorized"
    )
    authorized: Literal[True] = Field(
        description="true only after the owner explicitly approved this exact correction"
    )


class CaptureStats(BaseModel):
    """Capture growth against curation progress. Pending turns that were never
    attempted while `last_attempted_at` lags `last_captured_at` mean curation stalled."""

    total: int
    pending: int  # waiting for curation: never attempted or failed (held turns excluded)
    never_attempted: int
    failed: int
    held: int
    curated: int
    last_captured_at: datetime | None
    last_attempted_at: datetime | None
    last_curated_at: datetime | None


class NoteStats(BaseModel):
    current: int
    revisions: int
    superseded: int


class ConflictStats(BaseModel):
    open: int
    applied: int
    stale: int


class GraphStats(BaseModel):
    links: int
    dead_links: int
    orphans: int


class IndexStats(BaseModel):
    compiled: int
    days: int
    engines: list[str]


class RecallStats(BaseModel):
    recalled_notes: int
    total_recalls: int


class MemoryStats(BaseModel):
    captures: CaptureStats
    notes: NoteStats
    conflicts: ConflictStats
    graph: GraphStats
    index: IndexStats
    recall: RecallStats


def capture_stats(captures: list[Capture], held: set[str]) -> CaptureStats:
    return CaptureStats(
        total=len(captures),
        curated=sum(1 for c in captures if c.curated_at),
        held=sum(1 for c in captures if c.id in held and not c.curated_at),
        failed=sum(1 for c in captures if c.curation_error and not c.curated_at),
        pending=sum(1 for c in captures if not c.curated_at and c.id not in held),
        never_attempted=sum(
            1 for c in captures if not c.attempted_at and not c.curated_at and c.id not in held
        ),
        last_captured_at=max((c.captured_at for c in captures), default=None),
        last_attempted_at=max((c.attempted_at for c in captures if c.attempted_at), default=None),
        last_curated_at=max((c.curated_at for c in captures if c.curated_at), default=None),
    )


def note_stats(notes: list[CompiledNote]) -> NoteStats:
    return NoteStats(
        current=len(notes),
        revisions=sum(len(n.revisions) for n in notes),
        superseded=sum(len(n.history) for n in notes),
    )


class MemoryService:
    def __init__(self, studio: Studio) -> None:
        self.studio = studio
        self.conflicts = Conflicts(studio.lifecycle)

    def search(self, query: SearchInput) -> Retrieval:
        """Ranked results with diagnostics; never records recall."""
        return self.studio.recall.retrieve(query, record=False)

    def recall(self, query: RecallInput, *, record: bool = True) -> RecallOutput:
        """`record=False` leaves memory strength untouched (diagnostics, benchmarks)."""
        found = self.studio.recall.context(query, record=record)
        notes = {h.provenance.note for h in found.results if h.path in found.included}
        open_ = self.conflicts.open_for({n for n in notes if n})
        return RecallOutput(**found.model_dump(), conflicts=open_)

    def capture(self, turn: CaptureInput) -> CaptureOutput:
        """Store the turn and its contradictions atomically: never curatable in between.

        Once it is committed, a newly captured turn asks for bounded curation of the
        backlog (see `Studio.request_curation`), so curation keeps pace with capture
        without a `memory_curate` call. Whatever happens to it, the captured turn stays.
        """
        with self.studio.stock.store.transaction():
            result = self.studio.lifecycle.capture(
                TurnInput(**turn.model_dump(exclude={"contradicts"}))
            )
            conflicts = []
            if result.id is not None and turn.contradicts:
                conflicts = self.conflicts.claim(result.id, turn.contradicts)
        requested = result.status == "captured" and self.studio.request_curation()
        return CaptureOutput(
            **result.model_dump(), conflicts=conflicts, curation_requested=requested
        )

    def curate(self, request: CurateInput) -> CurateOutput:
        """One bounded run now, or `busy` at once when another run is in progress."""
        run = self.studio.curate(request.limit)
        return CurateOutput(**run.model_dump(), pending=self.studio.lifecycle.pending())

    def correct(self, request: CorrectInput) -> Correction:
        return self.conflicts.apply(request.conflict_id, request.revision)

    def stats(self) -> MemoryStats:
        store = self.studio.stock.store
        captures = store.all(Capture)
        held = self.studio.lifecycle.held()
        notes = store.all(CompiledNote)
        graph = self.studio.graph.wiki().stats
        with ContextMemoryHarness(config=engine_config(self.studio.stock.wiki.vault_path)) as h:
            counts = h.graph.recall_counts()
        vault = graph["engine"].get("vault", {})
        return MemoryStats(
            captures=capture_stats(captures, held),
            notes=note_stats(notes),
            conflicts=ConflictStats(**self.conflicts.counts()),
            graph=GraphStats(
                **{k: graph["compiled"][k] for k in ("links", "dead_links", "orphans")}
            ),
            index=IndexStats(
                compiled=sum(vault.get("compiled", {}).values()),
                days=vault.get("daily", 0),
                engines=list(graph["engine"].get("index_engines", [])),
            ),
            recall=RecallStats(
                recalled_notes=sum(1 for n in counts.values() if n),
                total_recalls=sum(counts.values()),
            ),
        )
