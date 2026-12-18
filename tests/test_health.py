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
    return studio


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
    assert report.derived.graph.status == "drift"  # the edges follow the vault, not the records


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
    for locale, phrase in (("ja", "健全性"), ("en", "Health")):
        client.cookies.set(LOCALE_COOKIE, locale)
        page = client.get("/health").text
        assert phrase in page and 'href="/benchmark"' in page
        assert 'href="/health" aria-current="page">Health</a>' in page

    shutil.rmtree(vault(populated))
    assert cli.main(["health"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "drift"
    client.cookies.set(LOCALE_COOKIE, "en")
    assert "llm-wiki-studio recover" in client.get("/health").text
