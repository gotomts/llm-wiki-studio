import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from llm_wiki_studio import cli
from llm_wiki_studio.config import Settings
from llm_wiki_studio.models import SyncRun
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
