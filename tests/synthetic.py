"""Builders for synthetic Hermes session exports and fake-Hermes state files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

GUILD = "600000000000000001"
PROJECT_CHANNEL = "800000000000000000"
ATLAS_THREAD = "800000000000000001"
OTHER_THREAD = "800000000000000002"
START = 1797000000.0


def message(
    uid: str,
    role: str,
    text: str,
    *,
    at: float,
    speaker: str | None = "Robin",
    pmid: str | None = None,
) -> dict[str, Any]:
    content = f"[{speaker}] {text}" if role == "user" and speaker else text
    return {
        "id": abs(hash(uid)) % 10**6,
        "message_uid": uid,
        "role": role,
        "content": content,
        "tool_calls": None,
        "timestamp": at,
        "platform_message_id": pmid,
        "display_kind": None,
        "display_metadata": None,
    }


def session(
    session_id: str,
    *,
    title: str,
    thread: str | None = ATLAS_THREAD,
    parent: str | None = PROJECT_CHANNEL,
    source: str = "discord",
    thread_name: str = "Atlas wiki thread",
    messages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    origin = {
        "platform": source,
        "chat_id": thread,
        "chat_name": f"atlas-planning / {thread_name}",
        "chat_type": "thread",
        "user_name": "Robin",
        "thread_id": thread,
        "parent_chat_id": parent,
        "guild_id": GUILD,
    }
    msgs = messages or []
    return {
        "id": session_id,
        "source": source,
        "chat_id": thread,
        "title": title,
        "origin_json": json.dumps(origin),
        "started_at": START,
        "last_activity_at": max([START, *(m["timestamp"] for m in msgs)]),
        "system_prompt": "SYNTHETIC SYSTEM PROMPT - must not be ingested",
        "messages": msgs,
    }


def atlas_messages() -> list[dict[str, Any]]:
    return [
        message(
            "m1",
            "user",
            "Build Atlas Studio so the team can rediscover decisions later.",
            at=START + 10,
            pmid="900000000000000001",
        ),
        message(
            "m2", "assistant", "Atlas Studio will keep topics and HTML artifacts.", at=START + 20
        ),
        message(
            "m3",
            "user",
            "Store the marmalade-ledger rule: artifacts are versioned, never overwritten.",
            at=START + 30,
            pmid="900000000000000002",
        ),
        message("m4", "assistant", "Noted: artifacts get immutable versions.", at=START + 40),
    ]


def write_state(path: Path, sessions: list[dict[str, Any]], **extra: Any) -> None:
    path.write_text(json.dumps({"sessions": sessions, **extra}))


def read_log(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    return [json.loads(line)["argv"] for line in path.read_text().splitlines()]
