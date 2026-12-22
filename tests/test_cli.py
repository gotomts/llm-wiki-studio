import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from llm_wiki_studio import cli
from llm_wiki_studio.config import Settings
from llm_wiki_studio.models import StudioSession, SyncRun
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.web import create_app
from tests.conftest import FakeHermes
from tests.synthetic import ATLAS_THREAD

TOPIC = f"discord-{ATLAS_THREAD}"


@pytest.fixture
def run(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> object:
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, env=None: settings))

    def invoke(*argv: str) -> int:
        return cli.main(list(argv))

    return invoke


def html_file(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(f"<!DOCTYPE html><html><body>{body}</body></html>", encoding="utf-8")
    return path


def test_sync_is_a_one_shot_probe(
    run: object, fake_hermes: FakeHermes, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("sync") == 0  # type: ignore[operator]
    assert "1 matched, 1 changed" in capsys.readouterr().out
    assert run("sync") == 0  # type: ignore[operator]
    assert "1 matched, 0 changed" in capsys.readouterr().out


def test_sync_without_a_chat_filter_fails_clearly(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from dataclasses import replace

    unset = replace(settings, sync_chat_ids=())
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, env=None: unset))
    assert cli.main(["sync"]) == 1
    assert "SYNC_CHAT_IDS" in capsys.readouterr().err


def test_artifact_add_versions_and_prints_the_studio_url(
    run: object, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    v1 = html_file(tmp_path, "plan.html", "<svg></svg>")
    args = ["artifact", "add", "--key", "atlas-plan", "--title", "Atlas plan", "--file", str(v1)]
    args += ["--topic", TOPIC, "--session-id", "20260101_090000_abc12345"]
    assert run(*args, "--source-type", "hermes") == 0  # type: ignore[operator]
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "created"
    assert first["url"] == "http://studio.example.ts.net:8765/artifacts/atlas-plan"
    assert run(*args) == 0  # type: ignore[operator]
    assert json.loads(capsys.readouterr().out)["status"] == "unchanged"
    html_file(tmp_path, "plan.html", "<svg><circle/></svg>")
    assert run(*args) == 0  # type: ignore[operator]
    third = json.loads(capsys.readouterr().out)
    assert (third["status"], third["version"]) == ("new-version", 2)
    v1.unlink()  # the stored copy does not depend on the original path
    assert run("artifact", "list") == 0  # type: ignore[operator]
    assert "atlas-plan\t2\tAtlas plan" in capsys.readouterr().out


@pytest.mark.parametrize("target", ["missing.html", "."])
def test_artifact_add_refuses_unreadable_inputs(
    run: object, tmp_path: Path, target: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / target
    code = run("artifact", "add", "--key", "k", "--title", "t", "--file", str(path))  # type: ignore[operator]
    assert code == 1
    assert "error:" in capsys.readouterr().err


def test_artifact_add_refuses_oversized_files_before_reading(
    run: object, settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    big = html_file(tmp_path, "big.html", "x" * (settings.max_artifact_bytes + 1))
    code = run("artifact", "add", "--key", "big", "--title", "t", "--file", str(big))  # type: ignore[operator]
    assert code == 1
    assert "bytes" in capsys.readouterr().err


def test_watch_runs_until_stopped(studio: Studio, fake_hermes: FakeHermes) -> None:
    stop = threading.Event()
    worker = threading.Thread(target=studio.syncer.watch, args=(0.05, stop))
    worker.start()
    deadline = time.monotonic() + 5
    while studio.stock.store.get(SyncRun, "last") is None and time.monotonic() < deadline:
        time.sleep(0.02)
    stop.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert studio.stock.topic(TOPIC) is not None


def test_serve_with_sync_interval_synchronizes_in_the_background(
    studio: Studio, fake_hermes: FakeHermes
) -> None:
    with TestClient(create_app(studio, sync_interval=0.05)) as client:
        deadline = time.monotonic() + 5
        while client.get("/api/status").json() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert client.get(f"/api/topics/{TOPIC}").status_code == 200


# -- compiled wiki lifecycle ---------------------------------------------------

USER = "Which journal mode does the Studio store use, and why does it matter for sync?"
ASSISTANT = "WAL: the web server, its sync thread and the CLI write concurrently without blocking."
ENGINE_REPLY = [
    {"type": "entity", "name": "SQLite", "content": "Studio keeps records in SQLite, in WAL mode."}
]


def capture_args(turn_id: str, user: str = USER, assistant: str = ASSISTANT) -> list[str]:
    return [
        "capture",
        "--session-id",
        "20261201_090000_cli00001",
        "--turn-id",
        turn_id,
        "--at",
        "2026-12-01T09:00:00+00:00",
        "--user",
        user,
        "--assistant",
        assistant,
    ]


def test_capture_then_curate_files_compiled_notes_through_hermes(
    run: object, studio: Studio, fake_hermes: FakeHermes, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_hermes.write([], curation_reply=json.dumps(ENGINE_REPLY))
    assert run(*capture_args("t1")) == 0  # type: ignore[operator]
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "captured"
    assert run(*capture_args("t1")) == 0  # type: ignore[operator]
    assert json.loads(capsys.readouterr().out) == {**first, "status": "duplicate"}
    assert run(*capture_args("t2", user="ok", assistant="Done.")) == 0  # type: ignore[operator]
    assert json.loads(capsys.readouterr().out)["reason"] == "trivial"

    assert run("curate") == 0  # type: ignore[operator]
    assert json.loads(capsys.readouterr().out) == {
        "curated": 1,
        "failed": 0,
        "errors": [],
        "busy": False,
    }
    note = studio.lifecycle.note("sqlite")
    assert note is not None and note.current.capture_ids == [first["id"]]
    chat = [argv for argv in fake_hermes.calls() if argv[:1] == ["chat"]]
    assert len(chat) == 1 and USER in fake_hermes.prompt.read_text()
    assert studio.stock.store.get(StudioSession, "local-curation-1") is not None


def test_a_failed_hermes_curation_is_reported_and_kept_pending(
    run: object,
    studio: Studio,
    fake_hermes: FakeHermes,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(*capture_args("t1"))  # type: ignore[operator]
    capsys.readouterr()
    monkeypatch.setenv("FAKE_HERMES_MODE", "curation-error")
    assert run("curate") == 0  # type: ignore[operator]
    out = json.loads(capsys.readouterr().out)
    assert (out["curated"], out["failed"]) == (0, 1)
    assert "synthetic provider failure" in out["errors"][0]
    assert studio.lifecycle.notes() == []


def test_rebuild_vault_restores_the_projection(
    run: object, studio: Studio, fake_hermes: FakeHermes, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_hermes.write([], curation_reply=json.dumps(ENGINE_REPLY))
    run(*capture_args("t1"))  # type: ignore[operator]
    run("curate")  # type: ignore[operator]
    note = studio.stock.wiki.vault_path / "entities" / "sqlite.md"
    text = note.read_text(encoding="utf-8")
    note.unlink()
    assert run("rebuild-vault") == 0  # type: ignore[operator]
    assert note.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("limit", ["0", "-1", "21"])
def test_curate_refuses_limits_outside_one_to_the_batch_size(
    run: object, limit: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("curate", "--limit", limit) == 1  # type: ignore[operator]
    assert "limit must be between 1 and 20" in capsys.readouterr().err


def test_graph_update_rebuild_and_health_are_cli_operations(
    run: object, studio: Studio, capsys: pytest.CaptureFixture[str]
) -> None:
    from llm_wiki_studio.lifecycle import TurnInput

    studio.lifecycle.capture(
        TurnInput(source="hermes", session_id="s1", user=USER, assistant="x" * 80)
    )
    linked = "The store; it journals with [[Write-ahead logging]] and [[Missing note]]."
    items = [
        {"type": "entity", "name": "SQLite", "content": linked},
        {
            "type": "concept",
            "name": "Write-ahead logging",
            "content": "Readers continue meanwhile.",
        },
    ]
    studio.lifecycle.curate(lambda prompt: json.dumps(items))
    assert run("graph", "update") == 0  # type: ignore[operator]
    assert json.loads(capsys.readouterr().out)["processed"] >= 1
    assert run("graph", "update") == 0  # type: ignore[operator]
    assert json.loads(capsys.readouterr().out) == {"processed": 0}
    assert run("graph", "rebuild") == 0  # type: ignore[operator]
    assert json.loads(capsys.readouterr().out)["notes"] >= 2
    assert run("graph", "health") == 0  # type: ignore[operator]
    health = json.loads(capsys.readouterr().out)
    assert health["edges"] == [{"source": "sqlite", "target": "write-ahead-logging"}]
    assert health["dead_links"] == [
        {"source": "sqlite", "target": "missing-note", "name": "Missing note"}
    ]
    assert health["orphans"] == ["sqlite"]
