"""Deleting every derived file and recovering it from the authority."""

import json
import shutil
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
