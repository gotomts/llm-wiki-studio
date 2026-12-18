"""Deleting every derived file and recovering it from the authority."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from llm_wiki_studio import cli
from llm_wiki_studio.backup import snapshot
from llm_wiki_studio.benchmark import load_corpus
from llm_wiki_studio.config import Settings
from llm_wiki_studio.health import check
from llm_wiki_studio.memory import MemoryService, RecallInput
from llm_wiki_studio.studio import Studio
from tests.test_backup import HTML, populate


@pytest.fixture
def populated(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> Studio:
    populate(studio)
    settings = studio.settings
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, env=None: settings))
    return studio


def observe(studio: Studio) -> dict[str, Any]:
    """What production search, recall and graph return for the corpus questions."""
    memory = MemoryService(studio)
    questions = load_corpus()[0].questions
    return {
        "search": [studio.stock.search(q.query) for q in questions],
        "recall": [
            memory.recall(RecallInput(query=q.query, token_budget=q.budget), record=False)
            for q in questions
        ],
        "graph": studio.graph.wiki(),
        "neighborhoods": [studio.graph.note(n.id) for n in studio.lifecycle.notes()],
    }


def artifact_bytes(studio: Studio) -> list[bytes | None]:
    repo = studio.stock.artifacts
    return [repo.content(v.artifact_id, v.version) for v in repo.versions("harbor-ledger-map")]


def test_deleted_derived_state_is_recovered_with_equivalent_results(
    populated: Studio, capsys: pytest.CaptureFixture[str]
) -> None:
    expected, authority, html = (
        observe(populated),
        snapshot(populated.stock),
        artifact_bytes(populated),
    )
    shutil.rmtree(populated.stock.wiki.vault_path)  # vault, index state and graph database
    assert check(populated).status == "drift"

    assert cli.main(["recover"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["before"] == "drift" and report["after"]["status"] == "ok"
    assert report["after"]["derived"]["index"]["status"] == "ok"

    assert observe(populated) == expected
    assert snapshot(populated.stock) == authority
    assert artifact_bytes(populated) == html


def test_recovery_refuses_a_defective_authority(
    populated: Studio, capsys: pytest.CaptureFixture[str]
) -> None:
    stored = populated.settings.data_dir / "artifacts" / "harbor-ledger-map" / "v1.html"
    stored.write_bytes(HTML.format("edited on disk").encode())
    marker = populated.stock.wiki.vault_path / "projects" / "harbor-ledger.md"
    before = marker.read_bytes()
    assert cli.main(["recover"]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "defect"
    assert "restore" in captured.err
    assert marker.read_bytes() == before  # nothing derived was deleted


def test_recover_repairs_a_corrupt_graph_database(
    populated: Studio, capsys: pytest.CaptureFixture[str]
) -> None:
    populated.recover()
    expected = observe(populated)
    graph_db = populated.stock.wiki.vault_path / ".llmwiki" / "graph.db"
    graph_db.write_bytes(b"not a database" * 64)
    assert cli.main(["health"]) == 1
    assert json.loads(capsys.readouterr().out)["derived"]["graph"]["status"] == "unknown"
    assert cli.main(["recover"]) == 0
    assert json.loads(capsys.readouterr().out)["after"]["status"] == "ok"
    assert cli.main(["health"]) == 0
    capsys.readouterr()
    assert observe(populated) == expected


def test_recover_resets_memory_strength_and_rebuilds_strength_free_results(
    populated: Studio, capsys: pytest.CaptureFixture[str]
) -> None:
    populated.recover()
    strength_free = observe(populated)  # nothing recalled yet
    memory = MemoryService(populated)
    for _ in range(3):
        memory.recall(RecallInput(query="Harbor Ledger"))  # records memory strength
    assert check(populated).derived.recall.total_recalls > 0  # type: ignore[union-attr]

    assert cli.main(["recover"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["after"]["derived"]["recall"]["total_recalls"] == 0
    assert "memory strength" in report["reset"]
    assert observe(populated) == strength_free


def test_backup_and_recover_refuse_dangling_references(
    populated: Studio, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capture = populated.lifecycle.captures()[0]
    populated.stock.store.put(capture.model_copy(update={"topic_id": "discord-404"}))
    assert cli.main(["backup", str(tmp_path / "b.tar")]) == 1
    assert "capture-topic-missing" in capsys.readouterr().err
    assert not (tmp_path / "b.tar").exists()
    assert cli.main(["recover"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "defect"
