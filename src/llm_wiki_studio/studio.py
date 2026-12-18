"""Composition root shared by the CLI and the Web app."""

from __future__ import annotations

from pathlib import Path

from llmwiki.core.harness import ContextMemoryHarness

from llm_wiki_studio.config import Settings
from llm_wiki_studio.graph import NoteGraph
from llm_wiki_studio.hermes import HermesClient
from llm_wiki_studio.lifecycle import MAX_BATCH, CurationRun, Lifecycle
from llm_wiki_studio.models import StudioSession, SyncRun, utcnow
from llm_wiki_studio.recall import Recall
from llm_wiki_studio.stock import Stock
from llm_wiki_studio.sync import Syncer
from llm_wiki_studio.wiki import engine_config


class Studio:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.stock = Stock(settings.data_dir, max_artifact_bytes=settings.max_artifact_bytes)
        self.hermes = HermesClient(
            settings.hermes_command, home=settings.hermes_home, timeout=settings.hermes_timeout
        )
        self.syncer = Syncer(settings, self.stock, self.hermes)
        self.lifecycle = Lifecycle(self.stock.store, self.stock.wiki)
        self.graph = NoteGraph(self.stock.wiki, self.lifecycle, self.rebuild_vault)
        self.recall = Recall(self.stock.wiki, self.lifecycle)

    def sync(self) -> SyncRun:
        return self.syncer.run_once()

    def curate(self, limit: int = MAX_BATCH) -> CurationRun:
        """Curate pending captured turns with the configured curator."""
        generate = self._hermes_generate if self.settings.curator == "hermes" else None
        return self.lifecycle.curate(generate, limit)

    def _hermes_generate(self, prompt: str) -> str:
        answer = self.hermes.curate(prompt)
        if answer.session_id:  # never synchronized back as a conversation
            self.stock.store.put(StudioSession(id=answer.session_id, created_at=utcnow()))
        return answer.text

    def rebuild_vault(self) -> None:
        """Delete the derived llmwiki vault and rebuild it from the authoritative records."""
        self.stock.wiki.reset()
        self.stock.project_all()
        self.lifecycle.project_all()

    def recover(self) -> None:
        """Delete all derived state (vault, engine index, link graph and memory strength)
        and rebuild it from the authority; the records and artifact files are not touched."""
        self.graph.rebuild()  # projects the records into a fresh vault, then the graph
        with ContextMemoryHarness(config=engine_config(self.stock.wiki.vault_path)) as harness:
            harness.build_index(force=True)

    def project_into(self, vault: Path) -> None:
        """Write the vault projection of the records into `vault`, leaving the live one."""
        shadow = Stock(self.settings.data_dir, vault=vault)
        try:
            shadow.project_all()
            Lifecycle(shadow.store, shadow.wiki).project_all()
        finally:
            shadow.store.close()

    def artifact_url(self, key: str) -> str:
        return f"{self.settings.public_url}/artifacts/{key}"
