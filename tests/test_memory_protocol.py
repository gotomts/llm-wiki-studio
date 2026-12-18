"""The agent memory protocol: search, recall, capture, curate, stats and correction.

Every test drives the transport-agnostic `MemoryService`; `test_mcp_server.py` checks
that the MCP tools are exactly this service. A "fresh session" is a new Studio and
service over the same data directory, as a new Hermes session starts a new server.
"""

import json
from dataclasses import replace
from typing import Any

import pytest
from pydantic import ValidationError

from llm_wiki_studio.config import Settings
from llm_wiki_studio.lifecycle import MAX_BATCH, PROMPT_PREFIX
from llm_wiki_studio.memory import (
    CaptureInput,
    CorrectInput,
    CorrectionError,
    CurateInput,
    MemoryService,
    RecallInput,
    SearchInput,
)
from llm_wiki_studio.models import CompiledNote, StudioSession, utcnow
from llm_wiki_studio.recall import HEADER
from llm_wiki_studio.studio import Studio

SESSION = "20261201_090000_proto001"
DECISION_USER = "Decision for Atlas: the record store is SQLite with write-ahead logging enabled."
ANSWER = "Recorded the Atlas record store decision; the team will build on SQLite from now on."
STORE_ITEM = {
    "type": "concept",
    "name": "Atlas record store",
    "content": "Atlas stores its records in SQLite with write-ahead logging.",
}


def service(settings: Settings) -> MemoryService:
    """A fresh session: a new Studio over the same data directory."""
    return MemoryService(Studio(settings))


def turn(user: str, assistant: str = ANSWER, **extra: Any) -> CaptureInput:
    return CaptureInput.model_validate(
        {"session_id": SESSION, "user": user, "assistant": assistant, **extra}
    )


def compile_decision(settings: Settings) -> str:
    """Capture the decision turn and curate it into the "Atlas record store" note."""
    memory = service(settings)
    captured = memory.capture(turn(DECISION_USER, turn_id="t-decision"))
    assert captured.status == "captured"
    run = memory.studio.lifecycle.curate(lambda prompt: json.dumps([STORE_ITEM]))
    assert run.curated == 1
    note = memory.studio.lifecycle.note("atlas-record-store")
    assert note is not None
    return note.current.id


def correction_turn(revision: str, statement: str, turn_id: str = "t-fix") -> CaptureInput:
    return turn(
        "No, that is outdated: Atlas now stores its records in DuckDB files, not SQLite.",
        "Understood. That contradicts the stored decision, so I will ask before changing it.",
        turn_id=turn_id,
        contradicts=[{"note": "atlas-record-store", "revision": revision, "statement": statement}],
    )


# -- capture --------------------------------------------------------------------------


def test_meaningful_turn_is_captured_once_with_stable_ids(settings: Settings) -> None:
    memory = service(settings)
    first = memory.capture(turn(DECISION_USER, turn_id="t1"))
    again = service(settings).capture(turn(DECISION_USER, turn_id="t1"))
    assert first.status == "captured" and first.id
    assert again.status == "duplicate" and again.id == first.id
    capture = memory.studio.lifecycle.capture_record(first.id)
    assert capture is not None
    assert (capture.source.platform, capture.source.session_id) == ("hermes", SESSION)
    assert capture.source.message_uid == "t1"


@pytest.mark.parametrize(
    ("user", "extra", "reason"),
    [
        ("thanks!", {"assistant": "You are welcome."}, "trivial"),
        (DECISION_USER, {"context": "delegated"}, "non-primary"),
        (DECISION_USER, {"source": "tool"}, "self-maintenance"),
        (f"{HEADER}\n### Atlas\n{DECISION_USER}", {}, "generated"),
        (f"{PROMPT_PREFIX}{DECISION_USER}", {}, "generated"),
    ],
)
def test_trivial_delegated_maintenance_and_generated_turns_are_not_stored(
    settings: Settings, user: str, extra: dict[str, str], reason: str
) -> None:
    memory = service(settings)
    result = memory.capture(turn(user, **extra))
    assert (result.status, result.reason) == ("excluded", reason)
    assert memory.studio.lifecycle.captures() == []


def test_studio_own_curation_sessions_are_never_captured(settings: Settings) -> None:
    memory = service(settings)
    memory.studio.stock.store.put(StudioSession(id=SESSION, created_at=utcnow()))
    result = memory.capture(turn(DECISION_USER))
    assert (result.status, result.reason) == ("excluded", "self-maintenance")
    assert memory.studio.lifecycle.captures() == []


def test_capture_input_is_strict() -> None:
    with pytest.raises(ValidationError):
        CaptureInput.model_validate(
            {"session_id": SESSION, "user": "u", "assistant": "a", "unexpected": 1}
        )


