"""Health: authoritative defects apart from derived drift, without private content."""

import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from llm_wiki_studio import cli
from llm_wiki_studio.config import Settings
from llm_wiki_studio.health import check
from llm_wiki_studio.i18n import LOCALE_COOKIE
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.web import create_app
from tests.test_backup import HTML, populate

PRIVATE = ("Kelp Store", "Harbor Ledger", "north-1", "chat.example", "harbor-ledger")


@pytest.fixture
def populated(studio: Studio) -> Studio:
    populate(studio)
    studio.recover()  # every derived file built: vault, index state and link graph
    return studio


def derived_files(studio: Studio) -> dict[str, tuple[int, bytes]]:
    """Every file under the vault with its modification time and bytes."""
    root = vault(studio)
    return {
        p.relative_to(root).as_posix(): (p.stat().st_mtime_ns, p.read_bytes())
        for p in root.rglob("*")
        if p.is_file()
    }


def vault(studio: Studio) -> Path:
    return studio.stock.wiki.vault_path


def test_a_consistent_stock_is_healthy_and_reports_only_aggregates(populated: Studio) -> None:
    report = check(populated)
    assert report.status == "ok" and report.actions == []
    assert report.authority.status == "ok" and report.authority.defects == {}
    assert report.authority.records["capture"] == 12
    assert report.authority.captures.held == 1 and report.authority.conflicts.open == 1
    assert report.authority.artifacts == {"artifacts": 1, "versions": 2}
    assert len(report.authority.sha256 or "") == 64
    derived = report.derived
    assert derived.status == "ok" and derived.vault.status == "ok"
    assert derived.vault.expected > 0 and derived.vault.missing == derived.vault.changed == 0
    assert derived.graph.status == "ok" and derived.graph.links == derived.graph.expected_links > 0
    assert derived.index.status == "ok"
    assert derived.cache == "disabled"
    text = report.model_dump_json()
    assert not [p for p in PRIVATE if p in text]


def test_a_deleted_vault_is_derived_drift_with_a_recovery_action(populated: Studio) -> None:
    shutil.rmtree(vault(populated))
    report = check(populated)
    assert report.status == "drift" and report.authority.status == "ok"
    assert report.derived.vault.status == "missing" and report.derived.graph.status == "missing"
    assert report.derived.index.status == "missing"
    assert any("llm-wiki-studio recover" in a for a in report.actions)
    assert not vault(populated).exists()  # checking never recreates derived state


def test_edited_removed_and_stray_vault_files_are_counted(populated: Studio) -> None:
    root = vault(populated)
    (root / "projects" / "harbor-ledger.md").write_text("edited by hand", encoding="utf-8")
    (root / "entities" / "kelp-store.md").unlink()
    (root / "concepts" / "stray.md").write_text("# stray", encoding="utf-8")
    report = check(populated)
    vault_health = report.derived.vault
    assert (vault_health.changed, vault_health.missing, vault_health.unexpected) == (1, 1, 1)
    assert vault_health.status == "drift" and report.status == "drift"
    assert report.derived.graph.status == "pending"  # the engine has not read the edits


def test_authority_defects_are_reported_apart_from_drift(populated: Studio) -> None:
    data = populated.settings.data_dir
    (data / "artifacts" / "harbor-ledger-map" / "v2.html").write_bytes(HTML.format("x").encode())
    with sqlite3.connect(data / "studio.db") as db:
        db.execute("DELETE FROM records WHERE kind = 'capture' AND data LIKE '%\"t02\"%'")
        db.execute("INSERT INTO records (kind, id, data) VALUES ('topic', 'bad', '{broken')")
    report = check(populated)
    assert report.status == "defect" and report.authority.status == "defect"
    assert report.authority.defects == {
        "artifact-file-modified": 1,
        "note-capture-missing": 1,
        "record-unreadable": 1,
    }
    assert report.authority.sha256 is None  # no trustworthy snapshot of a defective authority
    assert any("llm-wiki-studio restore" in a for a in report.actions)
    assert not [p for p in PRIVATE if p in report.model_dump_json()]


