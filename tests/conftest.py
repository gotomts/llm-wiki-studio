import json
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from llm_wiki_studio.config import Settings
from llm_wiki_studio.studio import Studio
from tests.synthetic import ATLAS_THREAD, atlas_messages, session, write_state

FAKE = Path(__file__).parent / "fake_hermes.py"

CURATION: dict[str, Any] = {
    "title": "Atlas Studio knowledge stock",
    "summary": (
        "Atlas Studio keeps durable topics and versioned HTML artifacts for later rediscovery."
    ),
    "knowledge": [
        {
            "kind": "decision",
            "statement": "Artifacts are versioned and never overwritten.",
            "sources": ["m3"],
        },
        {
            "kind": "knowledge",
            "statement": "Studio is where the team rediscovers decisions.",
            "sources": ["m1", "not-a-message"],
        },
    ],
}


@dataclass
class FakeHermes:
    state: Path
    log: Path
    prompt: Path

    def write(self, sessions: list[dict[str, Any]], **extra: Any) -> None:
        extra.setdefault("curation_reply", json.dumps(CURATION))
        write_state(self.state, sessions, **extra)

    def calls(self) -> list[list[str]]:
        from tests.synthetic import read_log

        return read_log(self.log)


@pytest.fixture
def fake_hermes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeHermes:
    fake = FakeHermes(tmp_path / "hermes-state.json", tmp_path / "hermes.log", tmp_path / "p.txt")
    monkeypatch.setenv("FAKE_HERMES_STATE", str(fake.state))
    monkeypatch.setenv("FAKE_HERMES_LOG", str(fake.log))
    monkeypatch.setenv("FAKE_HERMES_PROMPT", str(fake.prompt))
    monkeypatch.setenv("FAKE_HERMES_MODE", "ok")
    fake.write([session("20260101_090000_abc12345", title="Atlas", messages=atlas_messages())])
    return fake


@pytest.fixture
def settings(tmp_path: Path, fake_hermes: FakeHermes) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        hermes_command=(sys.executable, str(FAKE)),
        hermes_home=tmp_path / "hermes-home",
        hermes_timeout=10,
        sync_chat_ids=(ATLAS_THREAD,),
        public_url="http://studio.example.ts.net:8765",
        allowed_hosts=("testserver", "127.0.0.1", "localhost", "*.ts.net"),
        auto_curate=0,  # tests that capture opt in; see test_auto_curation.py
    )


@pytest.fixture
def studio(settings: Settings) -> Studio:
    return Studio(settings)


def with_settings(studio: Studio, **changes: Any) -> Studio:
    return Studio(replace(studio.settings, **changes))