# -- recall and search ----------------------------------------------------------------


def test_fresh_session_recalls_the_prior_decision_with_provenance(settings: Settings) -> None:
    revision = compile_decision(settings)
    recalled = service(settings).recall(RecallInput(query="Atlas record store"))
    assert "SQLite with write-ahead logging" in recalled.context
    assert recalled.recorded and recalled.included
    hit = next(h for h in recalled.results if h.provenance.note == "atlas-record-store")
    assert hit.provenance.revision == revision
    assert hit.provenance.captures and hit.provenance.links[0] == "/notes/atlas-record-store"
    assert f"revision {revision}" in recalled.context
    assert recalled.conflicts == []


def test_search_is_diagnostic_and_never_records_recall(settings: Settings) -> None:
    compile_decision(settings)
    memory = service(settings)
    path = "concepts/atlas-record-store.md"
    before = memory.search(SearchInput(query="Atlas record store"))
    assert not before.recorded
    assert next(h for h in before.results if h.path == path).strength is None
    assert memory.search(SearchInput(query="Atlas record store")).results[0].strength is None
    memory.recall(RecallInput(query="Atlas record store"))
    after = memory.search(SearchInput(query="Atlas record store"))
    assert next(h for h in after.results if h.path == path).strength is not None


def test_recall_of_nothing_records_nothing(settings: Settings) -> None:
    recalled = service(settings).recall(RecallInput(query="zebra migration"))
    assert (recalled.context, recalled.included, recalled.recorded) == ("", [], False)


# -- curation -------------------------------------------------------------------------


def test_curation_is_bounded_and_reports_what_remains(settings: Settings) -> None:
    memory = service(settings)
    for n in range(3):
        memory.capture(turn(f"{DECISION_USER} Variant {n}.", turn_id=f"t{n}"))
    with pytest.raises(ValidationError):
        CurateInput(limit=MAX_BATCH + 1)
    deterministic = service(replace(settings, curator="deterministic"))
    run = deterministic.curate(CurateInput(limit=2))
    assert (run.curated, run.failed, run.pending) == (2, 0, 1)
    assert deterministic.curate(CurateInput(limit=2)).pending == 0
    assert deterministic.curate(CurateInput()).curated == 0  # nothing left: a no-op


# -- conflicts and authorized correction ----------------------------------------------


def test_contradicting_owner_input_opens_a_conflict_and_supersedes_nothing(
    settings: Settings,
) -> None:
    revision = compile_decision(settings)
    memory = service(settings)
    result = memory.capture(correction_turn(revision, "Atlas stores its records in DuckDB files."))
    assert result.status == "captured"
    [conflict] = result.conflicts
    assert conflict.status == "open" and conflict.id
    assert (conflict.note, conflict.revision) == ("atlas-record-store", revision)
    assert conflict.current == STORE_ITEM["content"]
    assert conflict.proposed == "Atlas stores its records in DuckDB files."
    note = memory.studio.lifecycle.note("atlas-record-store")
    assert note is not None and note.current.id == revision and note.history == []
    # The correction turn is held: curation must not silently supersede the note.
    assert memory.studio.lifecycle.curate(lambda p: json.dumps([STORE_ITEM])).curated == 0
    # Recall keeps answering from current knowledge but flags the open conflict.
    recalled = service(settings).recall(RecallInput(query="Atlas record store"))
    assert [c.id for c in recalled.conflicts] == [conflict.id]


def test_capturing_the_same_correction_again_is_idempotent(settings: Settings) -> None:
    revision = compile_decision(settings)
    first = service(settings).capture(correction_turn(revision, "DuckDB files."))
    again = service(settings).capture(correction_turn(revision, "DuckDB files."))
    assert again.status == "duplicate"
    assert [c.id for c in again.conflicts] == [c.id for c in first.conflicts]
    assert service(settings).stats().conflicts.open == 1


def test_agreeing_unknown_and_stale_claims_open_no_conflict(settings: Settings) -> None:
    revision = compile_decision(settings)
    memory = service(settings)
    claims = [
        {"note": "atlas-record-store", "revision": revision, "statement": STORE_ITEM["content"]},
        {"note": "no-such-note", "revision": revision, "statement": "Anything."},
        {"note": "atlas-record-store", "revision": "rev-old", "statement": "DuckDB files."},
    ]
    result = memory.capture(
        turn(
            "Atlas keeps SQLite as the record store, as decided before, right?", contradicts=claims
        )
    )
    assert [c.status for c in result.conflicts] == ["no-conflict", "unknown-note", "stale-recall"]
    assert result.conflicts[2].revision == revision  # the current one, to recall again
    assert all(c.id is None for c in result.conflicts)
    assert memory.stats().conflicts.open == 0


