"""The linked compiled-note graph: explicit wikilinks only, kept by the engine's LinkGraph."""

import json
import shutil
from datetime import UTC, datetime

from llm_wiki_studio.lifecycle import TurnInput
from llm_wiki_studio.studio import Studio
from tests.conftest import FakeHermes

AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


def item(kind: str, name: str, content: str) -> dict[str, str]:
    return {"type": kind, "name": name, "content": content}


# Synthetic linked fixture. "ｓｑｌｉｔｅ" and "artifact versioning" are alias spellings of
# canonical notes; "Atlas roadmap" mentions other notes only as plain words.
LINKED = [
    item(
        "project",
        "Atlas Studio",
        "The team stock; it keeps [[artifact versioning]] and stores records in [[ｓｑｌｉｔｅ]].",
    ),
    item(
        "concept",
        "Artifact versioning",
        "Every artifact version is kept for later; see [[Retention policy]] for limits.",
    ),
    item(
        "entity",
        "SQLite",
        "The record store of the stock; it journals with [[Write-ahead logging]].",
    ),
    item("concept", "Write-ahead logging", "Readers continue while one writer commits to the log."),
    item(
        "project",
        "Atlas roadmap",
        "Atlas Studio adopts SQLite and artifact versioning next quarter.",
    ),
    item(
        "entity", "Tokyo, Japan", "The city where the Atlas team meets for its quarterly offsite."
    ),
    item(
        "project", "Team travel", "Planning for the quarterly offsite of the team; see [[Japan]]."
    ),
]


def capture(studio: Studio, turn_id: str, user: str, at: datetime = AT) -> None:
    studio.lifecycle.capture(
        TurnInput(
            source="hermes",
            session_id="20261201_090000_graph001",
            turn_id=turn_id,
            user=user,
            assistant="Recorded. The stock keeps these as linked notes for the team to find later.",
            occurred_at=at,
        )
    )


def curate(studio: Studio, turn_id: str, items: list[dict[str, str]], at: datetime = AT) -> None:
    # The chronicle turn carries a wikilink of its own: raw layers never join the graph.
    capture(studio, turn_id, f"Plan the Atlas stock work ({turn_id}); see [[Atlas roadmap]].", at)
    assert studio.lifecycle.curate(lambda prompt: json.dumps(items)).curated == 1


def linked(studio: Studio) -> Studio:
    curate(studio, "t1", LINKED)
    return studio


def edges(studio: Studio) -> set[tuple[str, str]]:
    return {(e.source, e.target) for e in studio.graph.wiki().edges}


def dead(studio: Studio) -> set[tuple[str, str]]:
    return {(d.source, d.target) for d in studio.graph.wiki().dead_links}


def test_explicit_wikilinks_become_forward_links_and_backlinks(studio: Studio) -> None:
    graph = linked(studio).graph
    atlas = graph.note("atlas-studio")
    assert atlas is not None
    assert [(link.name, link.key, link.exists) for link in atlas.links] == [
        ("artifact versioning", "artifact-versioning", True),
        ("ｓｑｌｉｔｅ", "sqlite", True),  # alias spellings resolve to the canonical note
    ]
    assert atlas.backlinks == []
    sqlite = graph.note("sqlite")
    assert sqlite is not None
    assert [(n.key, n.name) for n in sqlite.backlinks] == [("atlas-studio", "Atlas Studio")]
    assert [link.key for link in sqlite.links] == ["write-ahead-logging"]


def test_two_hop_neighbors_follow_forward_links_deterministically(studio: Studio) -> None:
    graph = linked(studio).graph
    atlas = graph.note("atlas-studio")
    assert atlas is not None
    assert [(n.key, n.via) for n in atlas.two_hop] == [("write-ahead-logging", ["sqlite"])]
    sqlite = graph.note("sqlite")
    assert sqlite is not None
    assert sqlite.two_hop == []  # the engine expands forward links only, never backlinks
    assert graph.note("atlas-studio") == atlas
    assert graph.note("no-such-note") is None


def test_no_relationship_is_invented_from_words_or_alias_punctuation(studio: Studio) -> None:
    linked(studio)
    assert edges(studio) == {
        ("atlas-studio", "artifact-versioning"),
        ("atlas-studio", "sqlite"),
        ("sqlite", "write-ahead-logging"),
    }
    # "Tokyo, Japan" is one alias: [[Japan]] stays a dead link instead of resolving to it.
    assert dead(studio) == {("artifact-versioning", "retention-policy"), ("team-travel", "japan")}


