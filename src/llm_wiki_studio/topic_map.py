"""Derived, deterministic maps of the stock: navigation projections that are never stored.

`build_map` draws how topics connect through their artifacts: each conversation-sized
topic and each visual artifact is a node, and only real Topic-Artifact links become
edges, so two topics relate on the map only by sharing an artifact.

`build_topic_map` draws one topic above its most recent current curated statements.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import Literal

from llm_wiki_studio.models import Artifact, Evidence, KnowledgeItem, Topic, stable_id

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


# Topic detail map geometry: the topic on top, its statements stacked below on a trunk.
TOPIC_MAP_WIDTH = 440
ROOT_HEIGHT = 40
ITEM_X = 52
ITEM_HEIGHT = 30
ITEM_ROW = 38
TRUNK_X = PAD + 20
MORE_WIDTH = 120
MAX_SHOWN = 6
ROOT_LABEL_BUDGET = 50
ITEM_LABEL_BUDGET = 42


def source_anchor(evidence_id: str) -> str:
    """A deterministic fragment id for one source-message row, safe whatever the id holds."""
    return stable_id("msg", evidence_id)


@dataclass(frozen=True)
class TopicMapItem:
    item: KnowledgeItem
    label: str
    sources: list[str]  # links to every evidence row of the item's source uids, in order
    href: str
    y: int
    path: str


@dataclass(frozen=True)
class TopicMap:
    root_label: str
    items: list[TopicMapItem]
    more: int
    more_y: int
    more_path: str
    height: int
    more_href: str = "#current-knowledge"
    width: int = TOPIC_MAP_WIDTH
    pad: int = PAD
    root_height: int = ROOT_HEIGHT
    item_x: int = ITEM_X
    item_width: int = TOPIC_MAP_WIDTH - PAD - ITEM_X
    item_height: int = ITEM_HEIGHT
    more_width: int = MORE_WIDTH


def build_topic_map(topic: Topic, evidence: Sequence[Evidence]) -> TopicMap:
    """The most recent six current items, oldest first; `evidence` is the topic's sources."""
    current = sorted(topic.current_knowledge, key=lambda k: (k.valid_from, k.id))
    shown = current[-MAX_SHOWN:]
    page = f"/topics/{topic.id}/sources"
    # One message uid can appear in several sessions of a topic: link every such row.
    rows: dict[str, list[str]] = {}
    for e in evidence:
        if e.source.message_uid:
            rows.setdefault(e.source.message_uid, []).append(e.id)
    top = PAD + ROOT_HEIGHT + 14
    items: list[TopicMapItem] = []
    for i, k in enumerate(shown):
        ids = [i for u in dict.fromkeys(k.source_message_uids) for i in rows.get(u, [])]
        sources = [f"{page}#{source_anchor(i)}" for i in ids]
        y = top + i * ITEM_ROW
        label = fit_label(k.statement, ITEM_LABEL_BUDGET)
        items.append(TopicMapItem(k, label, sources, sources[0] if sources else page, y, _trunk(y)))
    more_y = top + len(shown) * ITEM_ROW
    more = len(current) - len(shown)
    height = (more_y + ITEM_HEIGHT if more else more_y - ITEM_ROW + ITEM_HEIGHT) + PAD
    root = fit_label(topic.title, ROOT_LABEL_BUDGET)
    return TopicMap(root, items, more, more_y, _trunk(more_y), height)


def _trunk(y: int) -> str:
    """The line from the topic down the trunk and across to the node whose top is `y`."""
    return f"M{TRUNK_X} {PAD + ROOT_HEIGHT} V{y + ITEM_HEIGHT // 2} H{ITEM_X}"
