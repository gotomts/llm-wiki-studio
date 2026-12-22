"""Composition root shared by the CLI and the Web app."""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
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

LOCK_FILE = "curation.lock"
LOG_FILE = "curation.log"
AUTO_COMMAND = [sys.executable, "-m", "llm_wiki_studio.cli", "curate", "--auto"]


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

    @contextmanager
    def curation_lock(self, *, wait: bool) -> Iterator[bool]:
        """The one curation run allowed at a time across every process on this data
        directory. Yields False when another run holds it and `wait` is false. The kernel
        releases the lock when its holder exits, so a crashed run never blocks curation."""
        with (self.settings.data_dir / LOCK_FILE).open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
                held = True
            except BlockingIOError:
                held = False
            yield held  # closing the file releases the lock

    def curate(self, limit: int = MAX_BATCH, *, wait: bool = False) -> CurationRun:
        """Curate up to `limit` pending turns with the configured curator, as the only
        curation run; without `wait`, a run already in progress makes this one `busy`."""
        generate = self._hermes_generate if self.settings.curator == "hermes" else None
        with self.curation_lock(wait=wait) as held:
            return self.lifecycle.curate(generate, limit) if held else CurationRun(busy=True)

    def catch_up(self, limit: int, max_batches: int) -> Iterator[CurationRun]:
        """Bounded runs one after another, each waiting its turn, until nothing is
        pending, a run curates nothing (only failing or held turns remain) or
        `max_batches` runs are done."""
        for _ in range(max_batches):
            run = self.curate(limit, wait=True)
            yield run
            if run.curated == 0 or self.lifecycle.pending() == 0:
                return

    def request_curation(self) -> bool:
        """Start one bounded curation run (`auto_curate` turns) in its own process.

        The run outlives its caller, an MCP request or server, and waits for a run in
        progress. Curation errors are recorded on the turns; a run that cannot start or
        crashes leaves them pending (and its output in `curation.log`). False when
        automatic curation is off or the process cannot start: the capture stands.
        """
        if self.settings.auto_curate == 0:
            return False
        # ponytail: append-only log of crashed runs; rotate it if it ever grows.
        try:
            with (self.settings.data_dir / LOG_FILE).open("a") as log:
                subprocess.Popen(  # noqa: S603 - a fixed argument array, never a shell
                    AUTO_COMMAND,
                    env={**os.environ, **self.settings.curation_env()},
                    stdin=subprocess.DEVNULL,  # never the MCP server's stdio pipes
                    stdout=subprocess.DEVNULL,
                    stderr=log,
                    start_new_session=True,
                )
        except OSError:
            return False
        return True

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
