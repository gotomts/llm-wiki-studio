"""Derive diagram geometry and flows from structured memory (presentation only)."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import datetime

from llm_wiki_studio.memory import Memory
from llm_wiki_studio.models import Correction, Fact, TopicSummary

MAP_WIDTH = 360
MAP_LEAVES = 6


def truncate(text: str, units: int) -> str:
    """Cut text to a display width where East Asian wide characters count double."""
    out, used = "", 0
    for ch in text:
        width = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        if used + width > units - 1:
            return out.rstrip() + "…"
        out, used = out + ch, used + width
    return out


@dataclass(frozen=True)
class Node:
    kind: str  # project | topic | fact | more
    x: int
    y: int
    w: int
    h: int
    label: str
    sub: str
    href: str | None
    title: str


@dataclass(frozen=True)
class TopicMap:
    nodes: list[Node]
    edges: list[str]  # SVG path data
    height: int


def topic_map(project: str, summaries: list[TopicSummary], facts: list[Fact]) -> TopicMap:
    """A vertical tree: project → topics → current facts. Fits 360 units wide."""
    total = sum(s.current_count for s in summaries)
    nodes = [
        Node(
            "project",
            12,
            12,
            336,
            56,
            truncate(project, 40),
            f"{len(summaries)} topics · {total} current facts",
            None,
            project,
        )
    ]
    edges: list[str] = []
    y = 92
    for summary in summaries:
        topic = summary.topic
        href = f"/topics/{topic.id}"
        nodes.append(
            Node(
                "topic",
                32,
                y,
                316,
                54,
                truncate(topic.title, 38),
                f"{summary.current_count} current · {summary.superseded_count} superseded · "
                f"{summary.evidence_count} evidence",
                href,
                topic.title,
            )
        )
        edges.append(f"M24 68 V{y + 27} H32")
        topic_y, y = y, y + 66
        current = [f for f in facts if f.topic_id == topic.id and f.status == "current"]
        shown = current[-MAP_LEAVES:]
        leaves = [
            (truncate(f.statement, 40), f"{href}#fact-{f.id}", f.statement, "fact") for f in shown
        ]
        if len(current) > len(shown):
            leaves.append((f"+{len(current) - len(shown)} more facts", href, "", "more"))
        for label, leaf_href, title, kind in leaves:
            nodes.append(Node(kind, 60, y, 288, 32, label, "", leaf_href, title))
            edges.append(f"M46 {topic_y + 54} V{y + 16} H60")
            y += 40
        y += 14
    return TopicMap(nodes=nodes, edges=edges, height=max(y, 100))


def decision_chains(memory: Memory, topic_id: str) -> list[list[Fact]]:
    """Each chain runs from an original fact through its replacements, oldest first."""
    facts = memory.facts(topic_id)
    by_id = {f.id: f for f in facts}
    replaced = {f.superseded_by for f in facts if f.superseded_by}
    chains = []
    for root in (f for f in facts if f.id not in replaced):
        chain = [root]
        while chain[-1].superseded_by in by_id:
            chain.append(by_id[chain[-1].superseded_by or ""])
        chains.append(chain)
    return chains


@dataclass(frozen=True)
class Transition:
    correction: Correction
    before: Fact
    after: Fact


def transitions(memory: Memory, topic_id: str) -> list[Transition]:
    found = []
    for correction in memory.corrections():
        before = memory.get_fact(correction.original_id)
        after = memory.get_fact(correction.replacement_id)
        if before and after and before.topic_id == topic_id:
            found.append(Transition(correction, before, after))
    return found


@dataclass(frozen=True)
class TimelineEvent:
    at: datetime
    kind: str  # session | statement | correction
    label: str
    anchor: str | None


def timeline(memory: Memory, topic_id: str) -> list[TimelineEvent]:
    topic = memory.topic(topic_id)
    events = []
    if topic:
        events.append(
            TimelineEvent(topic.started_at, "session", f"Session started: {topic.title}", None)
        )
    for fact in memory.facts(topic_id):
        if fact.authority == "owner-statement":
            events.append(
                TimelineEvent(fact.valid_from, "statement", fact.statement, f"fact-{fact.id}")
            )
    for item in transitions(memory, topic_id):
        events.append(
            TimelineEvent(
                item.correction.corrected_at,
                "correction",
                f"Corrected: {item.after.statement}",
                f"fact-{item.after.id}",
            )
        )
    return sorted(events, key=lambda e: e.at)
