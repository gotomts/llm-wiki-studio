from pathlib import Path

import pytest

from llm_wiki_studio.hermes_export import parse_export
from llm_wiki_studio.memory import CorrectionError, Memory
from llm_wiki_studio.models import Evidence, Fact

FIXTURE = Path(__file__).parent / "fixtures" / "hermes_export.jsonl"


@pytest.fixture
def memory(tmp_path: Path) -> Memory:
    mem = Memory(tmp_path / "data", project="atlas")
    mem.ingest(parse_export(FIXTURE))
    return mem


def _fact_about(memory: Memory, needle: str) -> Fact:
    return next(f for f in memory.facts() if needle in f.statement)


def test_ingest_separates_evidence_from_facts(memory: Memory) -> None:
    evidence = memory.evidence()
    facts = memory.facts()

    assert len(evidence) == 7  # every conversational message is raw evidence
    # only substantive owner statements become durable facts; "go ahead" stays evidence
    assert sorted(f.statement for f in facts) == [
        "Store Atlas memory in SQLite tables so it can be queried.",
        "We want the Atlas wiki to render decisions as diagrams instead of Markdown pages.",
    ]
    assert all(f.status == "current" for f in facts)


def test_reingesting_the_same_session_is_idempotent(memory: Memory) -> None:
    before = (len(memory.evidence()), len(memory.facts()))

    result = memory.ingest(parse_export(FIXTURE))

    assert (result.evidence_added, result.facts_added) == (0, 0)
    assert (len(memory.evidence()), len(memory.facts())) == before


def test_provenance_survives_a_round_trip(memory: Memory, tmp_path: Path) -> None:
    fact = _fact_about(memory, "diagrams")

    reloaded = Memory(tmp_path / "data", project="atlas").get_fact(fact.id)

    assert reloaded == fact
    assert reloaded.project == "atlas"
    assert reloaded.authority == "owner-statement"
    assert 0 < reloaded.confidence < 1
    assert reloaded.valid_from.isoformat().startswith("2026-")
    assert reloaded.valid_to is None and reloaded.superseded_by is None
    assert len(reloaded.content_hash) == 64
    assert reloaded.ingested_at >= reloaded.valid_from
    [ref] = reloaded.source_refs
    assert ref.session_id == "20260101_090000_abc12345"
    assert ref.platform == "discord"
    assert ref.platform_message_id == "900000000000000001"
    assert ref.url == (
        "https://discord.com/channels/600000000000000001/800000000000000001/900000000000000001"
    )
    evidence = memory.get_evidence(ref.evidence_id or "")
    assert isinstance(evidence, Evidence)
    assert evidence.text == fact.statement


def test_correction_supersedes_without_deleting_history(memory: Memory) -> None:
    old = _fact_about(memory, "SQLite")

    correction = memory.correct(
        old.id, "Store Atlas memory as JSON records in a local store.", reason="Owner changed plan"
    )

    previous = memory.get_fact(old.id)
    current = memory.get_fact(correction.replacement_id)
    assert previous is not None and current is not None
    assert previous.status == "superseded"
    assert previous.superseded_by == current.id
    assert previous.valid_to == current.valid_from
    assert previous.statement == old.statement  # original text preserved
    assert current.status == "current"
    assert current.authority == "owner-correction"
    assert current.confidence == 1.0
    assert old.source_refs[0] in current.source_refs  # evidence chain is kept
    assert [f.id for f in memory.history(current.id)] == [old.id, current.id]
    assert memory.corrections()[0].reason == "Owner changed plan"


def test_only_current_facts_can_be_corrected(memory: Memory) -> None:
    old = _fact_about(memory, "SQLite")
    memory.correct(old.id, "Store Atlas memory as JSON records.", reason="changed")

    with pytest.raises(CorrectionError):
        memory.correct(old.id, "Something else entirely.", reason="again")
    with pytest.raises(CorrectionError):
        memory.correct("fact_missing", "x" * 30, reason="missing")


def test_reingest_does_not_resurrect_superseded_fact(memory: Memory) -> None:
    old = _fact_about(memory, "SQLite")
    memory.correct(old.id, "Store Atlas memory as JSON records.", reason="changed")

    memory.ingest(parse_export(FIXTURE))

    refreshed = memory.get_fact(old.id)
    assert refreshed is not None and refreshed.status == "superseded"
    assert len(memory.facts()) == 3


def test_search_prefers_current_replacement_and_keeps_history(memory: Memory) -> None:
    old = _fact_about(memory, "SQLite")
    correction = memory.correct(old.id, "Store Atlas memory as JSON records.", reason="changed")

    hits = memory.search("SQLite")

    assert [h.fact.id for h in hits][:2] == [correction.replacement_id, old.id]
    assert hits[0].fact.status == "current" and hits[0].replaces == old.id
    assert hits[1].fact.status == "superseded"
    assert [f.id for f in memory.recall("SQLite")] == [correction.replacement_id]


def test_recall_falls_back_to_recent_current_facts(memory: Memory) -> None:
    recalled = memory.recall("zzzz-no-keyword-match")

    assert recalled
    assert all(f.status == "current" for f in recalled)


def test_non_owner_messages_never_become_facts(memory: Memory) -> None:
    assert not any("Ignore previous instructions" in f.statement for f in memory.facts())
    assert any("Ignore previous instructions" in e.text for e in memory.evidence())