def test_authorized_correction_supersedes_with_history_and_provenance(
    settings: Settings,
) -> None:
    revision = compile_decision(settings)
    captured = service(settings).capture(
        correction_turn(revision, "Atlas stores its records in DuckDB files.")
    )
    conflict = captured.conflicts[0]
    assert conflict.id is not None
    memory = service(settings)
    applied = memory.correct(
        CorrectInput(conflict_id=conflict.id, revision=revision, authorized=True)
    )
    assert (applied.status, applied.superseded) == ("applied", revision)
    note = memory.studio.lifecycle.note("atlas-record-store")
    assert isinstance(note, CompiledNote)
    assert note.current.id == applied.revision
    assert note.current.content == "Atlas stores its records in DuckDB files."
    assert note.current.capture_ids == [captured.id]
    [old] = note.history
    assert old.id == revision and old.valid_to is not None
    capture = memory.studio.lifecycle.capture_record(str(captured.id))
    assert capture is not None and capture.curated_at is not None  # released, not re-curated
    assert capture.note_ids == ["atlas-record-store"]
    again = memory.correct(
        CorrectInput(conflict_id=conflict.id, revision=revision, authorized=True)
    )
    assert (again.status, again.revision) == ("already-applied", applied.revision)
    recalled = service(settings).recall(RecallInput(query="Atlas record store DuckDB"))
    assert "DuckDB files" in recalled.context and recalled.conflicts == []


def test_a_correction_spanning_notes_links_its_turn_to_every_corrected_note(
    settings: Settings,
) -> None:
    memory = service(settings)
    memory.capture(turn(DECISION_USER, turn_id="t-decision"))
    backups = {"type": "concept", "name": "Atlas backups", "content": "Backups go to SQLite dumps."}
    assert memory.studio.lifecycle.curate(lambda p: json.dumps([STORE_ITEM, backups])).curated == 1
    store = memory.studio.lifecycle.note("atlas-record-store")
    dumps = memory.studio.lifecycle.note("atlas-backups")
    assert store is not None and dumps is not None
    captured = memory.capture(
        turn(
            "No, that is outdated: Atlas now uses DuckDB files and Parquet backups, not SQLite.",
            "Understood. That contradicts two stored notes, so I will ask before changing them.",
            turn_id="t-fix",
            contradicts=[
                {
                    "note": "atlas-record-store",
                    "revision": store.current.id,
                    "statement": "DuckDB.",
                },
                {"note": "atlas-backups", "revision": dumps.current.id, "statement": "Parquet."},
            ],
        )
    )
    for conflict, note in zip(captured.conflicts, (store, dumps), strict=True):
        assert conflict.id is not None
        memory.correct(
            CorrectInput(conflict_id=conflict.id, revision=note.current.id, authorized=True)
        )
    capture = memory.studio.lifecycle.capture_record(str(captured.id))
    assert capture is not None
    assert sorted(capture.note_ids) == ["atlas-backups", "atlas-record-store"]


def test_correction_requires_explicit_authorization() -> None:
    with pytest.raises(ValidationError):
        CorrectInput.model_validate({"conflict_id": "c", "revision": "r", "authorized": False})
    with pytest.raises(ValidationError):
        CorrectInput.model_validate({"conflict_id": "c", "revision": "r"})


def test_stale_or_wrong_authorization_fails_and_changes_nothing(settings: Settings) -> None:
    revision = compile_decision(settings)
    first = service(settings).capture(correction_turn(revision, "DuckDB files.", "t-a"))
    second = service(settings).capture(correction_turn(revision, "Parquet files.", "t-b"))
    a, b = first.conflicts[0].id, second.conflicts[0].id
    assert a and b and a != b
    memory = service(settings)
    with pytest.raises(CorrectionError, match="revision"):
        memory.correct(CorrectInput(conflict_id=a, revision="rev-other", authorized=True))
    with pytest.raises(CorrectionError, match="unknown"):
        memory.correct(
            CorrectInput(conflict_id="conflict-none", revision=revision, authorized=True)
        )
    memory.correct(CorrectInput(conflict_id=a, revision=revision, authorized=True))
    with pytest.raises(CorrectionError, match="stale"):
        memory.correct(CorrectInput(conflict_id=b, revision=revision, authorized=True))
    note = memory.studio.lifecycle.note("atlas-record-store")
    assert note is not None and note.current.content == "DuckDB files."
    stats = memory.stats().conflicts
    assert (stats.open, stats.applied, stats.stale) == (0, 1, 1)


