"""The shipped Hermes skill must describe the one canonical, working storage path."""

import json
import re
import shlex
from pathlib import Path

import pytest

from llm_wiki_studio import cli
from llm_wiki_studio.config import Settings

SKILL = (
    Path(__file__).parents[1]
    / "integrations"
    / "hermes"
    / "skills"
    / "llm-wiki-studio-artifacts"
    / "SKILL.md"
)


def frontmatter(text: str) -> dict[str, str]:
    block = text.split("---\n")[1]
    return dict(
        (k.strip(), v.strip())
        for k, v in (line.split(":", 1) for line in block.splitlines() if ":" in line)
    )


def canonical_command(text: str) -> str:
    blocks = re.findall(r"```sh\n(.*?)```", text, re.S)
    commands = [str(b) for b in blocks if "artifact add" in b]
    assert len(commands) == 1, "the skill must show exactly one registration command"
    return commands[0].replace("\\\n", " ")


def test_skill_metadata_names_the_studio_command() -> None:
    meta = frontmatter(SKILL.read_text())
    assert meta["name"] == "llm-wiki-studio-artifacts"
    assert "HTML" in meta["description"] and "Studio" in meta["description"]


def test_skill_command_runs_against_the_cli_and_returns_the_studio_url(
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, env=None: settings))
    html = tmp_path / "explainer.html"
    html.write_text("<!DOCTYPE html><html><body><svg></svg></body></html>", encoding="utf-8")
    values = {
        "<key>": "atlas-explainer",
        "<file>": str(html),
        "<title>": "Atlas explainer",
        "<description>": "How Atlas stores knowledge",
        "<session-id>": "20260101_090000_abc12345",
        "<thread-id>": "800000000000000001",
        "<message-id>": "900000000000000001",
    }
    command = canonical_command(SKILL.read_text())
    for placeholder, value in values.items():
        assert placeholder in command
        command = command.replace(placeholder, value)
    argv = shlex.split(command)
    assert argv[:3] == ["llm-wiki-studio", "artifact", "add"]
    assert "--source-type" in argv and argv[argv.index("--source-type") + 1] == "hermes"
    assert cli.main(argv[1:]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["url"] == "http://studio.example.ts.net:8765/artifacts/atlas-explainer"


def test_skill_keeps_other_destinations_opt_in() -> None:
    text = SKILL.read_text()
    assert "Claude.ai" in text and "attach" in text
    assert "only when the owner explicitly asks" in text
