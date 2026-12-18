"""Boundary to the Hermes Agent CLI.

Every call is an argument array (never a shell), runs with a bounded timeout and
reports failures as HermesError so callers can degrade one panel, not the page.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
STATUS_TIMEOUT = 30.0


class HermesError(RuntimeError):
    """A Hermes CLI call failed, timed out, or returned output we cannot trust."""


@dataclass(frozen=True)
class HermesAnswer:
    text: str
    session_id: str | None


@dataclass(frozen=True)
class SessionRow:
    session_id: str
    title: str | None
    preview: str | None
    last_active: str


class TaskRow(BaseModel):
    """A Kanban task as Hermes reports it; unknown fields are kept, not interpreted."""

    model_config = ConfigDict(extra="allow")

    id: str
    title: str = ""
    status: str = "unknown"
    assignee: str | None = None


def resolve_hermes_home(env: Mapping[str, str]) -> Path:
    """The active Hermes home: $HERMES_HOME, or the documented default when unset."""
    value = env.get("HERMES_HOME")
    return Path(value).expanduser() if value else Path.home() / ".hermes"


class HermesClient:
    def __init__(
        self,
        command: Sequence[str] = ("hermes",),
        *,
        home: Path | None = None,
        timeout: float = 180.0,
    ) -> None:
        self.command = tuple(command)
        self.home = home or resolve_hermes_home(os.environ)
        self.timeout = timeout

    def _run(self, args: list[str], timeout: float) -> str:
        env = {**os.environ, "HERMES_HOME": str(self.home)}
        try:
            proc = subprocess.Popen(
                [*self.command, *args],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                start_new_session=True,  # lets a timeout kill Hermes and its children
            )
        except FileNotFoundError as exc:
            raise HermesError(f"Hermes CLI not found: {self.command[0]}") from exc
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise HermesError(f"hermes {args[0]} timed out after {timeout:g}s") from exc
        if proc.returncode != 0:
            detail = (stderr.strip() or stdout.strip())[-500:]
            raise HermesError(f"hermes {' '.join(args[:2])} exited {proc.returncode}: {detail}")
        return stdout

    def export_session(self, session_id: str, dest_dir: Path) -> Path:
        if not SESSION_ID.fullmatch(session_id):
            raise HermesError(f"refusing unsafe Hermes session id {session_id!r}")
        dest_dir.mkdir(parents=True, exist_ok=True)
        out = dest_dir / f"{session_id}.jsonl"
        self._run(
            [
                "sessions",
                "export",
                "--format",
                "jsonl",
                "--redact",
                "--yes",
                "--session-id",
                session_id,
                str(out),
            ],
            self.timeout,
        )
        if not out.exists():
            raise HermesError(f"hermes did not write an export for {session_id}")
        return out

    def ask(self, query: str) -> HermesAnswer:
        # `--query=` keeps a query that starts with "-" from being parsed as an option.
        stdout = self._run(
            ["chat", f"--query={query}", "--format", "stream-json", "--source", "tool"],
            self.timeout,
        )
        result = None
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("type") == "result":
                result = event
        if result is None:
            raise HermesError("hermes chat returned no result event")
        if result.get("error") or result.get("exit_code"):
            raise HermesError(
                f"hermes chat failed: {result.get('error') or result.get('exit_code')}"
            )
        return HermesAnswer(
            text=str(result.get("text") or ""), session_id=result.get("session_id") or None
        )

    def list_sessions(self, limit: int = 20) -> list[SessionRow]:
        return parse_sessions_table(
            self._run(["sessions", "list", "--limit", str(limit)], STATUS_TIMEOUT)
        )

    def list_tasks(self) -> list[TaskRow]:
        stdout = self._run(["kanban", "list", "--json"], STATUS_TIMEOUT)
        try:
            data: Any = json.loads(stdout)
            if not isinstance(data, list):
                raise TypeError("expected a JSON list")
            return [TaskRow.model_validate(item) for item in data]
        except (json.JSONDecodeError, TypeError, ValidationError) as exc:
            raise HermesError(f"unexpected `hermes kanban list --json` output: {exc}") from exc


def parse_sessions_table(text: str) -> list[SessionRow]:
    """Parse the fixed-column table printed by `hermes sessions list`.

    Columns are padded by character count, so header offsets slice every row.
    """
    lines = text.splitlines()
    header = next((i for i, line in enumerate(lines) if line.startswith("Title")), None)
    if header is None or not all(h in lines[header] for h in ("Preview", "Last Active", "ID")):
        raise HermesError("unrecognized `hermes sessions list` output")
    head = lines[header]
    cols = [0, head.index("Preview"), head.index("Last Active"), head.index("ID")]

    def cell(value: str) -> str | None:
        value = value.strip()
        return None if value in ("", "—") else value

    rows = []
    for line in lines[header + 1 :]:
        if line.startswith((" ", "─")) or len(line) <= cols[3]:
            continue
        session_id = line[cols[3] :].strip()
        if not SESSION_ID.fullmatch(session_id):
            continue
        rows.append(
            SessionRow(
                session_id=session_id,
                title=cell(line[: cols[1]]),
                preview=cell(line[cols[1] : cols[2]]),
                last_active=line[cols[2] : cols[3]].strip(),
            )
        )
    return rows
