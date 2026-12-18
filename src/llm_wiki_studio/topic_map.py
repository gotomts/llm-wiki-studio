"""A derived, deterministic map of how topics connect through their artifacts.

The map is a navigation projection of the structured stock and is never stored. Each
conversation-sized topic and each visual artifact is a node; only real Topic-Artifact
links become edges, so two topics relate on the map only by sharing an artifact.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from itertools import accumulate
from typing import Literal

from llm_wiki_studio.models import Artifact, Topic

NodeKind = Literal["topic", "artifact"]

WIDTH = 600
NODE_WIDTH = 232
NODE_HEIGHT = 40
ROW = 56  # even, so half-row offsets stay whole pixels
PAD = 12
CLUSTER_GAP = 28
TOPIC_X = PAD
ARTIFACT_X = WIDTH - PAD - NODE_WIDTH
LABEL_BUDGET = 26  # display columns; East Asian wide characters count as two


@dataclass(frozen=True)
class MapNode:
    kind: NodeKind
    id: str
    title: str
    label: str
    x: int
    y: int

    @property
    def href(self) -> str:
        return f"/{self.kind}s/{self.id}"


@dataclass(frozen=True)
class MapEdge:
    topic_id: str
    artifact_id: str
    path: str


@dataclass(frozen=True)
class MapCluster:
    """One connected group; also the text equivalent of that part of the drawing."""

    topics: list[tuple[Topic, list[Artifact]]]
    artifacts: list[tuple[Artifact, list[Topic]]]
    y: int
    height: int


@dataclass(frozen=True)
class KnowledgeMap:
    clusters: list[MapCluster]
    nodes: list[MapNode]
    edges: list[MapEdge]
    width: int
    height: int
    node_width: int = NODE_WIDTH
    node_height: int = NODE_HEIGHT


def fit_label(text: str, budget: int = LABEL_BUDGET) -> str:
    """Shorten text to the display budget with an ellipsis; the full title stays elsewhere."""
    widths = [2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text]
    if sum(widths) <= budget:
        return text
    cut = next(i for i, used in enumerate(accumulate(widths)) if used > budget - 1)
    return text[:cut].rstrip() + "…"


def build_map(
    linked: list[tuple[Topic, list[Artifact]]], artifacts: list[Artifact]
) -> KnowledgeMap:
    """Lay out topics (in the given order) and artifacts, grouped by shared artifacts."""
    known = {a.id: a for a in artifacts}
    order = {t.id: i for i, (t, _) in enumerate(linked)}
    topic_by_id = {t.id: t for t, _ in linked}
    arts_of = {t.id: sorted({a.id for a in arts if a.id in known}) for t, arts in linked}
    topics_of: dict[str, list[str]] = {key: [] for key in sorted(known)}
    for topic_id, keys in arts_of.items():
        for key in keys:
            topics_of[key].append(topic_id)

    groups: list[tuple[list[str], list[str]]] = []
    seen: set[str] = set()
    seeds = [("topic", t.id) for t, _ in linked] + [("artifact", key) for key in topics_of]
    for kind, seed in seeds:
        if f"{kind}:{seed}" in seen:
            continue
        group_topics: list[str] = []
        group_artifacts: list[str] = []
        stack = [(kind, seed)]
        while stack:
            k, rid = stack.pop()
            if f"{k}:{rid}" in seen:
                continue
            seen.add(f"{k}:{rid}")
            if k == "topic":
                group_topics.append(rid)
                stack += [("artifact", key) for key in arts_of[rid]]
            else:
                group_artifacts.append(rid)
                stack += [("topic", tid) for tid in topics_of[rid]]
        group_topics.sort(key=order.__getitem__)

        def barycenter(key: str) -> tuple[float, str]:
            rows = [order[tid] for tid in topics_of[key]]
            return (sum(rows) / len(rows) if rows else 0.0, key)

        groups.append((group_topics, sorted(group_artifacts, key=barycenter)))

    clusters: list[MapCluster] = []
    nodes: list[MapNode] = []
    edges: list[MapEdge] = []
    top = PAD
    for group_topics, group_artifacts in groups:
        rows = max(len(group_topics), len(group_artifacts))
        y_of: dict[str, int] = {}
        columns: tuple[tuple[NodeKind, list[str]], ...] = (
            ("topic", group_topics),
            ("artifact", group_artifacts),
        )
        for column, ids in columns:
            offset = (rows - len(ids)) * ROW // 2
            for i, rid in enumerate(ids):
                y = top + offset + i * ROW
                y_of[f"{column}:{rid}"] = y
                title = topic_by_id[rid].title if column == "topic" else known[rid].title
                x = TOPIC_X if column == "topic" else ARTIFACT_X
                nodes.append(MapNode(column, rid, title, fit_label(title), x, y))
        for tid in group_topics:
            for key in arts_of[tid]:
                y1 = y_of[f"topic:{tid}"] + NODE_HEIGHT // 2
                y2 = y_of[f"artifact:{key}"] + NODE_HEIGHT // 2
                x1, x2 = TOPIC_X + NODE_WIDTH, ARTIFACT_X
                mid = (x1 + x2) // 2
                edges.append(MapEdge(tid, key, f"M{x1} {y1} C{mid} {y1} {mid} {y2} {x2} {y2}"))
        height = (rows - 1) * ROW + NODE_HEIGHT
        clusters.append(
            MapCluster(
                topics=[(topic_by_id[t], [known[k] for k in arts_of[t]]) for t in group_topics],
                artifacts=[
                    (
                        known[k],
                        [topic_by_id[t] for t in sorted(topics_of[k], key=order.__getitem__)],
                    )
                    for k in group_artifacts
                ],
                y=top,
                height=height,
            )
        )
        top += height + CLUSTER_GAP
    total = top - CLUSTER_GAP + PAD if groups else 0
    return KnowledgeMap(clusters, nodes, edges, WIDTH, total)
