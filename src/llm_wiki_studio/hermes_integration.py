"""Explicit, reversible enablement of the memory protocol in one Hermes home.

`enable` adds exactly three things to the supplied home, through supported paths only:
the `llm_wiki_studio` MCP stdio server (`hermes mcp add`, which also probes that it
starts), the `llm-wiki-memory` protocol skill (a local skill folder under the home's
`skills/`) and that skill's name in `skills.auto_load` (`hermes config set`), so every
new session loads the protocol. The server entry pins this home (`HERMES_HOME`), the
Hermes command and the Studio data directory, because Hermes hands stdio servers only a
filtered environment: the curator then runs in the enabled profile, never the default.

Ownership is explicit: the server entry carries a Studio marker in its env and the skill
file a marker in its metadata. Anything of the same name without the marker is
"foreign" and never changed, and `skills.auto_load` is only touched alongside Studio's
own skill. `enable` is all or nothing: every owned target is snapshotted first, and any
failure restores exactly what this invocation changed. Both commands are idempotent and
read the state back.
"""

from __future__ import annotations

import shlex
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from llm_wiki_studio.config import PREFIX
from llm_wiki_studio.hermes import HermesClient
from llm_wiki_studio.mcp_server import SERVER_NAME

SKILL_NAME = "llm-wiki-memory"
SKILL_CATEGORY = "llm-wiki-studio"
SKILL_SOURCE = Path(__file__).parent / "hermes_skills" / SKILL_NAME / "SKILL.md"
MANAGED_MARKER = "managed-by: llm-wiki-studio"
MANAGED_ENV = (f"{PREFIX}MANAGED_BY", "llm-wiki-studio")
SERVER_ARGS = ["-m", "llm_wiki_studio.cli", "mcp"]
SERVER_KEY = f"mcp_servers.{SERVER_NAME}"
AUTO_LOAD = "skills.auto_load"

Part = Literal["absent", "installed", "outdated", "foreign"]


class IntegrationError(RuntimeError):
    """Enablement refused or failed; the home is left exactly as it was."""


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
        self.env = {
            f"{PREFIX}DATA_DIR": str(data_dir),
            f"{PREFIX}CURATOR": curator,
            f"{PREFIX}HERMES_BIN": shlex.join(hermes.command),
            MANAGED_ENV[0]: MANAGED_ENV[1],
            "HERMES_HOME": str(hermes.home),
        }
        # The entry exactly as `hermes mcp add` writes it for this command and env.
        self.server = {"command": python, "args": SERVER_ARGS, "env": self.env, "enabled": True}
        self.skill = hermes.home / "skills" / SKILL_CATEGORY / SKILL_NAME / "SKILL.md"

    def _mcp(self) -> Part:
        entry = self.hermes.config_get(SERVER_KEY)
        if entry is None:
            return "absent"
        env = entry.get("env") if isinstance(entry, dict) else None
        if not isinstance(env, dict) or env.get(MANAGED_ENV[0]) != MANAGED_ENV[1]:
            return "foreign"
        return "installed" if entry == self.server else "outdated"

    def _skill(self) -> Part:
        if not self.skill.exists():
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
        mcp, skill, names = self._mcp(), self._skill(), self._auto_load()
        if "foreign" in (mcp, skill) or (skill == "absent" and SKILL_NAME in names):
            raise IntegrationError(
                f"the Hermes home already holds an MCP server {SERVER_NAME!r} or a skill "
                f"{SKILL_NAME!r} not managed by LLM Wiki Studio; nothing was changed"
            )
        undo: list[Callable[[], None]] = []
        try:
            if mcp != "installed":
                undo.append(self._restore_mcp(self.hermes.config_get(SERVER_KEY)))
                if mcp == "outdated":
                    self.hermes.mcp_remove(SERVER_NAME)
                self.hermes.mcp_add(SERVER_NAME, self.command, SERVER_ARGS, self.env)
                if self._mcp() != "installed":  # the probe failed or was declined
                    raise IntegrationError(f"the {SERVER_NAME} MCP server did not start")
            if skill != "installed":
                undo.append(self._restore_skill())
                self.skill.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SKILL_SOURCE, self.skill)
            if SKILL_NAME not in names:
                undo.append(lambda: self._set_auto_load(names))
                self.hermes.config_set(AUTO_LOAD, [*names, SKILL_NAME])
            status = self.status()
            if not status.enabled:
                raise IntegrationError(f"enablement did not read back as enabled: {status}")
        except Exception as exc:
            failed = self._undo(undo)
            note = f"; could not restore: {'; '.join(failed)}" if failed else "; nothing changed"
            raise IntegrationError(f"enabling failed: {exc}{note}") from exc
        return status

    def disable(self) -> IntegrationStatus:
        if self._skill() in ("installed", "outdated"):  # auto_load names Studio's skill
            names = self._auto_load()
            if SKILL_NAME in names:
                self._set_auto_load([n for n in names if n != SKILL_NAME])
            self.skill.unlink()
            for folder in (self.skill.parent, self.skill.parent.parent):
                if folder.exists() and not any(folder.iterdir()):
                    folder.rmdir()
        if self._mcp() in ("installed", "outdated"):
            self.hermes.mcp_remove(SERVER_NAME)
        return self.status()

    def _set_auto_load(self, names: list[str]) -> None:
        if names:
            self.hermes.config_set(AUTO_LOAD, names)
        elif self.hermes.config_get(AUTO_LOAD) is not None:
            self.hermes.config_unset(AUTO_LOAD)

    def _restore_mcp(self, original: Any) -> Callable[[], None]:
        def restore() -> None:
            if self.hermes.config_get(SERVER_KEY) is not None:
                self.hermes.mcp_remove(SERVER_NAME)
            if original is not None:  # exactly the entry this invocation replaced
                self.hermes.config_set(SERVER_KEY, original)

        return restore

    def _restore_skill(self) -> Callable[[], None]:
        original = self.skill.read_bytes() if self.skill.is_file() else None
        created = [d for d in (self.skill.parent.parent, self.skill.parent) if not d.exists()]

        def restore() -> None:
            if original is not None:
                self.skill.write_bytes(original)
            else:
                self.skill.unlink(missing_ok=True)
            for folder in reversed(created):
                if folder.exists() and not any(folder.iterdir()):
                    folder.rmdir()

        return restore

    @staticmethod
    def _undo(steps: list[Callable[[], None]]) -> list[str]:
        """Run the undo steps newest first; return what could not be restored."""
        failed = []
        for step in reversed(steps):
            try:
                step()
            except Exception as exc:  # keep restoring the rest
                failed.append(str(exc))
        return failed