def test_dead_links_orphans_and_statistics_cover_compiled_notes_only(
    studio: Studio, fake_hermes: FakeHermes
) -> None:
    studio.sync()  # topic and evidence projections share the vault but stay outside the graph
    wiki = linked(studio).graph.wiki()
    assert [n.key for n in wiki.nodes] == [
        "artifact-versioning",
        "atlas-roadmap",
        "atlas-studio",
        "sqlite",
        "team-travel",
        "tokyo-japan",
        "write-ahead-logging",
    ]
    names = {d.target: d.name for d in wiki.dead_links}
    assert names == {"retention-policy": "Retention policy", "japan": "Japan"}
    # A chronicle mention of [[Atlas roadmap]] is not a compiled backlink.
    assert wiki.orphans == ["atlas-roadmap", "atlas-studio", "team-travel", "tokyo-japan"]
    assert [n.key for n in wiki.nodes if n.orphan] == wiki.orphans
    assert wiki.stats["compiled"] == {"notes": 7, "links": 3, "dead_links": 2, "orphans": 4}
    engine = wiki.stats["engine"]
    assert engine["graph"]["notes"] > 7  # the engine indexes every vault layer
    assert engine["index_engines"] and engine["vault"]["compiled"]
    assert "vault_path" not in engine


def test_a_new_note_resolves_an_earlier_dead_link(studio: Studio) -> None:
    linked(studio).graph.wiki()
    assert studio.graph.update() == 0  # nothing changed since the last read
    retention = item(
        "concept", "Retention policy", "Artifact versions older than a year are archived."
    )
    curate(studio, "t2", [retention], LATER)
    assert studio.graph.update() >= 1
    assert ("artifact-versioning", "retention-policy") in edges(studio)
    assert ("artifact-versioning", "retention-policy") not in dead(studio)


def test_a_note_moved_by_a_type_correction_keeps_its_links(studio: Studio) -> None:
    linked(studio)
    studio.graph.wiki()
    moved = item("project", "SQLite", "The record store; it journals with [[Write-ahead logging]].")
    curate(studio, "t2", [moved], LATER)  # entities/sqlite.md moves to projects/sqlite.md
    assert {("atlas-studio", "sqlite"), ("sqlite", "write-ahead-logging")} <= edges(studio)
    assert not any(target == "sqlite" for _, target in dead(studio))


def test_a_changed_note_drops_a_link_its_current_revision_no_longer_makes(studio: Studio) -> None:
    linked(studio)
    studio.graph.wiki()
    unlinked = item("entity", "SQLite", "The record store of the stock, now in STRICT tables.")
    curate(studio, "t2", [unlinked], LATER)
    assert ("sqlite", "write-ahead-logging") not in edges(studio)  # history is not a link
    assert "write-ahead-logging" in studio.graph.wiki().orphans


def test_a_removed_note_leaves_dead_links_and_no_node_until_rebuilt(studio: Studio) -> None:
    linked(studio)
    studio.graph.wiki()
    studio.stock.wiki.remove_file("concepts/write-ahead-logging.md")
    studio.graph.update()
    wiki = studio.graph.wiki()
    assert "write-ahead-logging" not in [n.key for n in wiki.nodes]
    assert ("sqlite", "write-ahead-logging") in dead(studio)
    assert studio.graph.note("write-ahead-logging") is None
    studio.rebuild_vault()  # the records are authoritative: the derived note comes back
    assert ("sqlite", "write-ahead-logging") in edges(studio)


def test_a_full_rebuild_is_deterministic_and_matches_incremental_updates(studio: Studio) -> None:
    linked(studio)
    curate(
        studio,
        "t2",
        [item("concept", "Retention policy", "Versions older than a year are archived.")],
        LATER,
    )
    incremental = studio.graph.wiki().model_dump(exclude={"stats"})
    assert studio.graph.rebuild()["notes"] > 7
    assert studio.graph.wiki().model_dump(exclude={"stats"}) == incremental
    shutil.rmtree(studio.stock.wiki.vault_path / ".llmwiki")  # derived: delete and rebuild
    studio.graph.rebuild()
    assert studio.graph.wiki().model_dump(exclude={"stats"}) == incremental


# -- review fixes ------------------------------------------------------------------

