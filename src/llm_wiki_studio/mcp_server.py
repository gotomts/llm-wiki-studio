"""The Studio memory protocol as an MCP stdio server (`llm-wiki-studio mcp`).

Each tool is one method of `MemoryService` (memory_*) or `Ideas` (idea_*). Its input
schema is the method's input model with unknown fields refused, and its answer is the
method's output model as structured content. Names are already what Hermes keeps
when it registers MCP tools as
`mcp__<server>__<tool>` (letters, digits and "_" only, 64 characters at most).
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Annotated, Any, get_type_hints

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ConfigDict

from llm_wiki_studio.ideas import IdeaCreate, IdeaQuery, IdeaRead, IdeaUpdate
from llm_wiki_studio.memory import (
    CaptureInput,
    CorrectInput,
    CurateInput,
    MemoryService,
    RecallInput,
    SearchInput,
)

SERVER_NAME = "llm_wiki_studio"


class StatsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


# tool name -> (service method, input model, description)
MEMORY_TOOLS: dict[str, tuple[str, type[BaseModel], str]] = {
    "memory_search": (
        "search",
        SearchInput,
        "Diagnose retrieval: ranked compiled notes and chronicle days with scores, strategies "
        "and provenance. Never records recall; use memory_recall to bring knowledge into an "
        "answer.",
    ),
    "memory_recall": (
        "recall",
        RecallInput,
        "Before answering a substantive request, recall current wiki knowledge as one context "
        "block within a token budget. Each entry names its source note, revision and captured "
        "turns. Recall is recorded only for the entries returned. `conflicts` lists open "
        "contradictions on recalled notes: treat those notes as disputed, not settled.",
    ),
    "memory_capture": (
        "capture",
        CaptureInput,
        "After a meaningful answer, capture the turn (owner message and answer, verbatim) into "
        "the chronicle. Trivial, delegated, maintenance and Studio-generated text is not "
        "stored, and capturing the same turn again changes nothing. When the owner's message "
        "contradicts a recalled note, list it in `contradicts` with the recalled revision: "
        "Studio opens a conflict and changes nothing until the owner authorizes memory_correct. "
        "A newly captured turn asks for bounded curation by itself.",
    ),
    "memory_curate": (
        "curate",
        CurateInput,
        "Compile a bounded batch of pending captured turns into linked wiki notes now. Studio "
        "already curates after every captured turn: call this only when the owner asks. "
        "Answers `busy` without waiting when a curation run is in progress.",
    ),
    "memory_stats": (
        "stats",
        StatsInput,
        "Authoritative counts and health of captures, curation, notes, conflicts, the link "
        "graph, the index and recall. Holds no paths or contents.",
    ),
    "memory_correct": (
        "correct",
        CorrectInput,
        "Apply one open conflict as a correction, only after the owner explicitly approved "
        "that exact change. Requires the conflict id and the exact revision it contradicts; "
        "fails if the note changed since. The old revision stays as history.",
    ),
}
IDEA_TOOLS: dict[str, tuple[str, type[BaseModel], str]] = {
    "idea_create": (
        "create",
        IdeaCreate,
        "Save one uncommitted proposal in the Ideas stock, only when the owner explicitly asks "
        "to save it as an Idea; never infer one from conversation. Pass only provenance you "
        "exactly know. It is not a memory_capture, starts no curation and authorizes no work.",
    ),
    "idea_list": (
        "list",
        IdeaQuery,
        "List or search Ideas, newest updated first, by words, status and scope. Ideas are "
        "uncommitted proposals, never confirmed knowledge.",
    ),
    "idea_read": (
        "read",
        IdeaRead,
        "Read one Idea with its sources, related records and status history.",
    ),
    "idea_update": (
        "update",
        IdeaUpdate,
        "Change exactly the given fields of one Idea, only as the owner explicitly asked. "
        "`adopted` records a decision: it authorizes no implementation and creates no Issue.",
    ),
}
TOOLS = {**MEMORY_TOOLS, **IDEA_TOOLS}


def _tool(service: object, method: str, model: type[BaseModel]) -> Callable[..., Any]:
    """A function whose keyword parameters are the model's fields, for MCPServer."""
    bound = getattr(service, method)

    def call(**arguments: Any) -> Any:
        try:
            args = [model.model_validate(arguments)] if model is not StatsInput else []
            return bound(*args)
        except ValueError as exc:  # invalid input or a refused correction: tell the agent why
            raise ToolError(str(exc)) from exc

    call.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [
            inspect.Parameter(
                name,
                inspect.Parameter.KEYWORD_ONLY,
                default=inspect.Parameter.empty if field.is_required() else field.get_default(),
                annotation=Annotated[field.annotation, field],
            )
            for name, field in model.model_fields.items()
        ],
        return_annotation=get_type_hints(bound)["return"],
    )
    return call


def create_server(memory: MemoryService) -> MCPServer:
    server = MCPServer(SERVER_NAME)
    for name, (method, model, description) in TOOLS.items():
        service = memory.studio.stock.ideas if name in IDEA_TOOLS else memory
        server.add_tool(
            _tool(service, method, model),
            name=name,
            description=description,
            structured_output=True,
        )
        # MCPServer drops unknown arguments silently; the protocol refuses them instead.
        tool = server._tool_manager.get_tool(name)
        if tool is None:  # pragma: no cover - add_tool just registered it
            raise RuntimeError(f"tool {name} was not registered")
        tool.fn_metadata.arg_model.model_config["extra"] = "forbid"
        tool.fn_metadata.arg_model.model_rebuild(force=True)
        tool.parameters["additionalProperties"] = False
    return server
