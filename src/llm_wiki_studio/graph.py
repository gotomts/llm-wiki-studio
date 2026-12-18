"""The linked compiled-note graph: llmwiki-harness's LinkGraph over the derived vault.

Edges come only from explicit `[[wikilinks]]`: the vault projection writes each link of a
note's current revision as `[[canonical key|text]]`, so the engine resolves exactly the
note Studio's canonical key names, and escapes every other `[[`. Nothing is inferred from
words. Like the vault, the engine's graph database is derived: `update` re-reads changed
files, `rebuild` projects the records into a fresh vault and re-reads all of it.

Scope: a node is a compiled note, `<compiled folder>/<key>.md` with a canonical key as its
stem. Chronicle, raw, topic, evidence and artifact files share the vault and the engine's
tables but are unlinked by design, so they are never nodes, backlinks or orphans.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from llmwiki.core.graph import LinkGraph
from llmwiki.core.harness import ContextMemoryHarness
from pydantic import BaseModel

from llm_wiki_studio.lifecycle import FOLDERS, Lifecycle, NoteLink, note_key
from llm_wiki_studio.models import CompiledNote, NoteType
from llm_wiki_studio.wiki import WikiProjection, engine_config

TYPES: dict[str, NoteType] = {folder: kind for kind, folder in FOLDERS.items()}


class GraphNode(BaseModel):
    key: str
    name: str
    type: NoteType
    orphan: bool = False
    via: list[str] = []  # two-hop neighbors: the forward links that lead to this note


class GraphEdge(BaseModel):
    """An explicit link from one compiled note to another."""

    source: str
    target: str


class DeadLink(BaseModel):
    """An explicit link whose canonical key names no compiled note in the graph."""

    source: str
    target: str
    name: str


class WikiGraph(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    dead_links: list[DeadLink]
    orphans: list[str]
    stats: dict[str, Any]


class NoteNeighborhood(BaseModel):
    """`links` are the note's own explicit links (authoritative); `backlinks` and
    `two_hop` are navigation derived from other notes' links."""

    key: str
    links: list[NoteLink]
    backlinks: list[GraphNode]
    two_hop: list[GraphNode]


def compiled_key(path: str) -> str | None:
    """The canonical key of a vault path if it is a compiled note, else None."""
    folder, _, name = path.partition("/")
    stem = name.removesuffix(".md")
    if folder in TYPES and name.endswith(".md") and "/" not in name and note_key(stem) == stem:
        return stem
    return None


def _update(graph: LinkGraph) -> int:
    """The engine's incremental update, plus one repair it needs.

    The engine keeps a link to a removed file as a dead edge to that file's path, which
    never resolves again, even when the note reappears (a type correction moves it to
    another folder). Bumping the source's mtime makes the engine re-read it.
    """
    processed = int(graph.update_incremental())
    stale = {source for source, target in graph.dead_links() if target.endswith(".md")}
    for source in stale:
        path = graph.vault_path / source
        if path.exists():
            st = path.stat()
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    if stale:
        processed += int(graph.update_incremental())
    return processed


@dataclass(frozen=True)
class _Links:
    """The explicit links of the compiled notes, as the engine resolves them."""

    paths: dict[str, str]  # canonical key -> vault path of every compiled note
    notes: dict[str, CompiledNote]
    forward: dict[str, list[str]]  # source -> compiled notes it links to (never itself)
    dead: dict[str, list[str]]  # source -> keys that reach no compiled note


