"""Self-sustaining curation: an ordinary captured turn drives bounded curation.

The production path is `memory_capture` -> the capture commits -> one detached,
bounded `llm-wiki-studio curate --auto` process -> the configured curator (here the
synthetic Hermes CLI) -> the records. No test calls `memory_curate` to make progress.
Spawned curation processes are collected so every test waits for them to finish.
"""

import json
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from llm_wiki_studio import cli
from llm_wiki_studio.config import Settings
from llm_wiki_studio.lifecycle import MAX_BATCH
from llm_wiki_studio.memory import CaptureInput, CurateInput, MemoryService
from llm_wiki_studio.models import Capture, CompiledNote
from llm_wiki_studio.studio import AUTO_RUNS, LOCK_FILE, REQUEST_FILE, Studio
from tests.conftest import FakeHermes

SESSION = "20261201_090000_auto0001"
ANSWER = "Recorded the Atlas decision; the team will build on it from now on, as agreed."
ITEM = {
    "type": "concept",
    "name": "Atlas record store",
    "content": "Atlas stores its records in SQLite with write-ahead logging.",
}


def turn(n: int, **extra: Any) -> CaptureInput:
    return CaptureInput.model_validate(
        {
            "session_id": SESSION,
            "turn_id": f"t{n}",
            "user": f"Decision for Atlas, part {n}: the record store is SQLite with WAL enabled.",
            "assistant": ANSWER,
            **extra,
        }
    )


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[subprocess.Popen[Any]]]:
    """Every curation process Studio starts; waited for after the test."""
    handles: list[subprocess.Popen[Any]] = []
    real = subprocess.Popen

    def spy(args: Any, **kwargs: Any) -> subprocess.Popen[Any]:
        proc = real(args, **kwargs)
        if "--auto" in args:
            handles.append(proc)
        return proc

    monkeypatch.setattr(subprocess, "Popen", spy)
    yield handles
    settle(handles)


def settle(handles: list[subprocess.Popen[Any]]) -> None:
    for proc in handles:
        assert proc.wait(timeout=60) == 0


@pytest.fixture
def curator(fake_hermes: FakeHermes) -> FakeHermes:
    fake_hermes.write([], curation_reply=json.dumps([ITEM]))
    return fake_hermes


def chats(fake: FakeHermes) -> int:
    return sum(1 for argv in fake.calls() if argv[:1] == ["chat"])


def memory(settings: Settings, auto: int = 2) -> MemoryService:
    return MemoryService(Studio(replace(settings, auto_curate=auto)))


# -- capture drives curation ----------------------------------------------------------


def test_meaningful_captures_curate_themselves_without_memory_curate(
    settings: Settings, curator: FakeHermes, spawned: list[subprocess.Popen[Any]]
) -> None:
    service = memory(settings)
    results = []
    for n in range(3):  # turns at a conversation's pace: each run ends before the next turn
        results.append(service.capture(turn(n)))
        settle(spawned)
    assert [r.status for r in results] == ["captured"] * 3
    assert all(r.curation_requested for r in results)
    assert len(spawned) == 3  # one bounded run per captured turn
    stats = service.stats().captures
    assert (stats.total, stats.curated, stats.pending, stats.failed) == (3, 3, 0, 0)
    assert chats(curator) == 3  # one prompt per turn; no turn curated twice
    note = service.studio.lifecycle.note("atlas-record-store")
    assert note is not None and len(note.revisions) == 1
    assert sorted(note.current.capture_ids) == sorted(r.id for r in results if r.id)


def test_excluded_and_duplicate_turns_start_no_curation(
    settings: Settings, curator: FakeHermes, spawned: list[subprocess.Popen[Any]]
) -> None:
    service = memory(settings)
    assert service.capture(turn(1)).curation_requested
    for skipped in (
        turn(1),  # duplicate
        turn(2, user="thanks", assistant="You're welcome."),  # trivial
        turn(3, context="delegated"),  # not a direct conversation
        turn(4, source="tool"),  # Studio's own curation sessions
    ):
        result = service.capture(skipped)
        assert result.status in ("duplicate", "excluded")
        assert not result.curation_requested
    settle(spawned)
    assert len(spawned) == 1


def test_each_capture_curates_a_bounded_batch_of_the_backlog(
    settings: Settings, curator: FakeHermes, spawned: list[subprocess.Popen[Any]]
) -> None:
    backlog = memory(settings, auto=0)  # curation off: the stalled runtime
    for n in range(5):
        assert not backlog.capture(turn(n)).curation_requested
    stalled = backlog.stats().captures
    assert (stalled.pending, stalled.never_attempted, stalled.curated) == (5, 5, 0)
    assert stalled.last_captured_at is not None and stalled.last_attempted_at is None
    service = memory(settings, auto=2)
    service.capture(turn(5))
    settle(spawned)
    stats = service.stats().captures
    assert (stats.total, stats.curated, stats.pending) == (6, 2, 4)  # bounded, yet shrinking
    assert chats(curator) == 2
    assert stats.last_attempted_at and stats.last_curated_at
    assert stats.last_attempted_at >= stats.last_curated_at


