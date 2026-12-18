import sys
from pathlib import Path

import pytest

from llm_wiki_studio.cli import main

FIXTURES = Path(__file__).parent / "fixtures"
FAKE = Path(__file__).parent / "fake_hermes.py"


@pytest.fixture(autouse=True)
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    monkeypatch.setenv("LLM_WIKI_STUDIO_DATA_DIR", str(data))
    monkeypatch.setenv("LLM_WIKI_STUDIO_HERMES_BIN", f"{sys.executable} {FAKE}")
    monkeypatch.setenv("FAKE_HERMES_ARGV", str(tmp_path / "argv.json"))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    return data


def test_init_creates_runtime_layout(env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["init"]) == 0

    assert (env / "studio.db").exists()
    assert (env / "vault" / "SCHEMA.md").exists()
    assert str(env) in capsys.readouterr().out


def test_ingest_session_twice_reports_idempotency(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ingest", "--session-id", "20260101_090000_abc12345"]) == 0
    first = capsys.readouterr().out
    assert main(["ingest", "--session-id", "20260101_090000_abc12345"]) == 0
    second = capsys.readouterr().out

    assert "6 evidence (+6 new), 2 facts (+2 new)" in first
    assert "6 evidence (+0 new), 2 facts (+0 new)" in second
    assert (env / "exports" / "20260101_090000_abc12345.jsonl").exists()


def test_ingest_from_export_file(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ingest", "--export-file", str(FIXTURES / "hermes_export.jsonl")]) == 0
    assert "2 facts" in capsys.readouterr().out


def test_ingest_failure_is_reported(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ingest", "--session-id=--bad"]) == 1
    assert "unsafe" in capsys.readouterr().err
