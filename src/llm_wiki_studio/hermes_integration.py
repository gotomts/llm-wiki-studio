"""Explicit, reversible enablement of the memory protocol in one Hermes home.

`enable` adds exactly three things to the supplied home, through supported paths only:
the `llm_wiki_studio` MCP stdio server (`hermes mcp add`, which also probes that it
starts), the `llm-wiki-memory` protocol skill (a local skill folder under the home's
`skills/`) and that skill's name in `skills.auto_load` (`hermes config set`), so every
new session loads the protocol. `disable` removes exactly those, and only when they
are recognizably Studio's; an entry of the same name that Studio did not write is
reported as "foreign" and never changed. Both are idempotent and read the state back.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from llm_wiki_studio.config import PREFIX
from llm_wiki_studio.hermes import HermesClient
from llm_wiki_studio.mcp_server import SERVER_NAME

SKILL_NAME = "llm-wiki-memory"
SKILL_CATEGORY = "llm-wiki-studio"
SKILL_SOURCE = Path(__file__).parent / "hermes_skills" / SKILL_NAME / "SKILL.md"
MANAGED_MARKER = "managed-by: llm-wiki-studio"
SERVER_ARGS = ["-m", "llm_wiki_studio.cli", "mcp"]
AUTO_LOAD = "skills.auto_load"

Part = Literal["absent", "installed", "outdated", "foreign"]


class IntegrationError(RuntimeError):
    """Enablement refused or failed; the home holds no partial Studio entries."""


class IntegrationStatus(BaseModel):
    enabled: bool
    mcp: Part
    skill: Part
    auto_load: bool


class HermesIntegration:
    def __init__(
        self,
        hermes: HermesClient,
        *,
        data_dir: Path,
        curator: str,
        python: str = sys.executable,
    ) -> None:
        self.hermes = hermes
        self.command = python
        self.env = {f"{PREFIX}DATA_DIR": str(data_dir), f"{PREFIX}CURATOR": curator}
        # The entry exactly as `hermes mcp add` writes it for this command and env.
        self.server = {"command": python, "args": SERVER_ARGS, "env": self.env, "enabled": True}
        self.skill = hermes.home / "skills" / SKILL_CATEGORY / SKILL_NAME / "SKILL.md"

    def _mcp(self) -> Part:
        entry = self.hermes.config_get(f"mcp_servers.{SERVER_NAME}")
        if entry is None:
            return "absent"
        if not isinstance(entry, dict) or entry.get("args") != SERVER_ARGS:
            return "foreign"
        return "installed" if entry == self.server else "outdated"

    def _skill(self) -> Part:
        if not self.skill.parent.exists():
            return "absent"
        text = self.skill.read_bytes() if self.skill.is_file() else b""
        if MANAGED_MARKER.encode() not in text:
            return "foreign"
        return "installed" if text == SKILL_SOURCE.read_bytes() else "outdated"

    def _auto_load(self) -> list[str]:
        value = self.hermes.config_get(AUTO_LOAD)
        return [str(v) for v in value] if isinstance(value, list) else []

    def status(self) -> IntegrationStatus:
        mcp, skill = self._mcp(), self._skill()
        auto_load = SKILL_NAME in self._auto_load()
        return IntegrationStatus(
            enabled=(mcp, skill, auto_load) == ("installed", "installed", True),
            mcp=mcp,
            skill=skill,
            auto_load=auto_load,
        )

    def enable(self) -> IntegrationStatus:
        mcp, skill = self._mcp(), self._skill()
        if "foreign" in (mcp, skill):
            raise IntegrationError(
                f"the Hermes home already holds an MCP server {SERVER_NAME!r} or a skill "
                f"{SKILL_NAME!r} not managed by LLM Wiki Studio; nothing was changed"
            )
        if mcp == "outdated":
            self.hermes.mcp_remove(SERVER_NAME)
        if mcp != "installed":
            self.hermes.mcp_add(SERVER_NAME, self.command, SERVER_ARGS, self.env)
            if self._mcp() != "installed":  # the probe failed or was declined
                if self._mcp() != "absent":
                    self.hermes.mcp_remove(SERVER_NAME)
                raise IntegrationError(
                    f"the {SERVER_NAME} MCP server did not start under Hermes; nothing was enabled"
                )
        if skill != "installed":
            self.skill.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SKILL_SOURCE, self.skill)
        names = self._auto_load()
        if SKILL_NAME not in names:
            self.hermes.config_set(AUTO_LOAD, [*names, SKILL_NAME])
        status = self.status()
        if not status.enabled:
            raise IntegrationError(f"enablement did not read back as enabled: {status}")
        return status

    def disable(self) -> IntegrationStatus:
        names = self._auto_load()
        if SKILL_NAME in names:
            kept = [n for n in names if n != SKILL_NAME]
            if kept:
                self.hermes.config_set(AUTO_LOAD, kept)
            else:
                self.hermes.config_unset(AUTO_LOAD)
        if self._skill() in ("installed", "outdated"):
            shutil.rmtree(self.skill.parent)
            category = self.skill.parent.parent
            if not any(category.iterdir()):
                category.rmdir()
        if self._mcp() in ("installed", "outdated"):
            self.hermes.mcp_remove(SERVER_NAME)
        return self.status()