# -- durability, retries and holds ----------------------------------------------------


def test_a_failed_curation_never_loses_the_captured_turn(
    settings: Settings,
    curator: FakeHermes,
    spawned: list[subprocess.Popen[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_HERMES_MODE", "curation-error")
    service = memory(settings)
    captured = service.capture(turn(1))
    assert captured.status == "captured" and captured.id
    settle(spawned)
    stats = service.stats().captures
    assert (stats.total, stats.curated, stats.failed, stats.pending) == (1, 0, 1, 1)
    record = service.studio.lifecycle.capture_record(captured.id)
    assert record is not None and record.curation_error and record.curated_at is None
    monkeypatch.setenv("FAKE_HERMES_MODE", "ok")
    service.capture(turn(2))  # the next ordinary turn retries the failed one too
    settle(spawned)
    after = service.stats().captures
    assert (after.total, after.curated, after.failed, after.pending) == (2, 2, 0, 0)


def test_capture_stands_when_curation_cannot_start(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise OSError("synthetic: cannot start a process")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    service = memory(settings)
    result = service.capture(turn(1))
    assert result.status == "captured" and not result.curation_requested
    stats = service.stats().captures
    assert (stats.total, stats.pending, stats.never_attempted) == (1, 1, 1)


def test_a_contradicting_turn_stays_held_from_automatic_curation(
    settings: Settings, curator: FakeHermes, spawned: list[subprocess.Popen[Any]]
) -> None:
    service = memory(settings)
    service.capture(turn(1))
    settle(spawned)
    note = service.studio.lifecycle.note("atlas-record-store")
    assert note is not None
    revision = note.current.id
    claim = {"note": note.id, "revision": revision, "statement": "Atlas uses DuckDB files."}
    flagged = service.capture(turn(2, contradicts=[claim]))
    assert flagged.conflicts and flagged.curation_requested
    settle(spawned)
    stats = service.stats().captures
    assert (stats.curated, stats.held, stats.pending) == (1, 1, 0)
    after = service.studio.lifecycle.note(note.id)
    assert after is not None and after.current.id == revision and len(after.revisions) == 1


# -- concurrency ----------------------------------------------------------------------


HOLD = "import fcntl, sys, time; f = open(sys.argv[1], 'a'); fcntl.flock(f, fcntl.LOCK_EX); "
HOLD += "print('held', flush=True); time.sleep(60)"


def wait_for_chat(fake: FakeHermes) -> None:
    deadline = time.monotonic() + 30
    while not chats(fake) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert chats(fake), "the curation run never reached the curator"


def test_a_burst_of_captures_coalesces_into_one_bounded_curation_process(
    settings: Settings,
    curator: FakeHermes,
    spawned: list[subprocess.Popen[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_HERMES_CHAT_SECONDS", "0.5")  # a slow model call
    service = memory(settings)
    # Two turns before the owner has even started: it took the lock from the first.
    assert service.capture(turn(0)).curation_requested
    assert service.capture(turn(1)).curation_requested
    wait_for_chat(curator)  # its run is under way
    burst = [service.capture(turn(n)) for n in range(2, 10)]
    assert all(r.status == "captured" and r.curation_requested for r in burst)
    assert len(spawned) == 1  # every request coalesced: no second process, no waiters
    assert service.curate(CurateInput()).busy  # manual curation never queues behind it
    settle(spawned)
    stats = service.stats().captures
    # The run and one continuation for the burst, 2 turns each; the rest waits.
    assert (stats.total, stats.curated, stats.pending, stats.failed) == (10, 4, 6, 0)
    assert chats(curator) == 4
    service.capture(turn(10))  # the next ordinary turn keeps the backlog moving
    settle(spawned)
    assert len(spawned) == 2
    after = service.stats().captures
    assert (after.total, after.curated, after.pending) == (11, 6, 5)


def test_an_owner_serves_requests_made_during_its_runs_only_a_bounded_number_of_times(
    settings: Settings,
) -> None:
    backlog = memory(settings, auto=0)
    for n in range(10):  # turns already pending; no owner was started for them
        backlog.capture(turn(n))
    studio = memory(settings, auto=1).studio
    request = settings.data_dir / REQUEST_FILE

    def curator_while_turns_keep_coming(prompt: str) -> str:
        request.touch()  # another turn asked for curation during this run
        return json.dumps([ITEM])

    studio._hermes_generate = curator_while_turns_keep_coming  # type: ignore[method-assign]
    lock = studio._lock(wait=False)
    assert lock is not None
    runs = studio.serve_requests(lock)
    assert [r.curated for r in runs] == [1] * AUTO_RUNS  # then it makes way
    assert studio.curate(1).curated == 1  # the lock was let go
    assert request.exists()  # the last request stays for the next owner


def test_a_crashed_curation_process_never_blocks_later_curation(
    settings: Settings, curator: FakeHermes, spawned: list[subprocess.Popen[Any]]
) -> None:
    service = memory(settings)
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD, str(settings.data_dir / LOCK_FILE)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
    assert service.capture(turn(1)).curation_requested  # left to the (doomed) owner
    assert spawned == []
    holder.kill()
    holder.wait()
    service.capture(turn(2))
    assert len(spawned) == 1
    settle(spawned)
    stats = service.stats().captures
    assert (stats.total, stats.curated, stats.pending) == (2, 2, 0)


def test_concurrent_curation_runs_never_curate_a_turn_twice(
    settings: Settings, curator: FakeHermes
) -> None:
    backlog = memory(settings, auto=0)
    for n in range(4):
        backlog.capture(turn(n))
    runs: list[Any] = []
    studios = [Studio(settings) for _ in range(3)]  # each its own store connection
    start = threading.Barrier(len(studios))

    def run(studio: Studio) -> None:
        start.wait()
        runs.append(studio.curate(MAX_BATCH, wait=True))

    workers = [threading.Thread(target=run, args=(s,)) for s in studios]
    for w in workers:
        w.start()
    for w in workers:
        w.join(timeout=60)
    assert sum(r.curated for r in runs) == 4 and sum(r.failed for r in runs) == 0
    assert chats(curator) == 4
    notes = backlog.studio.stock.store.all(CompiledNote)
    assert len(notes) == 1 and len(notes[0].revisions) == 1
    assert len(notes[0].current.capture_ids) == 4


def test_memory_curate_reports_a_busy_curator_instead_of_waiting(
    settings: Settings, curator: FakeHermes
) -> None:
    service = memory(settings, auto=0)
    service.capture(turn(1))
    with service.studio.curation_lock(wait=True) as held:
        assert held
        busy = service.curate(CurateInput())
    assert busy.busy and (busy.curated, busy.pending) == (0, 1)
    assert chats(curator) == 0
    done = service.curate(CurateInput())
    assert not done.busy and (done.curated, done.pending) == (1, 0)


# -- catch-up of an existing backlog --------------------------------------------------


def catch_up(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any, *args: str
) -> tuple[int, list[dict[str, Any]]]:
    for key, value in settings.curation_env().items():
        monkeypatch.setenv(key, value)
    code = cli.main(["curate", "--catch-up", *args])
    return code, [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_catch_up_drains_a_backlog_in_bounded_one_turn_batches(
    settings: Settings, curator: FakeHermes, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    backlog = memory(settings, auto=0)
    for n in range(7):
        backlog.capture(turn(n))
    code, batches = catch_up(settings, monkeypatch, capsys, "--limit", "3")
    assert code == 0
    assert [b["curated"] for b in batches] == [3, 3, 1]
    assert [b["pending"] for b in batches] == [4, 1, 0]
    assert chats(curator) == 7  # one prompt per turn, never one prompt for the backlog
    assert all(c.curated_at for c in backlog.studio.stock.store.all(Capture))


def test_catch_up_is_bounded_and_stops_without_progress(
    settings: Settings, curator: FakeHermes, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    backlog = memory(settings, auto=0)
    for n in range(7):
        backlog.capture(turn(n))
    _, batches = catch_up(settings, monkeypatch, capsys, "--limit", "2", "--max-batches", "1")
    assert [(b["curated"], b["pending"]) for b in batches] == [(2, 5)]
    monkeypatch.setenv("FAKE_HERMES_MODE", "curation-error")
    code, failing = catch_up(settings, monkeypatch, capsys, "--limit", "2")
    assert code == 1  # a batch that curates nothing stops the catch-up and reports it
    assert [(b["curated"], b["failed"], b["pending"]) for b in failing] == [(0, 2, 5)]
    stats = backlog.stats().captures
    assert (stats.total, stats.curated, stats.failed, stats.pending) == (7, 2, 2, 5)


def test_catch_up_rejects_unbounded_batches(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    code, _ = catch_up(settings, monkeypatch, capsys, "--limit", str(MAX_BATCH + 1))
    assert code == 1


# -- configuration --------------------------------------------------------------------


def test_automatic_curation_is_on_by_default_bounded_and_reversible() -> None:
    assert Settings.from_env({}).auto_curate == 2
    assert Settings.from_env({"LLM_WIKI_STUDIO_AUTO_CURATE": "0"}).auto_curate == 0
    for bad in ("-1", str(MAX_BATCH + 1)):
        with pytest.raises(ValueError):
            Settings.from_env({"LLM_WIKI_STUDIO_AUTO_CURATE": bad})
