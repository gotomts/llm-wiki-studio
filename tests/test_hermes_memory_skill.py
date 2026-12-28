"""The shipped memory-protocol skill must name the real tools and state every rule."""

import re

from llm_wiki_studio.hermes_integration import MANAGED_MARKER, SKILL_NAME, SKILL_SOURCE
from llm_wiki_studio.mcp_server import SERVER_NAME, TOOLS
from tests.test_hermes_skill import frontmatter

TEXT = SKILL_SOURCE.read_text(encoding="utf-8")
BODY = " ".join(TEXT.split())


def test_skill_metadata_and_ownership_marker() -> None:
    meta = frontmatter(TEXT)
    assert meta["name"] == SKILL_NAME
    assert "recall" in meta["description"] and "capture" in meta["description"]
    assert MANAGED_MARKER in TEXT


def test_skill_names_every_tool_as_hermes_registers_it() -> None:
    named = set(re.findall(r"mcp__llm_wiki_studio__(\w+)", TEXT))
    assert named == set(TOOLS)
    assert SERVER_NAME == "llm_wiki_studio"


def test_skill_passes_the_real_session_id() -> None:
    assert "${HERMES_SESSION_ID}" in TEXT  # Hermes substitutes it when loading the skill


def test_skill_states_the_protocol_rules() -> None:
    for rule in (
        "Before answering",  # recall first
        "After a meaningful answer",  # capture after
        "Do not capture",  # exclusions
        "Curation runs by itself",  # Studio curates after capture
        "only when the owner asks",  # memory_curate is not routine
        "Cite",  # provenance use
        "contradicts",  # conflict path
        "explicitly approves",  # authorization
        "never call memory_correct",  # no silent supersede
        "not available",  # disabled behavior
        "built-in memory",  # does not replace Hermes memory
        "tool_search",  # Hermes may defer MCP tools
    ):
        assert rule in BODY, rule


def test_skill_keeps_project_knowledge_out_of_built_in_memory() -> None:
    for rule in (
        # built-in memory holds only compact facts that apply to every task
        "Use Hermes built-in memory only for compact facts that apply across every task",
        # what Studio captures is not written to built-in memory as well
        "Project decisions, corrections, plans and sourced knowledge captured in Studio "
        "must not also be written to built-in memory",
        # recall never feeds built-in memory
        "Never copy recalled wiki content into built-in memory",
    ):
        assert rule in BODY, rule


def test_skill_saves_ideas_only_on_an_explicit_request() -> None:
    for rule in (
        "Save an Idea only when the owner explicitly asks",
        "Never save one from ordinary conversation",
        "do not capture that request with memory_capture",
        "never authorizes implementation",
        "do not create an Issue",
        "exact provenance you know",
        "`speaker_id`",
        "Never guess who said it",
    ):
        assert rule in BODY, rule