# How the pre-#8 projection rendered a corrected note: raw links, also in its history.
LEGACY_ATLAS = """---
type: "project"
name: "Atlas Studio"
aliases: ["Atlas Studio"]
id: "atlas-studio"
kind: "compiled-note"
updated: "2026-12-02T09:00:00+00:00"
---
# Atlas Studio

## For future assistant
The team stock; it keeps [[artifact versioning]].

## Sources
- capture legacy

## History
- Atlas Studio (2026-12-01 to 2026-12-02): The team stock; it keeps [[artifact versioning]] \
and stores records in [[SQLite]].
"""


def test_a_legacy_vault_never_shows_history_links_and_rebuild_reprojects_it(
    studio: Studio,
) -> None:
    from fastapi.testclient import TestClient

    from llm_wiki_studio.web import create_app

    linked(studio)
    unlinked = item("project", "Atlas Studio", "The team stock; it keeps [[artifact versioning]].")
    curate(studio, "t2", [unlinked], LATER)
    legacy = studio.stock.wiki.vault_path / "projects" / "atlas-studio.md"
    legacy.write_text(LEGACY_ATLAS, encoding="utf-8")  # a vault written before #8

    atlas = studio.graph.note("atlas-studio")
    assert atlas is not None
    assert [(link.key, link.exists) for link in atlas.links] == [("artifact-versioning", True)]
    assert atlas.two_hop == []  # nothing reached through the superseded [[SQLite]] link
    assert ("atlas-studio", "sqlite") not in edges(studio)
    before = studio.graph.wiki().model_dump(exclude={"stats"})
    client = TestClient(create_app(studio))
    assert client.get("/notes/atlas-studio").status_code == 200
    assert client.get("/api/notes/atlas-studio/graph").json()["two_hop"] == []

    studio.graph.rebuild()  # starts from the authoritative records
    assert "[[SQLite]]" not in legacy.read_text(encoding="utf-8")
    assert "[[artifact-versioning|artifact versioning]]" in legacy.read_text(encoding="utf-8")
    assert studio.graph.wiki().model_dump(exclude={"stats"}) == before


def test_drawings_skip_lines_to_notes_they_do_not_draw() -> None:
    from llm_wiki_studio.graph import GraphEdge, GraphNode, NoteNeighborhood, WikiGraph
    from llm_wiki_studio.graph_map import draw_neighborhood, draw_wiki

    stray = GraphNode(key="c", name="C", type="concept", via=["b"])
    hood = NoteNeighborhood(key="a", links=[], backlinks=[], two_hop=[stray])
    drawing = draw_neighborhood("a", "A", hood)
    assert {b.id for b in drawing.boxes} == {"a", "c"} and drawing.lines == []
    wiki = WikiGraph(
        nodes=[GraphNode(key="a", name="A", type="concept")],
        edges=[GraphEdge(source="a", target="gone")],
        dead_links=[],
        orphans=["a"],
        stats={},
    )
    assert draw_wiki(wiki).lines == []


def test_a_self_link_is_a_link_to_the_note_itself_not_a_dead_link(studio: Studio) -> None:
    from fastapi.testclient import TestClient

    from llm_wiki_studio.web import create_app

    loop = item("concept", "Recursion", "A definition that refers to [[Recursion]] itself.")
    curate(studio, "t1", [loop])
    recursion = studio.graph.note("recursion")
    assert recursion is not None
    assert [(link.key, link.exists) for link in recursion.links] == [("recursion", True)]
    assert recursion.backlinks == []
    wiki = studio.graph.wiki()
    assert (wiki.edges, wiki.dead_links, wiki.orphans) == ([], [], ["recursion"])
    page = TestClient(create_app(studio)).get("/notes/recursion").text
    explicit = page.split('id="note-links"', 1)[1].split("</section>", 1)[0]
    assert 'href="/notes/recursion"' in explicit and "未作成" not in explicit
    assert 'data-from="recursion" data-to="recursion"' in page  # drawn as a loop


def test_a_compiled_key_wins_over_a_chronicle_file_with_the_same_name(studio: Studio) -> None:
    launch = item("project", "Launch log", "The stock launched on [[2026-12-01]] after review.")
    curate(studio, "t1", [launch])  # writes chronicle/daily/2026-12-01.md
    assert dead(studio) == {("launch-log", "2026-12-01")}
    day = item("entity", "2026-12-01", "The day the Atlas team shipped the stock to everyone.")
    curate(studio, "t2", [day], LATER)
    assert edges(studio) == {("launch-log", "2026-12-01")}
    assert dead(studio) == set() and "2026-12-01" not in studio.graph.wiki().orphans
    studio.graph.rebuild()  # whichever file the engine registers first
    assert edges(studio) == {("launch-log", "2026-12-01")} and dead(studio) == set()
