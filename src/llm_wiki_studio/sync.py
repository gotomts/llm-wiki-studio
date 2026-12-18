"""Incremental, idempotent synchronization of configured Hermes Discord sessions.

Discovery uses `hermes sessions list --source <source>`: it is the supported interface
that includes open (still active) sessions. Filtered `sessions export` only matches
ended sessions, and long-lived Discord threads stay open.

A listed session id is exported once, redacted and into a temporary directory, to learn
its Discord thread and parent channel. Sessions outside `sync_chat_ids` leave only a
cursor holding those ids, never content, and are not exported again.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
from pathlib import Path

from llm_wiki_studio.config import Settings
from llm_wiki_studio.curation import (
    CurationError,
    build_prompt,
    deterministic_curation,
    parse_curation,
)
from llm_wiki_studio.hermes import HermesClient, HermesError
from llm_wiki_studio.hermes_export import ExportedSession, ExportError, parse_export
from llm_wiki_studio.models import (
    StudioSession,
    SyncCursor,
    SyncRun,
    Topic,
    content_hash,
    utcnow,
)
from llm_wiki_studio.stock import Stock

# Sessions of these sources are written by tools (Studio curation among them).
TOOL_SOURCES = {"tool"}


class SyncError(RuntimeError):
    """Synchronization is not configured safely."""


def change_key(session: ExportedSession) -> str:
    messages = [[m.uid, content_hash(m.text)] for m in session.messages]
    return content_hash(json.dumps([session.title, session.chat_name, messages]))


class Syncer:
    def __init__(self, settings: Settings, stock: Stock, hermes: HermesClient) -> None:
        self.settings = settings
        self.stock = stock
        self.hermes = hermes

    def run_once(self) -> SyncRun:
        settings = self.settings
        if not settings.sync_chat_ids:
            raise SyncError(
                "set LLM_WIKI_STUDIO_SYNC_CHAT_IDS to the Discord thread or channel ids to sync"
            )
        store = self.stock.store
        run = SyncRun(id="last", started_at=utcnow(), finished_at=utcnow())
        wanted = set(settings.sync_chat_ids)
        try:
            rows = self.hermes.list_sessions(source=settings.sync_source, limit=settings.sync_limit)
        except HermesError as exc:
            run.errors.append(f"listing sessions: {exc}")
            rows = []
        own = {s.id for s in store.all(StudioSession)}
        tmp_root = settings.data_dir / "tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        for row in rows:
            run.listed += 1
            cursor = store.get(SyncCursor, row.session_id)
            if row.session_id in own or (cursor and cursor.source != settings.sync_source):
                run.excluded += 1
                continue
            if cursor and not wanted & set(cursor.chat_ids):
                continue
            try:
                session = self._export(row.session_id, tmp_root)
            except (HermesError, ExportError) as exc:
                run.errors.append(f"session {row.session_id}: {exc}")
                continue
            chats = [c for c in (session.channel_id, session.parent_chat_id) if c]
            now = utcnow()
            if session.source != settings.sync_source or session.source in TOOL_SOURCES:
                run.excluded += 1
                store.put(
                    SyncCursor(
                        id=row.session_id, source=session.source, chat_ids=chats, checked_at=now
                    )
                )
                continue
            if not wanted & set(chats):
                store.put(
                    SyncCursor(
                        id=row.session_id, source=session.source, chat_ids=chats, checked_at=now
                    )
                )
                continue
            run.matched += 1
            key = change_key(session)
            if cursor and cursor.change_key == key:
                continue
            topic_id = self.stock.ingest(session)
            run.changed += 1
            store.put(
                SyncCursor(
                    id=row.session_id,
                    source=session.source,
                    chat_ids=chats,
                    change_key=key,
                    topic_id=topic_id,
                    checked_at=now,
                )
            )
        for topic in self.stock.topics():
            if topic.curated_hash != topic.content_hash:
                run.curated += self._curate(topic, run.errors)
        run.finished_at = utcnow()
        store.put(run)
        return run

    def _export(self, session_id: str, tmp_root: Path) -> ExportedSession:
        with tempfile.TemporaryDirectory(dir=tmp_root) as tmp:
            path = self.hermes.export_session(session_id, Path(tmp))
            return parse_export(path, discord_guild_id=self.settings.discord_guild_id)

    def _curate(self, topic: Topic, errors: list[str]) -> int:
        evidence = self.stock.evidence(topic.id)
        if self.settings.curator == "hermes":
            try:
                answer = self.hermes.curate(
                    build_prompt(topic.source_title, evidence, topic.current_knowledge)
                )
                if answer.session_id:
                    self.stock.store.put(StudioSession(id=answer.session_id, created_at=utcnow()))
                uids = {e.source.message_uid for e in evidence if e.source.message_uid}
                curation = parse_curation(answer.text, known_uids=uids)
            except (HermesError, CurationError) as exc:
                errors.append(f"curating {topic.id}: {exc}")
                if topic.curated_by == "hermes":
                    return 0  # keep the earlier Hermes curation; retried next pass
                fallback = deterministic_curation(topic.source_title, evidence)
                self.stock.apply_curation(topic.id, fallback, by="deterministic", curated_hash=None)
                return 0
            self.stock.apply_curation(
                topic.id, curation, by="hermes", curated_hash=topic.content_hash
            )
            return 1
        fallback = deterministic_curation(topic.source_title, evidence)
        self.stock.apply_curation(
            topic.id, fallback, by="deterministic", curated_hash=topic.content_hash
        )
        return 1

    def watch(self, interval: float, stop: threading.Event) -> None:
        """Run passes every `interval` seconds until `stop` is set; a failed pass is reported."""
        while not stop.is_set():
            try:
                run = self.run_once()
                print(
                    f"sync: {run.matched} matched, {run.changed} changed, "
                    f"{run.curated} curated, {len(run.errors)} errors",
                    file=sys.stderr,
                )
            except Exception as exc:  # noqa: BLE001 - keep the companion process alive
                print(f"sync failed: {exc}", file=sys.stderr)
            stop.wait(interval)