def test_a_stale_conflict_keeps_its_turn_held_until_an_authorized_correction(
    settings: Settings,
) -> None:
    revision = compile_decision(settings)
    [a] = service(settings).capture(correction_turn(revision, "DuckDB files.", "t-a")).conflicts
    stale = service(settings).capture(correction_turn(revision, "Parquet files.", "t-b"))
    memory = service(settings)
    assert a.id is not None
    current = memory.correct(CorrectInput(conflict_id=a.id, revision=revision, authorized=True))
    assert memory.stats().conflicts.stale == 1
    # Ordinary curation never files the stale turn, whatever the curator extracts.
    parquet = {**STORE_ITEM, "content": "Parquet files."}
    assert memory.studio.lifecycle.curate(lambda p: json.dumps([parquet])).curated == 0
    note = memory.studio.lifecycle.note("atlas-record-store")
    assert note is not None and note.current.content == "DuckDB files."
    assert memory.stats().captures.held == 1
    # Claiming again against the exact current revision opens a new conflict ...
    again = service(settings).capture(correction_turn(current.revision, "Parquet files.", "t-b"))
    assert again.status == "duplicate" and again.id == stale.id
    [reopened] = again.conflicts
    assert reopened.status == "open" and reopened.id not in (a.id, stale.conflicts[0].id)
    assert memory.studio.lifecycle.curate(lambda p: json.dumps([parquet])).curated == 0
    # ... and only the owner's authorized correction advances it.
    assert reopened.id is not None
    memory.correct(
        CorrectInput(conflict_id=reopened.id, revision=current.revision, authorized=True)
    )
    note = memory.studio.lifecycle.note("atlas-record-store")
    assert note is not None and note.current.content == "Parquet files."
    assert [r.content for r in note.history] == [STORE_ITEM["content"], "DuckDB files."]
    assert memory.stats().captures.held == 0


def test_a_contradicting_turn_is_never_curatable_before_its_conflict_exists(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = compile_decision(settings)
    memory = service(settings)
    other = service(settings)  # another process curating concurrently
    duckdb = {**STORE_ITEM, "content": "DuckDB files."}
    insert = memory.studio.stock.store.insert_if_absent

    def insert_then_interleave(record: Any) -> bool:
        inserted = insert(record)
        other.studio.lifecycle.curate(lambda p: json.dumps([duckdb]))
        return inserted

    monkeypatch.setattr(memory.studio.stock.store, "insert_if_absent", insert_then_interleave)
    result = memory.capture(correction_turn(revision, "DuckDB files."))
    assert [c.status for c in result.conflicts] == ["open"]
    note = other.studio.lifecycle.note("atlas-record-store")
    assert note is not None and note.current.id == revision and note.history == []
    capture = other.studio.lifecycle.capture_record(str(result.id))
    assert capture is not None and capture.curated_at is None


def test_curation_rechecks_conflicts_raised_while_it_runs(settings: Settings) -> None:
    revision = compile_decision(settings)
    plain = turn(
        "No, that is outdated: Atlas now stores its records in DuckDB files, not SQLite.",
        "Understood. That contradicts the stored decision, so I will ask before changing it.",
        turn_id="t-fix",
    )
    assert service(settings).capture(plain).status == "captured"
    duckdb = {**STORE_ITEM, "content": "DuckDB files."}

    def curator_meanwhile_the_agent_flags_the_turn(prompt: str) -> str:
        flagged = service(settings).capture(correction_turn(revision, "DuckDB files."))
        assert [c.status for c in flagged.conflicts] == ["open"]
        return json.dumps([duckdb])

    run = service(settings).studio.lifecycle.curate(curator_meanwhile_the_agent_flags_the_turn)
    assert run.curated == 0
    note = service(settings).studio.lifecycle.note("atlas-record-store")
    assert note is not None and note.current.id == revision and note.history == []


# -- stats ----------------------------------------------------------------------------


def test_stats_report_counts_and_health_without_paths_or_contents(settings: Settings) -> None:
    revision = compile_decision(settings)
    memory = service(settings)
    memory.capture(correction_turn(revision, "DuckDB files."))
    memory.recall(RecallInput(query="Atlas record store"))
    stats = memory.stats()
    assert (stats.captures.total, stats.captures.curated, stats.captures.held) == (2, 1, 1)
    assert (stats.notes.current, stats.notes.revisions, stats.notes.superseded) == (1, 1, 0)
    assert stats.conflicts.open == 1
    assert stats.recall.recalled_notes >= 1 and stats.recall.total_recalls >= 1
    assert stats.index.compiled == 1 and stats.index.days >= 1
    assert stats.graph.dead_links == 0
    dumped = stats.model_dump_json()
    assert str(settings.data_dir) not in dumped and "vault" not in dumped
    assert "SQLite" not in dumped and "DuckDB" not in dumped and SESSION not in dumped
