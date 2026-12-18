"""Boundary to the Hermes Agent CLI.

Every call is an argument array (never a shell), runs with a bounded timeout and
reports failures as HermesError so one failed call never stops a sync pass.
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

SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
STATUS_TIMEOUT = 30.0
# Sessions of these sources are written by tools (Studio curation among them).
TOOL_SOURCES = frozenset({"tool"})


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

    def _run(self, args: list[str], timeout: float, stdin: str | None = None) -> str:
        env = {**os.environ, "HERMES_HOME": str(self.home)}
        try:
            proc = subprocess.Popen(
                [*self.command, *args],
                stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                start_new_session=True,  # lets a timeout kill Hermes and its children
            )
        except FileNotFoundError as exc:
            raise HermesError(f"Hermes CLI not found: {self.command[0]}") from exc
        try:
            stdout, stderr = proc.communicate(stdin, timeout=timeout)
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

    def curate(self, prompt: str) -> HermesAnswer:
        """One read-only model turn, recorded by Hermes as a hidden `tool` session.

        The prompt travels on stdin, never argv. Project rules, memory and preloaded
        skills are not injected, and only the harmless `todo` toolset is enabled.
        """
        stdout = self._run(
            [
                "chat",
                "--query-file",
                "-",
                "--oneshot",
                "--format",
                "stream-json",
                "--source",
                "tool",
                "--ignore-rules",
                "--toolsets",
                "todo",
                "--max-turns",
                "1",
            ],
            self.timeout,
            stdin=prompt,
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

    # -- profile configuration, only through `hermes config` and `hermes mcp` ----------

    def config_get(self, key: str) -> Any:
        """The value at a dotted config key, or None when it is not set."""
        try:
            out = self._run(["config", "get", key, "--json"], min(self.timeout, STATUS_TIMEOUT))
        except HermesError as exc:
            if "Config key not set" in str(exc):
                return None
            raise
        try:
            return json.loads(out)
        except json.JSONDecodeError as exc:
            raise HermesError(f"hermes config get {key} returned no JSON") from exc

    def config_set(self, key: str, value: Any) -> None:
        self._run(["config", "set", key, json.dumps(value)], self.timeout)

    def config_unset(self, key: str) -> None:
        self._run(["config", "unset", key], self.timeout)

    def mcp_add(self, name: str, command: str, args: Sequence[str], env: Mapping[str, str]) -> None:
        """`hermes mcp add` probes the server, then asks to enable its tools: all of them."""
        assignments = [f"{key}={value}" for key, value in env.items()]
        self._run(
            ["mcp", "add", name, "--command", command, "--env", *assignments, "--args", *args],
            self.timeout,
            stdin="y\n",
        )

    def mcp_remove(self, name: str) -> None:
        self._run(["mcp", "remove", name], self.timeout, stdin="y\n")

    def list_sessions(self, *, source: str, limit: int) -> list[SessionRow]:
        args = ["sessions", "list", "--source", source, "--limit", str(limit)]
        return parse_sessions_table(self._run(args, min(self.timeout, STATUS_TIMEOUT)))


def parse_sessions_table(text: str) -> list[SessionRow]:
    """Parse the fixed-column table printed by `hermes sessions list`.

    Columns are padded by character count, so header offsets slice every row.
    """
    lines = text.splitlines()
    if text.strip() == "No sessions found.":
        return []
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
