"""The Studio MCP stdio server, driven by a real MCP client over a real subprocess.

Like Hermes, the client hands the server only a filtered environment plus the server
entry's own `env`, so these tests pass nothing but the Studio data directory and curator.
Each `session()` is a new server process: a fresh agent session.
"""

import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import anyio
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from llm_wiki_studio.config import Settings
from llm_wiki_studio.mcp_server import SERVER_NAME, TOOLS
from llm_wiki_studio.memory import MemoryService
from llm_wiki_studio.studio import Studio

SESSION = "20261201_090000_mcp00001"
DECISION = "Decision for Atlas: nightly backups are written to the cold archive bucket."
ANSWER = "Noted: Atlas nightly backups go to the cold archive bucket from now on, as decided."
COMMAND = [sys.executable, "-m", "llm_wiki_studio.cli", "mcp"]


def server_env(data_dir: Path, auto_curate: int = 0) -> dict[str, str]:
    return {
        "LLM_WIKI_STUDIO_DATA_DIR": str(data_dir),
        "LLM_WIKI_STUDIO_CURATOR": "deterministic",
        "LLM_WIKI_STUDIO_AUTO_CURATE": str(auto_curate),
    }


def session(
    data_dir: Path,
    *calls: tuple[str, dict[str, Any]],
    command: list[str] = COMMAND,
    env: dict[str, str] | None = None,
) -> Any:
    """Run the calls in one new server process; return listed tools and each result."""
    environment = env if env is not None else server_env(data_dir)

    async def main() -> Any:
        params = StdioServerParameters(command=command[0], args=command[1:], env=environment)
        async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            results = [await client.call_tool(name, args) for name, args in calls]
            return tools, results

    return anyio.run(main)


def capture_args(**extra: Any) -> dict[str, Any]:
    return {"session_id": SESSION, "user": DECISION, "assistant": ANSWER, **extra}


def test_tools_have_hermes_safe_names_and_strict_structured_schemas(tmp_path: Path) -> None:
    tools, _ = session(tmp_path / "data")
    assert (
        {t.name for t in tools}
        == set(TOOLS)
        == {
            "memory_search",
            "memory_recall",
            "memory_capture",
            "memory_curate",
            "memory_stats",
            "memory_correct",
            "idea_create",
            "idea_list",
            "idea_read",
            "idea_update",
        }
    )
    for tool in tools:
        # Hermes registers `mcp__<server>__<tool>`, sanitized and limited to 64 chars.
        wire = f"mcp__{SERVER_NAME}__{tool.name}"
        assert re.fullmatch(r"[A-Za-z0-9_]+", wire) and len(wire) <= 64
        assert tool.input_schema.get("additionalProperties") is False, tool.name
        assert tool.output_schema and tool.output_schema["type"] == "object", tool.name
        assert tool.description


def test_fresh_session_recalls_what_an_earlier_session_captured(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _, (captured, curated) = session(
        data, ("memory_capture", capture_args(turn_id="t1")), ("memory_curate", {"limit": 5})
    )
    assert not captured.is_error and captured.structured_content["status"] == "captured"
    assert not curated.is_error and curated.structured_content["pending"] == 0
    _, (recalled, again) = session(
        data,
        ("memory_recall", {"query": "Atlas nightly backups cold archive"}),
        ("memory_capture", capture_args(turn_id="t1")),
    )
    body = recalled.structured_content
    assert not recalled.is_error and "cold archive bucket" in body["context"]
    assert body["recorded"] and body["included"]
    assert any(
        captured.structured_content["id"] in h["provenance"]["captures"] for h in body["results"]
    )
    assert again.structured_content["status"] == "duplicate"


def test_a_captured_turn_is_curated_without_memory_curate(tmp_path: Path) -> None:
    """The production path: memory_capture alone leads to a curated turn, even after
    the server process that captured it has exited."""
    data = tmp_path / "data"
    _, (captured,) = session(
        data, ("memory_capture", capture_args(turn_id="t1")), env=server_env(data, 2)
    )
    assert captured.structured_content["status"] == "captured"
    assert captured.structured_content["curation_requested"] is True
    deadline = time.monotonic() + 60
    while (stats := _stats(data)).curated < 1 and time.monotonic() < deadline:
        time.sleep(0.2)
    assert (stats.total, stats.curated, stats.pending, stats.failed) == (1, 1, 0, 0)
    _, (recalled,) = session(data, ("memory_recall", {"query": "Atlas nightly backups"}))
    assert "cold archive bucket" in recalled.structured_content["context"]


def _stats(data_dir: Path) -> Any:
    studio = Studio(Settings(data_dir=data_dir, auto_curate=0))
    try:
        return MemoryService(studio).stats().captures
    finally:
        studio.stock.store.close()


def test_invalid_arguments_and_failed_corrections_are_tool_errors(tmp_path: Path) -> None:
    _, (extra, empty, stale) = session(
        tmp_path / "data",
        ("memory_capture", capture_args(unexpected=True)),
        ("memory_search", {"query": " "}),
        ("memory_correct", {"conflict_id": "conflict-x", "revision": "rev-x", "authorized": True}),
    )
    assert extra.is_error and "unexpected" in extra.content[0].text
    assert empty.is_error
    assert stale.is_error and "unknown conflict" in stale.content[0].text


def test_stats_are_structured_and_publish_no_paths_or_contents(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _, (_, stats) = session(data, ("memory_capture", capture_args()), ("memory_stats", {}))
    assert not stats.is_error and stats.structured_content["captures"]["total"] == 1
    text = stats.content[0].text
    assert str(tmp_path) not in text and "cold archive" not in text and SESSION not in text


def test_the_server_refuses_to_start_without_an_explicit_data_directory(tmp_path: Path) -> None:
    proc = subprocess.run(
        COMMAND,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
    )
    assert proc.returncode != 0 and "LLM_WIKI_STUDIO_DATA_DIR" in proc.stderr
    assert not (tmp_path / "runtime").exists()
