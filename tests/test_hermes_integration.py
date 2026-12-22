"""Explicit, reversible enablement of the memory protocol in one supplied Hermes home.

The synthetic `hermes` keeps its configuration in $HERMES_HOME/config.json and answers
`mcp add|remove` and `config get|set|unset` like the real CLI, prompts included. The
real CLI is exercised by the private end-to-end run, never by these tests.
"""

import json
import os
import shlex
import sys
import time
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
from tests.test_mcp_server import capture_args, session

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


def integration(
    settings: Settings, home: Path, data_dir: Path | None = None, curator: str = "deterministic"
) -> HermesIntegration:
    hermes = HermesClient(settings.hermes_command, home=home, timeout=10)
    return HermesIntegration(hermes, data_dir=data_dir or settings.data_dir, curator=curator)


def tree(home: Path) -> dict[str, bytes]:
    """Every file under the home's skills folder, for exact before/after comparison."""
    root = home / "skills"
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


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
            "LLM_WIKI_STUDIO_HERMES_BIN": shlex.join(settings.hermes_command),
            "LLM_WIKI_STUDIO_MANAGED_BY": "llm-wiki-studio",
            "HERMES_HOME": str(home),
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


def test_enable_replaces_an_outdated_studio_skill_with_the_current_source(
    settings: Settings, home: Path, fake_hermes: FakeHermes
) -> None:
    integration(settings, home).enable()
    older = SKILL_SOURCE.read_text(encoding="utf-8").replace("only for compact facts", "freely")
    skill_path(home).write_text(older, encoding="utf-8")
    assert integration(settings, home).status().skill == "outdated"
    status = integration(settings, home).enable()
    assert status.enabled and status.skill == "installed"
    assert skill_path(home).read_bytes() == SKILL_SOURCE.read_bytes()
    assert integration(settings, home).status() == status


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
    monkeypatch.setenv("LLM_WIKI_STUDIO_DATA_DIR", str(settings.data_dir))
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


def test_cli_enable_requires_an_explicit_data_directory(
    settings: Settings,
    home: Path,
    fake_hermes: FakeHermes,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, env=None: settings))
    monkeypatch.delenv("LLM_WIKI_STUDIO_DATA_DIR", raising=False)
    seed(home, UNRELATED)
    assert cli.main(["hermes", "enable", "--hermes-home", str(home)]) == 2
    assert "LLM_WIKI_STUDIO_DATA_DIR" in capsys.readouterr().err
    assert config(home) == UNRELATED and writes(fake_hermes) == []


def hermes_homes(fake: FakeHermes, command: str) -> list[str]:
    calls = [json.loads(line) for line in fake.log.read_text().splitlines()]
    return [c["hermes_home"] for c in calls if c["argv"][:1] == [command]]


def test_the_mcp_launched_curator_uses_the_enabled_profile(
    settings: Settings, home: Path, fake_hermes: FakeHermes, tmp_path: Path
) -> None:
    integration(settings, home, curator="hermes").enable()
    entry = config(home)["mcp_servers"][SERVER_NAME]
    user_home = tmp_path / "user"  # whose default profile, ~/.hermes, must never be used
    fakes = {k: v for k, v in os.environ.items() if k.startswith("FAKE_HERMES_")}
    # Hermes filters the stdio environment: PATH, HOME and the like, plus the entry's env.
    launched = {"PATH": str(tmp_path / "no-bin"), "HOME": str(user_home), **fakes, **entry["env"]}
    session(  # the captured turn starts the curator on its own
        settings.data_dir,
        ("memory_capture", capture_args()),
        command=[entry["command"], *entry["args"]],
        env=launched,
    )
    deadline = time.monotonic() + 30
    while not (chats := hermes_homes(fake_hermes, "chat")) and time.monotonic() < deadline:
        time.sleep(0.1)
    calls = [json.loads(line) for line in fake_hermes.log.read_text().splitlines()]
    assert chats and set(chats) == {str(home)}  # the curator ran in the enabled profile
    assert str(user_home / ".hermes") not in {c["hermes_home"] for c in calls}


