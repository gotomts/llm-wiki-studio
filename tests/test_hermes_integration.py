"""Explicit, reversible enablement of the memory protocol in one supplied Hermes home.

The synthetic `hermes` keeps its configuration in $HERMES_HOME/config.json and answers
`mcp add|remove` and `config get|set|unset` like the real CLI, prompts included. The
real CLI is exercised by the private end-to-end run, never by these tests.
"""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from llm_wiki_studio import cli
from llm_wiki_studio.config import Settings
from llm_wiki_studio.hermes import HermesClient
from llm_wiki_studio.hermes_integration import (
    SKILL_NAME,
    SKILL_SOURCE,
    HermesIntegration,
    IntegrationError,
)
from llm_wiki_studio.mcp_server import SERVER_NAME
from tests.conftest import FAKE, FakeHermes

UNRELATED: dict[str, Any] = {
    "model": {"default": "synthetic/model"},
    "mcp_servers": {"other": {"command": "other-server", "args": [], "enabled": True}},
    "skills": {"auto_load": ["existing-skill"]},
}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "hermes-profile"
    (home / "skills" / "productivity" / "existing-skill").mkdir(parents=True)
    (home / "skills" / "productivity" / "existing-skill" / "SKILL.md").write_text("unrelated")
    return home


def config(home: Path) -> dict[str, Any]:
    path = home / "config.json"
    return json.loads(path.read_text()) if path.exists() else {}


def seed(home: Path, value: dict[str, Any]) -> None:
    (home / "config.json").write_text(json.dumps(value))


def integration(settings: Settings, home: Path) -> HermesIntegration:
    hermes = HermesClient(settings.hermes_command, home=home, timeout=10)
    return HermesIntegration(hermes, data_dir=settings.data_dir, curator="deterministic")


def writes(fake: FakeHermes) -> list[list[str]]:
    mutating = (["mcp", "add"], ["mcp", "remove"], ["config", "set"], ["config", "unset"])
    return [argv for argv in fake.calls() if argv[:2] in mutating]


def skill_path(home: Path) -> Path:
    return home / "skills" / "llm-wiki-studio" / SKILL_NAME / "SKILL.md"


def test_enable_installs_only_the_server_skill_and_auto_load(
    settings: Settings, home: Path, fake_hermes: FakeHermes
) -> None:
    seed(home, UNRELATED)
    status = integration(settings, home).enable()
    assert status.enabled and (status.mcp, status.skill, status.auto_load) == (
        "installed",
        "installed",
        True,
    )
    after = config(home)
    assert after["mcp_servers"][SERVER_NAME] == {
        "command": sys.executable,
        "args": ["-m", "llm_wiki_studio.cli", "mcp"],
        "env": {
            "LLM_WIKI_STUDIO_DATA_DIR": str(settings.data_dir),
            "LLM_WIKI_STUDIO_CURATOR": "deterministic",
        },
        "enabled": True,
    }
    assert after["mcp_servers"]["other"] == UNRELATED["mcp_servers"]["other"]
    assert after["model"] == UNRELATED["model"]
    assert after["skills"]["auto_load"] == ["existing-skill", SKILL_NAME]
    assert skill_path(home).read_bytes() == SKILL_SOURCE.read_bytes()
    assert all(
        call["hermes_home"] == str(home)
        for call in map(json.loads, fake_hermes.log.read_text().splitlines())
    )


def test_enable_and_disable_are_idempotent_and_read_back_status(
    settings: Settings, home: Path, fake_hermes: FakeHermes
) -> None:
    seed(home, UNRELATED)
    first = integration(settings, home).enable()
    count = len(writes(fake_hermes))
    assert integration(settings, home).enable() == first
    assert len(writes(fake_hermes)) == count  # nothing left to change
    off = integration(settings, home).disable()
    assert not off.enabled and (off.mcp, off.skill, off.auto_load) == ("absent", "absent", False)
    count = len(writes(fake_hermes))
    assert integration(settings, home).disable() == off
    assert len(writes(fake_hermes)) == count
    assert integration(settings, home).status() == off


def test_disable_restores_the_profile_and_leaves_unrelated_state(
    settings: Settings, home: Path, fake_hermes: FakeHermes
) -> None:
    for original in (UNRELATED, {"model": {"default": "synthetic/model"}}):
        seed(home, original)
        integration(settings, home).enable()
        integration(settings, home).disable()
        assert config(home) == original
        assert not skill_path(home).parent.parent.exists()
        assert (home / "skills" / "productivity" / "existing-skill" / "SKILL.md").exists()


def test_an_outdated_studio_entry_is_replaced(
    settings: Settings, home: Path, fake_hermes: FakeHermes
) -> None:
    integration(settings, home).enable()
    moved = HermesIntegration(
        HermesClient(settings.hermes_command, home=home, timeout=10),
        data_dir=settings.data_dir / "moved",
        curator="deterministic",
    )
    assert moved.status().mcp == "outdated"
    assert moved.enable().mcp == "installed"
    env = config(home)["mcp_servers"][SERVER_NAME]["env"]
    assert env["LLM_WIKI_STUDIO_DATA_DIR"] == str(settings.data_dir / "moved")


def test_foreign_entries_with_studio_names_are_never_touched(
    settings: Settings, home: Path, fake_hermes: FakeHermes
) -> None:
    foreign = {
        "mcp_servers": {SERVER_NAME: {"command": "someone-else", "args": [], "enabled": True}}
    }
    seed(home, foreign)
    with pytest.raises(IntegrationError, match="not managed by LLM Wiki Studio"):
        integration(settings, home).enable()
    assert integration(settings, home).disable().mcp == "foreign"
    assert config(home) == foreign and writes(fake_hermes) == []
    seed(home, {})
    skill_path(home).parent.mkdir(parents=True)
    skill_path(home).write_text("---\nname: llm-wiki-memory\n---\nsomeone else's skill\n")
    with pytest.raises(IntegrationError, match="not managed by LLM Wiki Studio"):
        integration(settings, home).enable()
    assert integration(settings, home).disable().skill == "foreign"
    assert skill_path(home).read_text().endswith("someone else's skill\n")
    assert config(home) == {}


def test_a_server_that_fails_its_probe_is_not_left_configured(
    settings: Settings, home: Path, fake_hermes: FakeHermes, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(home, UNRELATED)
    monkeypatch.setenv("FAKE_HERMES_MODE", "probe-fail")
    with pytest.raises(IntegrationError, match="did not start"):
        integration(settings, home).enable()
    assert config(home) == UNRELATED
    assert not skill_path(home).exists()


def test_cli_requires_an_explicit_hermes_home_and_prints_status(
    settings: Settings,
    home: Path,
    fake_hermes: FakeHermes,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, env=None: settings))
    with pytest.raises(SystemExit):
        cli.main(["hermes", "status"])
    capsys.readouterr()
    assert cli.main(["hermes", "enable", "--hermes-home", str(home)]) == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is True
    assert cli.main(["hermes", "status", "--hermes-home", str(home)]) == 0
    assert json.loads(capsys.readouterr().out)["mcp"] == "installed"
    assert cli.main(["hermes", "disable", "--hermes-home", str(home)]) == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is False
    assert FAKE.exists()


def test_cli_hermes_commands_never_create_studio_data(
    settings: Settings, home: Path, fake_hermes: FakeHermes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, env=None: settings))
    assert cli.main(["hermes", "status", "--hermes-home", str(home)]) == 0
    assert not settings.data_dir.exists()