def test_cli_api_and_browser_show_health(
    populated: Studio, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = populated.settings
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, env=None: settings))
    assert cli.main(["health"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["status"] == "ok"

    client = TestClient(create_app(populated))
    assert client.get("/api/health").json()["authority"]["sha256"] == printed["authority"]["sha256"]
    progress = printed["authority"]["captures"]
    assert {"never_attempted", "last_attempted_at"} <= set(progress)
    for locale, phrase, curation in (
        ("ja", "健全性", "未試行"),
        ("en", "Health", "never attempted"),
    ):
        client.cookies.set(LOCALE_COOKIE, locale)
        page = client.get("/health").text
        assert phrase in page and 'href="/benchmark"' in page
        assert curation in page  # whether curation keeps pace with capture
        assert 'href="/health" aria-current="page">Health</a>' in page

    shutil.rmtree(vault(populated))
    assert cli.main(["health"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "drift"
    client.cookies.set(LOCALE_COOKIE, "en")
    page = client.get("/health").text
    assert "llm-wiki-studio recover" in page and "memory strength is reset" in page


def test_checking_health_never_writes_derived_state(populated: Studio) -> None:
    before = derived_files(populated)
    assert check(populated).status == "ok"
    TestClient(create_app(populated)).get("/api/health")
    assert derived_files(populated) == before  # no file created, changed or touched


@pytest.mark.parametrize(
    ("removed", "part", "status"),
    [
        (".llmwiki/graph.db", "graph", "missing"),
        (".llmwiki/index_state.json", "index", "missing"),
        (".llmwiki", "graph", "missing"),
        ("SCHEMA.md", "vault", "drift"),
    ],
)
def test_removed_engine_state_stays_removed_and_is_drift(
    populated: Studio, removed: str, part: str, status: str
) -> None:
    target = vault(populated) / removed
    shutil.rmtree(target) if target.is_dir() else target.unlink()
    report = check(populated)
    assert getattr(report.derived, part).status == status
    assert report.status == "drift" and any("recover" in a for a in report.actions)
    assert not target.exists()


def test_corrupt_engine_state_is_reported_never_raised(populated: Studio) -> None:
    (vault(populated) / ".llmwiki" / "graph.db").write_bytes(b"not a database" * 64)
    (vault(populated) / ".llmwiki" / "index_state.json").write_text("{broken", encoding="utf-8")
    report = check(populated)
    assert report.derived.graph.status == "unknown" and report.derived.index.status == "unknown"
    assert report.derived.recall is None and report.status == "drift"
    response = TestClient(create_app(populated)).get("/api/health")
    assert response.status_code == 200 and response.json()["status"] == "drift"


def test_dangling_references_between_records_are_defects(populated: Studio) -> None:
    from llm_wiki_studio.models import ArtifactVersion, Evidence, SourceRef, utcnow

    store = populated.stock.store
    version = populated.stock.artifacts.version("harbor-ledger-map", 1)
    assert version is not None
    store.put(version.model_copy(update={"id": "gone@1", "artifact_id": "gone"}))
    store.put(
        Evidence(
            id="ev_orphan",
            topic_id="discord-1",
            role="user",
            speaker=None,
            text="synthetic",
            source=SourceRef(),
            content_hash="0" * 64,
            ingested_at=utcnow(),
        )
    )
    capture = populated.lifecycle.captures()[0]
    store.put(capture.model_copy(update={"topic_id": "discord-2"}))
    report = check(populated)
    assert report.authority.defects == {
        "artifact-file-missing": 1,  # the orphan names a file that was never stored
        "artifact-version-orphan": 1,
        "capture-topic-missing": 1,
        "evidence-topic-missing": 1,
    }
    assert isinstance(store.get(ArtifactVersion, "gone@1"), ArtifactVersion)
    assert not [p for p in PRIVATE if p in report.model_dump_json()]