class NoteGraph:
    def __init__(
        self, wiki: WikiProjection, lifecycle: Lifecycle, reproject: Callable[[], None]
    ) -> None:
        self.projection = wiki
        self.lifecycle = lifecycle
        self.reproject = reproject  # rebuilds the derived vault from the records

    @contextmanager
    def _engine(self) -> Iterator[ContextMemoryHarness]:
        with ContextMemoryHarness(config=engine_config(self.projection.vault_path)) as harness:
            yield harness

    def update(self) -> int:
        """Incremental update: re-read only vault files changed since the last update."""
        with self._engine() as harness:
            return _update(harness.graph)

    def rebuild(self) -> dict[str, int]:
        """Full deterministic rebuild: project the records into a fresh vault, then rebuild
        the engine's graph from it, so no file an earlier projection wrote survives."""
        self.reproject()
        with self._engine() as harness:
            stats: dict[str, int] = harness.graph.rebuild()
            return stats

    def _paths(self) -> dict[str, str]:
        """{canonical key: vault path} of every compiled note file."""
        root = self.projection.vault_path
        found = {
            key: rel
            for folder in TYPES
            for path in (root / folder).glob("*.md")
            if (key := compiled_key(rel := path.relative_to(root).as_posix()))
        }
        return dict(sorted(found.items()))

    def _links(self, harness: ContextMemoryHarness) -> _Links:
        """The engine's resolution, intersected with each note's current explicit links.

        The records say which links a note makes now; the engine says where each link in
        the vault resolves. A target is mapped to a canonical key whatever the engine chose
        (a compiled note, or a chronicle or topic file of the same name), so a compiled key
        always wins and the order the engine read files in never matters. Links the vault
        holds but the current revision does not (an older projection) are never edges.
        """
        graph = harness.graph
        _update(graph)
        paths = self._paths()
        notes = {n.id: n for n in self.lifecycle.notes()}
        resolved: dict[str, set[str]] = {key: set() for key in paths}
        by_path = {path: key for key, path in paths.items()}
        for key, path in paths.items():
            for target in graph.neighbors(path):
                resolved[key].add(compiled_key(target) or note_key(Path(target).stem))
        for source, target in graph.dead_links():
            if source in by_path:
                resolved[by_path[source]].add(note_key(target))
        forward: dict[str, list[str]] = {}
        dead: dict[str, list[str]] = {}
        for key in paths:
            current = notes[key].current.links if key in notes else []
            explicit = [k for k in dict.fromkeys(note_key(n) for n in current) if k and k != key]
            forward[key] = sorted(k for k in explicit if k in paths and k in resolved[key])
            dead[key] = sorted(k for k in explicit if k not in forward[key])
        return _Links(paths, notes, forward, dead)

    def _node(self, links: _Links, key: str, **extra: Any) -> GraphNode:
        note = links.notes.get(key)
        name = note.current.name if note else key
        kind = TYPES[links.paths[key].split("/")[0]]
        return GraphNode(key=key, name=name, type=kind, **extra)

    def wiki(self) -> WikiGraph:
        with self._engine() as harness:
            links = self._links(harness)
            engine = harness.stats()
        edges = [GraphEdge(source=s, target=t) for s, ts in links.forward.items() for t in ts]
        dead = [_dead(s, t, links.notes) for s, ts in links.dead.items() for t in ts]
        linked = {e.target for e in edges}
        orphans = [key for key in links.paths if key not in linked]
        nodes = [self._node(links, k, orphan=k not in linked) for k in links.paths]
        for drop in ("vault_path", "cache"):
            engine.pop(drop, None)
        compiled = {
            "notes": len(nodes),
            "links": len(edges),
            "dead_links": len(dead),
            "orphans": len(orphans),
        }
        return WikiGraph(
            nodes=nodes,
            edges=edges,
            dead_links=dead,
            orphans=orphans,
            stats={"compiled": compiled, "engine": engine},
        )

    def note(self, key: str) -> NoteNeighborhood | None:
        """The note's explicit links, backlinks and two-hop neighbors; None if not in the graph.

        Two-hop neighbors follow the engine's `neighborhood`: the links of the note's links,
        never backlinks of backlinks, leaving out the note and its direct neighbors.
        """
        with self._engine() as harness:
            links = self._links(harness)
        if key not in links.paths or key not in links.notes:
            return None
        forward = links.forward[key]
        back = sorted(s for s, targets in links.forward.items() if key in targets)
        near = {key, *forward, *back}
        hop2 = sorted({t for f in forward for t in links.forward[f]} - near)
        return NoteNeighborhood(
            key=key,
            links=[
                # A link to the note itself is explicit and resolved, though never an edge.
                NoteLink(name=name, key=target, exists=target in forward or target == key)
                for name in links.notes[key].current.links
                if (target := note_key(name))
            ],
            backlinks=[self._node(links, k) for k in back],
            two_hop=[
                self._node(links, k, via=[f for f in forward if k in links.forward[f]])
                for k in hop2
            ],
        )


def _dead(source: str, target: str, notes: dict[str, CompiledNote]) -> DeadLink:
    note = notes.get(source)
    names = [n for n in note.current.links if note_key(n) == target] if note else []
    return DeadLink(source=source, target=target, name=names[0] if names else target)
