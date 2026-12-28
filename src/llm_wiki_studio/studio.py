"""Composition root shared by the CLI and the Web app."""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

from llmwiki.core.harness import ContextMemoryHarness

from llm_wiki_studio.config import Settings
from llm_wiki_studio.graph import NoteGraph
from llm_wiki_studio.hermes import HermesClient
from llm_wiki_studio.lifecycle import MAX_BATCH, CurationRun, Lifecycle
from llm_wiki_studio.models import ArtifactVersion, StudioSession, SyncRun, utcnow
from llm_wiki_studio.questions import Destination, DiscordClient, RateLimit, destination
from llm_wiki_studio.recall import Recall
from llm_wiki_studio.stock import Stock
from llm_wiki_studio.sync import Syncer
from llm_wiki_studio.wiki import engine_config

LOCK_FILE = "curation.lock"
REQUEST_FILE = "curation.request"
LOG_FILE = "curation.log"
AUTO_RUNS = 2  # an automatic owner's run plus one continuation for requests meanwhile
QUESTIONS_PER_WINDOW, QUESTION_WINDOW = 10, 600.0  # Discord posts per 10 minutes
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
        token = settings.discord_bot_token
        self.discord = DiscordClient(token, api_base=settings.discord_api_base) if token else None
        self.question_limit = RateLimit(QUESTIONS_PER_WINDOW, QUESTION_WINDOW)

    def sync(self) -> SyncRun:
        return self.syncer.run_once()

    # -- curation runs: one at a time per data directory --------------------------------
    #
    # `curation.lock` is held (flock) by the one run in progress; the kernel releases it
    # when its holder exits, so a crashed run never blocks curation. Automatic curation
    # never queues: a captured turn touches `curation.request` and, only if no run holds
    # the lock, takes it and hands it to a new `curate --auto` process (the owner). The
    # owner clears the request as each run starts and lets go of the lock after it, so a
    # waiting `curate` goes next; if a request arrived meanwhile it takes the lock back
    # for one more run, AUTO_RUNS runs at most. Anything left waits for the next captured
    # turn or a catch-up. A stale request only ever costs one bounded run.

    def _lock(self, *, wait: bool) -> IO[str] | None:
        """An open, locked `curation.lock`, or None when a run holds it and `wait` is false."""
        handle = (self.settings.data_dir / LOCK_FILE).open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            handle.close()
            return None
        return handle

    @contextmanager
    def curation_lock(self, *, wait: bool) -> Iterator[bool]:
        """Hold the curation lock; yields False when a run holds it and `wait` is false."""
        handle = self._lock(wait=wait)
        try:
            yield handle is not None
        finally:
            if handle is not None:
                handle.close()  # closing the file releases the lock

    def curate(self, limit: int = MAX_BATCH, *, wait: bool = False) -> CurationRun:
        """Curate up to `limit` pending turns with the configured curator, as the only
        curation run; without `wait`, a run already in progress makes this one `busy`."""
        with self.curation_lock(wait=wait) as held:
            return self._curate(limit) if held else CurationRun(busy=True)

    def _curate(self, limit: int) -> CurationRun:
        generate = self._hermes_generate if self.settings.curator == "hermes" else None
        return self.lifecycle.curate(generate, limit)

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
        """Ask for automatic curation after a captured turn; never waits.

        If no run holds the lock, a new owner process takes it over and curates
        `auto_curate` turns; otherwise the run in progress serves the request. The owner
        outlives its caller, an MCP request or server. Curation errors are recorded on
        the turns; an owner that cannot start or crashes leaves them pending (and its
        output in `curation.log`). False when automatic curation is off or the request
        cannot be made: the capture stands either way.
        """
        if self.settings.auto_curate == 0:
            return False
        try:
            (self.settings.data_dir / REQUEST_FILE).touch()
            handle = self._lock(wait=False)
            if handle is None:
                return True  # the owner will see the request
            # ponytail: append-only log of crashed runs; rotate it if it ever grows.
            with handle, (self.settings.data_dir / LOG_FILE).open("a") as log:
                lock = handle.fileno()  # the owner inherits it, and with it the lock
                subprocess.Popen(  # noqa: S603 - a fixed argument array, never a shell
                    [*AUTO_COMMAND, "--lock-fd", str(lock)],
                    pass_fds=(lock,),
                    env={**os.environ, **self.settings.curation_env()},
                    stdin=subprocess.DEVNULL,  # never the MCP server's stdio pipes
                    stdout=subprocess.DEVNULL,
                    stderr=log,
                    start_new_session=True,
                )
        except OSError:
            return False
        return True

    def serve_requests(self, lock: IO[str]) -> list[CurationRun]:
        """The owner of automatic curation, holding the lock it was handed: one run, and
        one more for each request that arrived meanwhile, at most AUTO_RUNS in all."""
        request = self.settings.data_dir / REQUEST_FILE
        runs: list[CurationRun] = []
        handle: IO[str] | None = lock
        while handle is not None:
            with handle:
                request.unlink(missing_ok=True)
                runs.append(self._curate(self.settings.auto_curate))
            # A request made during the run found the lock held and left it to this owner;
            # if another owner or a waiting run has the lock now, it is theirs to serve.
            asked = len(runs) < AUTO_RUNS and request.exists()
            handle = self._lock(wait=False) if asked else None
        return runs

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

    def review_url(self, key: str, number: int) -> str:
        return f"{self.artifact_url(key)}/versions/{number}/review"

    def question_destination(self, version: ArtifactVersion) -> Destination | None:
        """Where questions about `version` go: its recorded thread, if Studio reads it."""
        allowed = {*self.settings.sync_chat_ids, *(t.chat_id for t in self.stock.topics())}
        return destination(
            version, allowed={c for c in allowed if c}, guild_id=self.settings.discord_guild_id
        )
