"""Parse a single-session `hermes sessions export --format jsonl` file."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SPEAKER_PREFIX = re.compile(r"^\[([^\]\n]{1,64})\]\s*")
# Hermes marks gateway-injected user turns (steering, notifications) with a display_kind.
INJECTED_KINDS = {"steer", "internal_notification"}
# Restatements repeat an earlier request after context compaction; they are not new statements.
INJECTED_METADATA = {"compaction_inflight_task_restatement"}


class ExportError(ValueError):
    """The export file cannot be used as evidence."""


@dataclass(frozen=True)
class ExportedMessage:
    uid: str
    role: str
    speaker: str | None
    text: str
    timestamp: datetime
    platform_message_id: str | None
    url: str | None
    from_owner: bool

    @property
    def is_owner_statement(self) -> bool:
        return self.role == "user" and self.platform_message_id is not None and self.from_owner


@dataclass(frozen=True)
class ExportedSession:
    session_id: str
    source: str
    title: str
    platform: str
    chat_name: str | None
    guild_id: str | None
    channel_id: str | None
    parent_chat_id: str | None
    started_at: datetime
    owner_name: str | None
    messages: list[ExportedMessage]


def discord_jump_url(
    guild_id: str | None, channel_id: str | None, message_id: str | None = None
) -> str | None:
    """A Discord jump URL to a message, or to the channel/thread without a message id."""
    if not (guild_id and channel_id) or not all(
        part.isdigit() for part in (guild_id, channel_id, message_id or "0")
    ):
        return None
    suffix = f"/{message_id}" if message_id else ""
    return f"https://discord.com/channels/{guild_id}/{channel_id}{suffix}"


def _timestamp(value: Any) -> datetime:
    return datetime.fromtimestamp(float(value), tz=UTC)


def _load_single(path: Path) -> dict[str, Any]:
    try:
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        records = [json.loads(line) for line in lines]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExportError(f"cannot read Hermes export {path.name}: {exc}") from exc
    if len(records) != 1 or not isinstance(records[0], dict):
        raise ExportError(f"expected exactly one session in {path.name}, found {len(records)}")
    return records[0]


def _is_conversational(raw: dict[str, Any]) -> bool:
    role, content = raw.get("role"), raw.get("content")
    if not isinstance(content, str) or not content.strip():
        return False
    if role == "user":
        metadata = raw.get("display_metadata") or {}
        return (
            raw.get("display_kind") not in INJECTED_KINDS
            and not INJECTED_METADATA & set(metadata)
            and bool(raw.get("platform_message_id"))
        )
    return role == "assistant" and not raw.get("tool_calls")


def parse_export(path: Path, *, discord_guild_id: str | None = None) -> ExportedSession:
    data = _load_single(path)
    try:
        origin = json.loads(data.get("origin_json") or "{}")
        platform = str(origin.get("platform") or data.get("source") or "unknown")
        guild_id = discord_guild_id or origin.get("guild_id")
        channel_id = origin.get("thread_id") or origin.get("chat_id") or data.get("chat_id")
        # The export has no per-message author id; the gateway's "[Name]" prefix compared
        # with the session originator is the only authorship signal it provides.
        owner_name = origin.get("user_name") or None
        messages = []
        for raw in data.get("messages") or []:
            if not _is_conversational(raw):
                continue
            text = raw["content"].strip()
            speaker = None
            if raw["role"] == "user" and (match := SPEAKER_PREFIX.match(text)):
                speaker, text = match.group(1), text[match.end() :]
            pmid = raw.get("platform_message_id") or None
            url = (
                discord_jump_url(guild_id, channel_id, pmid)
                if platform == "discord" and pmid
                else None
            )
            messages.append(
                ExportedMessage(
                    uid=str(raw.get("message_uid") or raw["id"]),
                    role=raw["role"],
                    speaker=speaker,
                    text=text,
                    timestamp=_timestamp(raw["timestamp"]),
                    platform_message_id=pmid,
                    url=url,
                    from_owner=speaker == owner_name,
                )
            )
        return ExportedSession(
            session_id=str(data["id"]),
            source=str(data.get("source") or platform),
            title=str(data.get("title") or data["id"]),
            platform=platform,
            chat_name=origin.get("chat_name") or data.get("display_name"),
            guild_id=guild_id,
            channel_id=channel_id,
            parent_chat_id=origin.get("parent_chat_id") or None,
            started_at=_timestamp(data["started_at"]),
            owner_name=owner_name,
            messages=messages,
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ExportError(f"unexpected Hermes export structure in {path.name}: {exc}") from exc
