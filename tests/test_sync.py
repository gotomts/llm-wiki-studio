import pytest

from llm_wiki_studio.models import Evidence, StudioSession
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.sync import SyncError
from tests.conftest import FakeHermes, with_settings
from tests.synthetic import (
    ATLAS_THREAD,
    OTHER_THREAD,
    PROJECT_CHANNEL,
    START,
    atlas_messages,
    message,
    session,
)

ATLAS = "20260101_090000_abc12345"
TOPIC = f"discord-{ATLAS_THREAD}"


def unrelated() -> dict[str, object]:
    return session(
        "20260102_101500_def67890",
        title="Private errands",
        thread=OTHER_THREAD,
        parent="811111111111111111",
        thread_name="Errands",
        messages=[message("u1", "user", "UNRELATED-SECRET-PLAN", at=START + 5, pmid="91")],
    )


def exports_of(fake: FakeHermes) -> list[str]:
    return [a[a.index("--session-id") + 1] for a in fake.calls() if a[:2] == ["sessions", "export"]]


def stored_text(studio: Studio) -> str:
    return " ".join(e.text for e in studio.stock.store.all(Evidence))


def test_sync_discovers_the_configured_thread_without_a_session_id(
    studio: Studio, fake_hermes: FakeHermes
) -> None:
    fake_hermes.write([session(ATLAS, title="Atlas", messages=atlas_messages()), unrelated()])
    run = studio.sync()
    assert (run.listed, run.matched, run.changed) == (2, 1, 1)
    assert [t.id for t in studio.stock.topics()] == [TOPIC]
    assert "UNRELATED-SECRET-PLAN" not in stored_text(studio)
    assert list((studio.settings.data_dir).rglob("*.jsonl")) == []  # exports never persist
    assert ["sessions", "list", "--source", "discord", "--limit", "50"] in fake_hermes.calls()


def test_parent_channel_filter_discovers_every_thread_in_the_channel(
    studio: Studio, fake_hermes: FakeHermes
) -> None:
    second = session(
        "20260103_101500_aaa11111",
        title="Atlas search",
        thread=OTHER_THREAD,
        thread_name="Atlas search",
        messages=[message("s1", "user", "Search must find topics.", at=START + 50, pmid="95")],
    )
    fake_hermes.write([session(ATLAS, title="Atlas", messages=atlas_messages()), second])
    studio = with_settings(studio, sync_chat_ids=(PROJECT_CHANNEL,))
    studio.sync()
    assert sorted(t.id for t in studio.stock.topics()) == [TOPIC, f"discord-{OTHER_THREAD}"]


def test_sync_requires_an_explicit_chat_filter(studio: Studio) -> None:
    with pytest.raises(SyncError, match="SYNC_CHAT_IDS"):
        with_settings(studio, sync_chat_ids=()).sync()


def test_repeated_sync_is_idempotent_and_skips_unrelated_sessions(
    studio: Studio, fake_hermes: FakeHermes
) -> None:
    fake_hermes.write([session(ATLAS, title="Atlas", messages=atlas_messages()), unrelated()])
    studio.sync()
    before = (studio.stock.topic(TOPIC), len(studio.stock.store.all(Evidence)))
    calls = len(fake_hermes.calls())
    run = studio.sync()
    assert (run.matched, run.changed, run.curated) == (1, 0, 0)
    assert (studio.stock.topic(TOPIC), len(studio.stock.store.all(Evidence))) == before
    later = fake_hermes.calls()[calls:]
    assert not any(a[0] == "chat" for a in later)  # no re-curation
    assert exports_of(fake_hermes).count("20260102_101500_def67890") == 1  # classified once


def test_only_a_changed_session_is_reprocessed(studio: Studio, fake_hermes: FakeHermes) -> None:
    fake_hermes.write([session(ATLAS, title="Atlas", messages=atlas_messages())])
    studio.sync()
    grown = [
        *atlas_messages(),
        message("m5", "user", "Add a library page.", at=START + 90, pmid="97"),
    ]
    fake_hermes.write([session(ATLAS, title="Atlas", messages=grown)])
    run = studio.sync()
    assert (run.changed, run.curated) == (1, 1)
    assert len(studio.stock.evidence(TOPIC)) == 5
    assert studio.stock.topic(TOPIC).last_message_at.timestamp() == START + 90  # type: ignore[union-attr]


def test_studio_created_and_tool_sessions_are_never_ingested(
    studio: Studio, fake_hermes: FakeHermes, monkeypatch: pytest.MonkeyPatch
) -> None:
    curation = session(
        "local-curation-1", title="Studio curation", source="tool", messages=atlas_messages()
    )
    fake_hermes.write([session(ATLAS, title="Atlas", messages=atlas_messages()), curation])
    monkeypatch.setenv("FAKE_HERMES_MODE", "list-all")  # a listing that leaks other sources
    first = studio.sync()
    assert first.excluded == 1
    assert studio.stock.store.get(StudioSession, "local-curation-1") is not None
    assert {e.source.session_id for e in studio.stock.store.all(Evidence)} == {ATLAS}
    studio.sync()
    assert exports_of(fake_hermes).count("local-curation-1") <= 1


def test_evidence_keeps_message_session_time_and_discord_provenance(
    studio: Studio, fake_hermes: FakeHermes
) -> None:
    studio.sync()
    first = studio.stock.evidence(TOPIC)[0]
    assert first.source.session_id == ATLAS
    assert first.source.message_uid == "m1"
    assert first.source.timestamp is not None and first.source.timestamp.timestamp() == START + 10
    assert first.source.url == (
        f"https://discord.com/channels/600000000000000001/{ATLAS_THREAD}/900000000000000001"
    )
    topic = studio.stock.topic(TOPIC)
    assert topic is not None
    assert topic.source_url == f"https://discord.com/channels/600000000000000001/{ATLAS_THREAD}"
    assert topic.session_ids == [ATLAS]
    assert topic.content_hash and topic.synced_at
