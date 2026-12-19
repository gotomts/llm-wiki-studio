import json

import pytest

from llm_wiki_studio.artifacts import ArtifactInput
from llm_wiki_studio.lifecycle import FOLDERS, TurnInput
from llm_wiki_studio.models import SourceRef
from llm_wiki_studio.studio import Studio
from tests.conftest import FakeHermes
from tests.synthetic import ATLAS_THREAD, START, message, session

TOPIC = f"discord-{ATLAS_THREAD}"
HTML = b"<!DOCTYPE html><html><body><svg><text>Atlas</text></svg></body></html>"


def register(studio: Studio, **overrides: object) -> None:
    fields: dict[str, object] = {
        "key": "atlas-architecture",
        "title": "Atlas architecture diagram",
        "description": "Visual map of the stock pipeline",
        "html": HTML,
        "source_type": "hermes",
    }
    fields.update(overrides)
    studio.stock.artifacts.register(ArtifactInput.model_validate(fields))


def kinds(studio: Studio, query: str) -> list[tuple[str, str, str]]:
    return [
        (h.kind, record.id, h.via)
        for h in studio.stock.search(query)
        if (record := h.topic or h.note or h.artifact)
    ]


def compile_note(studio: Studio, turn_id: str, user: str, *items: dict[str, str]) -> None:
    """Capture one synthetic agent turn and curate it into compiled Wiki notes."""
    studio.lifecycle.capture(
        TurnInput(
            source="hermes",
            session_id="20261201_090000_stock01",
            turn_id=turn_id,
            user=user,
            assistant="Recorded. The stock keeps this as a compiled note to find later.",
        )
    )
    assert studio.lifecycle.curate(lambda prompt: json.dumps(list(items))).curated == 1


LEDGER = {
    "type": "concept",
    "name": "Ledger cadence",
    "content": "The quarterly ledger review follows the quillwort checklist.",
}


def test_search_combines_topics_and_artifacts(studio: Studio, fake_hermes: FakeHermes) -> None:
    studio.sync()
    register(studio, topic_ids=[TOPIC])
    assert ("topic", TOPIC, "stock") in kinds(studio, "rediscovery")  # curated summary
    assert ("artifact", "atlas-architecture", "stock") in kinds(studio, "diagram")


def test_a_phrase_from_the_conversation_finds_the_durable_topic(
    studio: Studio, fake_hermes: FakeHermes
) -> None:
    studio.sync()
    assert kinds(studio, "marmalade-ledger") == [("topic", TOPIC, "conversation")]


def test_a_curated_match_wins_over_a_conversation_match(
    studio: Studio, fake_hermes: FakeHermes, monkeypatch: pytest.MonkeyPatch
) -> None:
    studio.sync()
    evidence = studio.stock.evidence(TOPIC)[0]
    # The keyword index may rank a raw message above the topic's own note.
    ranked = [f"evidence.{evidence.id}", f"topic.{TOPIC}"]
    ranked = [f"concepts/{name}" for name in ranked]
    monkeypatch.setattr(studio.stock.wiki, "search", lambda query, top_k: ranked)
    assert kinds(studio, "Atlas Studio") == [("topic", TOPIC, "stock")]


def test_cjk_phrases_are_found(studio: Studio, fake_hermes: FakeHermes) -> None:
    fake_hermes.write(
        [
            session(
                "20260101_090000_abc12345",
                title="図解",
                messages=[
                    message("j1", "user", "視覚的なナレッジ在庫を作りたい", at=START + 1, pmid="1")
                ],
            )
        ]
    )
    studio.sync()
    assert ("topic", TOPIC, "conversation") in kinds(studio, "ナレッジ在庫")


