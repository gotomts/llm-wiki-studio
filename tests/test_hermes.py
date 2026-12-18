import json
import sys
import time
from pathlib import Path

import pytest

from llm_wiki_studio.hermes import (
    HermesClient,
    HermesError,
    parse_sessions_table,
    resolve_hermes_home,
)
from tests.conftest import FAKE, FakeHermes
from tests.synthetic import session

FIXTURES = Path(__file__).parent / "fixtures"


def client(tmp_path: Path, timeout: float = 10) -> HermesClient:
    return HermesClient((sys.executable, str(FAKE)), home=tmp_path / "home", timeout=timeout)


def test_hermes_home_comes_from_environment(tmp_path: Path) -> None:
    assert resolve_hermes_home({"HERMES_HOME": str(tmp_path)}) == tmp_path
    assert resolve_hermes_home({}) == Path.home() / ".hermes"


def test_export_is_redacted_and_names_one_session(tmp_path: Path, fake_hermes: FakeHermes) -> None:
    out = client(tmp_path).export_session("20260101_090000_abc12345", tmp_path / "exports")
    assert json.loads(out.read_text())["id"] == "20260101_090000_abc12345"
    argv = fake_hermes.calls()[-1]
    assert argv[:2] == ["sessions", "export"]
    assert "--redact" in argv
    assert argv[argv.index("--session-id") + 1] == "20260101_090000_abc12345"


@pytest.mark.parametrize("bad", ["--all", "../x", "", "a b"])
def test_export_rejects_unsafe_session_ids(
    tmp_path: Path, fake_hermes: FakeHermes, bad: str
) -> None:
    with pytest.raises(HermesError):
        client(tmp_path).export_session(bad, tmp_path)
    assert fake_hermes.calls() == []


def test_list_sessions_filters_by_source(tmp_path: Path, fake_hermes: FakeHermes) -> None:
    fake_hermes.write(
        [
            session("20260101_090000_abc12345", title="Atlas"),
            session("local-tool-1", title="Studio curation", source="tool"),
        ]
    )
    rows = client(tmp_path).list_sessions(source="discord", limit=7)
    assert [r.session_id for r in rows] == ["20260101_090000_abc12345"]
    assert fake_hermes.calls()[-1] == ["sessions", "list", "--source", "discord", "--limit", "7"]


def test_sessions_table_parses_wide_characters() -> None:
    rows = parse_sessions_table((FIXTURES / "sessions_list.txt").read_text())
    assert [r.session_id for r in rows] == [
        "20260101_090000_abc12345",
        "20260102_101500_def67890",
        "local-0123456789abcdef",
    ]
    assert rows[1].title == "アトラス設計レビュー"
    assert rows[2].title is None


def test_curate_sends_the_prompt_on_stdin_as_a_tool_session(
    tmp_path: Path, fake_hermes: FakeHermes
) -> None:
    prompt = '--yolo $(rm -rf /) `x` "quoted"\nsecond line'
    answer = client(tmp_path).curate(prompt)
    assert answer.session_id == "local-curation-1"
    assert json.loads(answer.text)["title"] == "Atlas Studio knowledge stock"
    assert fake_hermes.prompt.read_text() == prompt
    argv = fake_hermes.calls()[-1]
    assert prompt not in argv and "--yolo" not in argv
    assert argv[argv.index("--source") + 1] == "tool"
    assert "--ignore-rules" in argv and "--query-file" in argv


def test_curate_surfaces_hermes_reported_errors(
    tmp_path: Path, fake_hermes: FakeHermes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_HERMES_MODE", "curation-error")
    with pytest.raises(HermesError, match="synthetic provider failure"):
        client(tmp_path).curate("summarize")


def test_timeout_kills_the_process(
    tmp_path: Path, fake_hermes: FakeHermes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_HERMES_MODE", "slow")
    started = time.monotonic()
    with pytest.raises(HermesError, match="timed out"):
        client(tmp_path, timeout=0.5).list_sessions(source="discord", limit=1)
    assert time.monotonic() - started < 10


def test_nonzero_exit_and_missing_binary_are_errors(
    tmp_path: Path, fake_hermes: FakeHermes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_HERMES_MODE", "crash")
    with pytest.raises(HermesError, match="synthetic failure"):
        client(tmp_path).list_sessions(source="discord", limit=1)
    missing = HermesClient((str(tmp_path / "no-such-hermes"),), home=tmp_path)
    with pytest.raises(HermesError, match="not found"):
        missing.list_sessions(source="discord", limit=1)
