import json
import sys
import time
from pathlib import Path

import pytest

from llm_wiki_studio.hermes import HermesClient, HermesError, resolve_hermes_home

FAKE = Path(__file__).parent / "fake_hermes.py"


@pytest.fixture
def argv_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "argv.json"
    monkeypatch.setenv("FAKE_HERMES_ARGV", str(path))
    monkeypatch.setenv("FAKE_HERMES_MODE", "ok")
    return path


def client(tmp_path: Path, timeout: float = 10) -> HermesClient:
    return HermesClient(
        command=(sys.executable, str(FAKE)), home=tmp_path / "hermes-home", timeout=timeout
    )


def recorded(argv_file: Path) -> dict[str, object]:
    data: dict[str, object] = json.loads(argv_file.read_text())
    return data


def test_hermes_home_comes_from_environment(tmp_path: Path) -> None:
    assert resolve_hermes_home({"HERMES_HOME": str(tmp_path)}) == tmp_path
    assert resolve_hermes_home({}) == Path.home() / ".hermes"


def test_export_uses_redaction_and_explicit_session(tmp_path: Path, argv_file: Path) -> None:
    out = client(tmp_path).export_session("20260101_090000_abc12345", tmp_path / "exports")

    assert out.exists() and out.parent == tmp_path / "exports"
    call = recorded(argv_file)
    argv = call["argv"]
    assert isinstance(argv, list)
    assert argv[:2] == ["sessions", "export"]
    assert "--redact" in argv
    assert argv[argv.index("--session-id") + 1] == "20260101_090000_abc12345"
    assert call["hermes_home"] == str(tmp_path / "hermes-home")


@pytest.mark.parametrize("bad", ["", "--all", "a b", "x;rm -rf /", "../etc"])
def test_export_rejects_unsafe_session_ids(tmp_path: Path, argv_file: Path, bad: str) -> None:
    with pytest.raises(HermesError):
        client(tmp_path).export_session(bad, tmp_path)
    assert not argv_file.exists()


def test_ask_passes_text_verbatim_without_a_shell(tmp_path: Path, argv_file: Path) -> None:
    marker = tmp_path / "pwned"
    question = f"-v $(touch {marker}) `id` ; echo 'quoted' \"double\""

    answer = client(tmp_path).ask(question)

    assert answer.text == "Synthetic answer."
    assert answer.session_id == "local-synthetic-1"
    argv = recorded(argv_file)["argv"]
    assert isinstance(argv, list)
    assert argv[0] == "chat"
    assert f"--query={question}" in argv
    assert "--format" in argv and argv[argv.index("--format") + 1] == "stream-json"
    assert not marker.exists()


def test_ask_surfaces_hermes_reported_errors(
    tmp_path: Path, argv_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_HERMES_MODE", "error")

    with pytest.raises(HermesError, match="Unsupported gateway CLI options"):
        client(tmp_path).ask("hello")


def test_timeout_kills_the_process(
    tmp_path: Path, argv_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_HERMES_MODE", "slow")
    started = time.monotonic()

    with pytest.raises(HermesError, match="timed out"):
        client(tmp_path, timeout=1).ask("hello")
    assert time.monotonic() - started < 10


def test_nonzero_exit_and_missing_binary_are_errors(
    tmp_path: Path, argv_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_HERMES_MODE", "crash")
    with pytest.raises(HermesError, match="synthetic failure"):
        client(tmp_path).list_tasks()
    missing = HermesClient(command=(str(tmp_path / "no-such-hermes"),), home=tmp_path)
    with pytest.raises(HermesError, match="not found"):
        missing.list_sessions()


def test_sessions_list_parses_wide_characters(tmp_path: Path, argv_file: Path) -> None:
    rows = client(tmp_path).list_sessions(limit=5)

    assert [r.session_id for r in rows] == [
        "20260101_090000_abc12345",
        "20260102_101500_def67890",
        "local-0123456789abcdef",
    ]
    assert rows[0].title == "Atlas visual wiki"
    assert rows[1].title == "アトラス設計レビュー"
    assert rows[1].preview == "[Robin] 図で見たい"
    assert rows[1].last_active == "3m ago"
    argv = recorded(argv_file)["argv"]
    assert argv == ["sessions", "list", "--limit", "5"]


def test_kanban_list_reads_json_and_accepts_empty(
    tmp_path: Path, argv_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = client(tmp_path).list_tasks()
    assert [t.id for t in tasks] == ["t_synthetic_1", "t_synthetic_2"]
    assert tasks[0].status == "running"
    assert recorded(argv_file)["argv"] == ["kanban", "list", "--json"]

    monkeypatch.setenv("FAKE_HERMES_MODE", "empty")
    assert client(tmp_path).list_tasks() == []