def test_artifact_topic_and_source_round_trip(studio: Studio, fake_hermes: FakeHermes) -> None:
    studio.sync()
    # Linked by source session only: the topic still finds it, and back.
    register(studio, source=SourceRef(session_id="20260101_090000_abc12345"))
    # Linked by Discord thread only (a session not synchronized yet).
    register(studio, key="atlas-thread-sketch", source=SourceRef(chat_id=ATLAS_THREAD))
    register(studio, key="unrelated-sketch", source=SourceRef(chat_id="1"))
    topic = studio.stock.topic(TOPIC)
    assert topic is not None
    artifacts = studio.stock.artifacts_for(topic)
    assert sorted(a.id for a in artifacts) == ["atlas-architecture", "atlas-thread-sketch"]
    assert [t.id for t in studio.stock.topics_for(artifacts[0])] == [TOPIC]
    linked = studio.stock.artifacts.get("atlas-architecture")
    assert linked is not None and linked.sources[0].session_id == "20260101_090000_abc12345"


def test_recent_updates_mix_topics_and_artifacts(studio: Studio, fake_hermes: FakeHermes) -> None:
    studio.sync()
    register(studio, topic_ids=[TOPIC])
    recent = studio.stock.recent()
    assert recent[0].artifact is not None and recent[0].artifact.id == "atlas-architecture"
    assert recent[1].topic is not None and recent[1].topic.id == TOPIC


def test_search_returns_current_wiki_notes_beside_topics_and_artifacts(
    studio: Studio, fake_hermes: FakeHermes
) -> None:
    studio.sync()
    register(studio, topic_ids=[TOPIC], description="Atlas quillwort map")
    compile_note(studio, "t1", "Record how the Atlas ledger review works, please.", LEDGER)
    found = kinds(studio, "quillwort")
    assert ("note", "ledger-cadence", "stock") in found
    assert ("artifact", "atlas-architecture", "stock") in found
    assert ("topic", TOPIC, "stock") in kinds(studio, "rediscovery")


def test_raw_chronicle_captures_are_never_search_results(studio: Studio) -> None:
    compile_note(studio, "t1", "Remember the zephyrine draft for the Atlas ledger.", LEDGER)
    assert kinds(studio, "zephyrine") == []  # only in the captured turn
    assert kinds(studio, "quillwort") == [("note", "ledger-cadence", "stock")]


def test_superseded_note_text_is_not_a_current_result(studio: Studio) -> None:
    compile_note(studio, "t1", "Record how the Atlas ledger review works, please.", LEDGER)
    newer = {**LEDGER, "content": "The quarterly ledger review now follows the saxifrage list."}
    compile_note(studio, "t2", "Correction: the Atlas ledger review changed its checklist.", newer)
    assert kinds(studio, "quillwort") == []  # kept only in the note's history
    assert kinds(studio, "saxifrage") == [("note", "ledger-cadence", "stock")]


def test_a_note_is_one_result_whatever_its_projected_paths(studio: Studio) -> None:
    linking = {
        "type": "project",
        "name": "Atlas ledger",
        "content": "Reviews follow [[Ledger cadence]] each quarter.",
    }
    compile_note(studio, "t1", "Record how the Atlas ledger review works, please.", LEDGER, linking)
    note = studio.lifecycle.note("ledger-cadence")
    assert note is not None
    # A stale copy in another folder (the note's type changed) is not a second result.
    studio.stock.wiki.write_note(
        note.id, "Ledger cadence", LEDGER["content"], {}, FOLDERS["entity"]
    )
    assert kinds(studio, "quillwort") == [("note", "ledger-cadence", "stock")]
    found = kinds(studio, "Ledger cadence")
    assert found.count(("note", "ledger-cadence", "stock")) == 1
    assert ("note", "atlas-ledger", "stock") in found


def test_recent_additions_include_current_wiki_notes(
    studio: Studio, fake_hermes: FakeHermes
) -> None:
    studio.sync()
    register(studio, topic_ids=[TOPIC])
    compile_note(studio, "t1", "Record how the Atlas ledger review works, please.", LEDGER)
    recent = studio.stock.recent()
    assert recent[0].note is not None and recent[0].note.id == "ledger-cadence"
    assert {i.artifact.id for i in recent if i.artifact} == {"atlas-architecture"}
    assert {i.topic.id for i in recent if i.topic} == {TOPIC}
