"""Deterministic drawings of the compiled-note graph: derived navigation, never stored.

Every drawing is shown beside lists that state the same notes and links, so the drawing
is never the only way to read the graph. Notes stand in one column, tier by tier, and each
link is an arc on the right from one note to another, so no line ever runs under a note and
narrow screens read the column as it is. The wiki graph has one tier per connected group; a
note's neighborhood one tier each for its backlinks, itself, its links and its two-hop
neighbors.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Literal

from llm_wiki_studio.graph import NoteNeighborhood, WikiGraph
from llm_wiki_studio.topic_map import fit_label

BoxKind = Literal["note", "orphan", "missing", "seed"]
LineKind = Literal["link", "dead", "derived"]
TierKind = Literal["group", "backlinks", "seed", "links", "two-hop"]

NODE_WIDTH = 300
NODE_HEIGHT = 34
PAD = 12
ROW = NODE_HEIGHT + 12
TIER_GAP = 16
LABEL_HEIGHT = 22
LABEL_BUDGET = 34  # display columns; East Asian wide characters count as two
END_OFFSET = 7  # arcs leave a note below its middle and arrive above it: A→B and B→A differ
MAX_REACH = 360
MISSING = "?"  # marks a drawn note that is not compiled yet; never part of a key


@dataclass(frozen=True)
class Box:
    id: str  # the note's canonical key, or MISSING + the key a dead link names
    title: str
    label: str
    kind: BoxKind
    x: int
    y: int

    @property
    def href(self) -> str | None:
        return None if self.kind == "missing" else f"/notes/{self.id}"


@dataclass(frozen=True)
class Line:
    source: str
    target: str
    kind: LineKind
    path: str


@dataclass(frozen=True)
class Tier:
    kind: TierKind
    y: int


@dataclass(frozen=True)
class GraphDrawing:
    boxes: list[Box]
    lines: list[Line]
    tiers: list[Tier]  # labelled tiers only
    width: int
    height: int
    node_width: int = NODE_WIDTH
    node_height: int = NODE_HEIGHT


Spec = tuple[str, str, BoxKind]  # id, title, kind


def _reach(a: Box, b: Box) -> int:
    """How far right the arc between two notes reaches: farther for notes farther apart."""
    return min(24 + abs(b.y - a.y) * 2 // 5, MAX_REACH)


def _arc(a: Box, b: Box) -> str:
    x, reach = PAD + NODE_WIDTH, _reach(a, b)
    start = a.y + NODE_HEIGHT // 2 + END_OFFSET
    end = b.y + NODE_HEIGHT // 2 - END_OFFSET
    return f"M{x},{start} C{x + reach},{start} {x + reach},{end} {x},{end}"


def _draw(
    tiers: list[tuple[TierKind, list[Spec]]],
    links: list[tuple[str, str, LineKind]],
    labelled: bool,
) -> GraphDrawing:
    boxes: dict[str, Box] = {}
    marks: list[Tier] = []
    y = PAD
    for kind, specs in tiers:
        if not specs:
            continue
        if labelled:
            marks.append(Tier(kind=kind, y=y + LABEL_HEIGHT - 8))
            y += LABEL_HEIGHT
        for box_id, title, box_kind in specs:
            if box_id in boxes:  # a note is drawn once
                continue
            label = fit_label(title, LABEL_BUDGET)
            boxes[box_id] = Box(box_id, title, label, box_kind, PAD, y)
            y += ROW
        y += TIER_GAP
    # Derived data may name a note the drawing does not hold: such a line is left out.
    drawable = [(s, t, kind) for s, t, kind in links if s in boxes and t in boxes]
    lines = [Line(s, t, kind, _arc(boxes[s], boxes[t])) for s, t, kind in drawable]
    height = y - TIER_GAP - ROW + NODE_HEIGHT + PAD if boxes else 0
    # A cubic arc peaks at 3/4 of its reach; the drawing is only as wide as its widest arc.
    reach = max((_reach(boxes[s], boxes[t]) for s, t, _ in drawable), default=0)
    width = PAD + NODE_WIDTH + reach * 3 // 4 + 2 * PAD
    return GraphDrawing(list(boxes.values()), lines, marks, width, height)


def draw_wiki(graph: WikiGraph) -> GraphDrawing:
    """Every compiled note, explicit link, dead link (to a not-yet note) and orphan."""
    specs: dict[str, Spec] = {
        n.key: (n.key, n.name, "orphan" if n.orphan else "note") for n in graph.nodes
    }
    links: list[tuple[str, str, LineKind]] = [
        (e.source, e.target, "link") for e in graph.edges if {e.source, e.target} <= specs.keys()
    ]
    for dead in graph.dead_links:
        if dead.source in specs:
            missing = MISSING + dead.target
            specs.setdefault(missing, (missing, dead.name, "missing"))
            links.append((dead.source, missing, "dead"))
    neighbors: dict[str, set[str]] = {key: set() for key in specs}
    for source, target, _ in links:
        neighbors[source].add(target)
        neighbors[target].add(source)
    groups: list[list[str]] = []
    seen: set[str] = set()
    for start in sorted(specs, key=lambda i: (i.startswith(MISSING), i)):  # notes lead
        if start in seen:
            continue
        group, queue = [], deque([start])
        seen.add(start)
        while queue:
            current = queue.popleft()
            group.append(current)
            for nxt in sorted(neighbors[current] - seen):
                seen.add(nxt)
                queue.append(nxt)
        groups.append(group)
    groups.sort(key=lambda group: (-len(group), group[0]))
    return _draw([("group", [specs[i] for i in group]) for group in groups], links, False)


def draw_neighborhood(key: str, name: str, hood: NoteNeighborhood) -> GraphDrawing:
    """One note: its backlinks above it, its own links and its two-hop neighbors below."""
    forward: list[Spec] = [
        (link.key, link.name, "note") if link.exists else (MISSING + link.key, link.name, "missing")
        for link in hood.links
        if link.key != key  # a link to the note itself is a loop on its own box
    ]
    drawn = {spec[0] for spec in forward}
    tiers: list[tuple[TierKind, list[Spec]]] = [
        ("backlinks", [(n.key, n.name, "note") for n in hood.backlinks if n.key not in drawn]),
        ("seed", [(key, name, "seed")]),
        ("links", forward),
        ("two-hop", [(n.key, n.name, "note") for n in hood.two_hop]),
    ]
    links: list[tuple[str, str, LineKind]] = [
        (key, spec[0], "dead" if spec[2] == "missing" else "link") for spec in forward
    ]
    links += [(key, key, "link") for link in hood.links if link.key == key]
    links += [(n.key, key, "derived") for n in hood.backlinks]
    links += [(via, n.key, "derived") for n in hood.two_hop for via in n.via]
    return _draw(tiers, links, True)