def test_a_same_name_same_args_entry_without_the_studio_marker_is_foreign(
    settings: Settings, home: Path, fake_hermes: FakeHermes
) -> None:
    lookalike = {
        "mcp_servers": {
            SERVER_NAME: {
                "command": sys.executable,
                "args": ["-m", "llm_wiki_studio.cli", "mcp"],
                "env": {"LLM_WIKI_STUDIO_DATA_DIR": "/elsewhere"},
                "enabled": True,
            }
        }
    }
    seed(home, lookalike)
    assert integration(settings, home).status().mcp == "foreign"
    with pytest.raises(IntegrationError, match="not managed by LLM Wiki Studio"):
        integration(settings, home).enable()
    integration(settings, home).disable()
    assert config(home) == lookalike and writes(fake_hermes) == []


def test_disable_keeps_auto_load_when_the_skill_is_not_studios(
    settings: Settings, home: Path, fake_hermes: FakeHermes
) -> None:
    named = {"skills": {"auto_load": ["existing-skill", SKILL_NAME]}}
    seed(home, named)  # a skill of the same name the owner installed elsewhere
    with pytest.raises(IntegrationError, match="not managed by LLM Wiki Studio"):
        integration(settings, home).enable()
    integration(settings, home).disable()
    assert config(home) == named and writes(fake_hermes) == []
    skill_path(home).parent.mkdir(parents=True)
    skill_path(home).write_text("---\nname: llm-wiki-memory\n---\nsomeone else's skill\n")
    integration(settings, home).disable()
    assert config(home) == named and skill_path(home).exists()


def test_disable_deletes_only_the_studio_skill_file(
    settings: Settings, home: Path, fake_hermes: FakeHermes
) -> None:
    integration(settings, home).enable()
    notes = skill_path(home).parent / "notes.md"
    notes.write_text("the owner's own notes")
    integration(settings, home).disable()
    assert not skill_path(home).exists()
    assert notes.read_text() == "the owner's own notes"
    assert integration(settings, home).status().skill == "absent"


def _fail_skill_write(src: Any, dst: Any) -> None:
    Path(dst).write_text("partial")
    raise OSError("disk full")


@pytest.mark.parametrize("stage", ["mcp-add", "skill-write", "auto-load", "readback"])
def test_a_failed_enable_restores_every_owned_target_exactly(
    settings: Settings,
    home: Path,
    fake_hermes: FakeHermes,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    seed(home, UNRELATED)
    integration(settings, home).enable()
    old = skill_path(home).read_text().replace("version: 0.1.0", "version: 0.0.9")
    skill_path(home).write_text(old)  # an older Studio skill: outdated, will be replaced
    partial = config(home)
    partial["skills"]["auto_load"] = ["existing-skill"]  # so every stage has work to do
    seed(home, partial)
    before, files = config(home), tree(home)
    if stage == "skill-write":
        monkeypatch.setattr("llm_wiki_studio.hermes_integration.shutil.copyfile", _fail_skill_write)
    else:
        monkeypatch.setenv("FAKE_HERMES_MODE", f"fail-{stage}")
    moved = integration(settings, home, data_dir=settings.data_dir / "moved")
    with pytest.raises(IntegrationError):
        moved.enable()
    assert config(home) == before
    assert tree(home) == files
    assert integration(settings, home).status().mcp == "installed"


def test_a_failed_first_enable_leaves_no_trace(
    settings: Settings, home: Path, fake_hermes: FakeHermes, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(home, UNRELATED)
    files = tree(home)
    monkeypatch.setenv("FAKE_HERMES_MODE", "fail-readback")
    with pytest.raises(IntegrationError):
        integration(settings, home).enable()
    assert config(home) == UNRELATED and tree(home) == files
    assert not (home / "skills" / "llm-wiki-studio").exists()
