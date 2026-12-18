"""Composition root shared by the CLI and the Web app."""

from __future__ import annotations

from llm_wiki_studio.config import Settings
from llm_wiki_studio.hermes import HermesClient
from llm_wiki_studio.models import SyncRun
from llm_wiki_studio.stock import Stock
from llm_wiki_studio.sync import Syncer


class Studio:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.stock = Stock(settings.data_dir, max_artifact_bytes=settings.max_artifact_bytes)
        self.hermes = HermesClient(
            settings.hermes_command, home=settings.hermes_home, timeout=settings.hermes_timeout
        )
        self.syncer = Syncer(settings, self.stock, self.hermes)

    def sync(self) -> SyncRun:
        return self.syncer.run_once()

    def artifact_url(self, key: str) -> str:
        return f"{self.settings.public_url}/artifacts/{key}"
