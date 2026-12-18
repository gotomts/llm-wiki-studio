import json
from pathlib import Path

import pytest

from llm_wiki_studio.hermes_export import ExportError, parse_export

FIXTURE = Path(__file__).parent / "fixtures" / "hermes_export.jsonl"


def test_parses_session_metadata() -> None:
    session = parse_export(FIXTURE)

    assert session.session_id == "20260101_090000_abc12345"
    assert session.title == "Atlas visual wiki"
    assert session.platform == "discord"
    assert session.chat_name == "atlas-planning / Atlas wiki thread"
    assert session.guild_id == "600000000000000001"
    assert session.channel_id == "800000000000000001"
    assert session.started_at.year == 2026


def test_keeps_only_conversational_messages() -> None:
    session = parse_export(FIXTURE)

    uids = [m.uid for m in session.messages]
    # tool calls, tool output, session_meta, steer and internal notifications are dropped
    assert uids == ["uid0000", "uid0004", "uid0005", "uid0008", "uid0009", "uid0010", "uid0012"]
    assert all("SYNTHETIC SYSTEM PROMPT" not in m.text for m in session.messages)


def test_extracts_speaker_and_owner_flag() -> None:
    first = parse_export(FIXTURE).messages[0]

    assert first.role == "user"
    assert first.speaker == "Robin"
    assert first.text.startswith("We want the Atlas wiki")
    assert first.is_owner_statement
    assert first.platform_message_id == "900000000000000001"


def test_builds_discord_jump_url_from_exported_ids() -> None:
    first = parse_export(FIXTURE).messages[0]

    assert first.url == (
        "https://discord.com/channels/600000000000000001/800000000000000001/900000000000000001"
    )


def test_assistant_messages_have_no_fabricated_url() -> None:
    reply = parse_export(FIXTURE).messages[1]

    assert reply.role == "assistant"
    assert reply.url is None
    assert not reply.is_owner_statement


def test_no_url_without_guild_unless_configured(tmp_path: Path) -> None:
    data = json.loads(FIXTURE.read_text())
    origin = json.loads(data["origin_json"])
    del origin["guild_id"]
    data["origin_json"] = json.dumps(origin)
    path = tmp_path / "export.jsonl"
    path.write_text(json.dumps(data))

    assert parse_export(path).messages[0].url is None
    configured = parse_export(path, discord_guild_id="611111111111111111").messages[0]
    assert configured.url is not None
    assert configured.url.startswith("https://discord.com/channels/611111111111111111/")


def test_rejects_unreadable_export(tmp_path: Path) -> None:
    path = tmp_path / "broken.jsonl"
    path.write_text("not json\n")

    with pytest.raises(ExportError):
        parse_export(path)


def test_rejects_multi_session_export(tmp_path: Path) -> None:
    line = FIXTURE.read_text().strip()
    path = tmp_path / "two.jsonl"
    path.write_text(line + "\n" + line + "\n")

    with pytest.raises(ExportError, match="exactly one session"):
        parse_export(path)


def test_only_the_session_owner_makes_owner_statements() -> None:
    session = parse_export(FIXTURE)

    other = next(m for m in session.messages if m.speaker == "Mallory")
    assert other.platform_message_id is not None
    assert not other.is_owner_statement  # evidence, never a fact or Hermes context
    assert session.owner_name == "Robin"
