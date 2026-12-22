"""Multi-strategy retrieval and token-budget recall over the compiled wiki.

Synthetic linked + chronological fixture. Turn times are relative to now because the
engine's temporal window is measured from the current clock; offsets stay far from the
window edges so no test depends on the time of day.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from llmwiki.core.assembler import estimate_tokens
from markupsafe import escape
from pydantic import ValidationError

from llm_wiki_studio import cli
from llm_wiki_studio.config import Settings
from llm_wiki_studio.i18n import LOCALE_COOKIE
from llm_wiki_studio.lifecycle import TurnInput
from llm_wiki_studio.models import CompiledNote
from llm_wiki_studio.recall import HEADER, ContextQuery, RecallContext, RecallQuery
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.web import create_app

NOW = datetime.now(UTC)
ASSISTANT = "Recorded. The stock keeps these as linked notes for the team to find later."


def item(kind: str, name: str, content: str) -> dict[str, str]:
    return {"type": kind, "name": name, "content": content}


def capture(studio: Studio, turn_id: str, user: str, at: datetime) -> str:
    result = studio.lifecycle.capture(
        TurnInput(
            source="hermes",
            session_id="20261201_090000_recall01",
            turn_id=turn_id,
            user=user,
            assistant=ASSISTANT,
            occurred_at=at,
            url=f"https://chat.example/turns/{turn_id}",
        )
    )
    assert result.id is not None
    return result.id


def curate(studio: Studio, turn_id: str, items: list[dict[str, str]], at: datetime) -> str:
    capture_id = capture(studio, turn_id, f"Plan the Atlas stock work ({turn_id}).", at)
    assert studio.lifecycle.curate(lambda prompt: json.dumps(items)).curated == 1
    return capture_id


LINKED = [
    item(
        "project",
        "Atlas Studio",
        "The team stock; it stores records in [[SQLite]] and keeps [[Artifact versioning]].",
    ),
    item("entity", "SQLite", "The record store; it journals with [[Write-ahead logging]]."),
    item("concept", "Write-ahead logging", "Readers continue while one writer commits."),
    item("concept", "Artifact versioning", "Every artifact version is kept, never overwritten."),
    item("concept", "保存方針", "アーティファクトは版ごとに保存し、上書きしない。"),
]


@pytest.fixture
def ids(studio: Studio) -> dict[str, str]:
    """t1 compiles the linked notes; t2 supersedes SQLite; t3-t5 stay in the chronicle."""
    found = {
        "t1": curate(studio, "t1", LINKED, NOW - timedelta(days=2)),
        "t2": curate(
            studio,
            "t2",
            [item("entity", "SQLite", "Replaced: the record store moved to DuckDB files.")],
            NOW - timedelta(days=1),
        ),
    }
    found["t3"] = capture(
        studio, "t3", "We discussed the marmot migration plan for the archive.", NOW - timedelta(40)
    )
    found["t4"] = capture(
        studio,
        "t4",
        "The marmot rollout starts with the archive team next week.",
        NOW - timedelta(1),
    )
    found["t5"] = capture(
        studio, "t5", "アーティファクトは版ごとに保存する方針を確認した。", NOW - timedelta(days=1)
    )
    return found


def q(text: str, *strategies: str, **extra: Any) -> RecallQuery:
    chosen = list(strategies or ["keyword"])
    return RecallQuery.model_validate({"query": text, "strategies": chosen, **extra})


def keys(retrieval: Any) -> list[str]:
    return [h.provenance.note or h.path for h in retrieval.results]


# -- strategies ---------------------------------------------------------------


def test_keyword_only_returns_current_notes_with_provenance(
    studio: Studio, ids: dict[str, str]
) -> None:
    found = studio.recall.retrieve(q("Write-ahead logging", "keyword"))
    assert found.results, "the keyword strategy finds the note"
    top = found.results[0]
    assert (top.kind, top.path, top.title) == (
        "note",
        "concepts/write-ahead-logging.md",
        "Write-ahead logging",
    )
    assert top.snippet == "Readers continue while one writer commits."
    assert top.via == ["keyword"] and top.score > 0 and top.strength is None
    assert top.provenance.note == "write-ahead-logging"
    assert top.provenance.captures == [ids["t1"]]
    assert top.provenance.urls == ["https://chat.example/turns/t1"]
    assert top.provenance.links == ["/notes/write-ahead-logging", f"/captures#{ids['t1']}"]
    # SQLite only mentions write-ahead logging in its superseded revision.
    assert "sqlite" not in keys(found)


def test_graph_only_returns_linked_neighbors_not_the_seed(
    studio: Studio, ids: dict[str, str]
) -> None:
    found = studio.recall.retrieve(q("Atlas Studio", "graph"))
    assert {"sqlite", "artifact-versioning"} <= set(keys(found))
    assert "atlas-studio" not in keys(found)
    assert all(h.via == ["graph"] for h in found.results)
    sqlite = next(h for h in found.results if h.provenance.note == "sqlite")
    # The current revision decides recall text and provenance, never the superseded one.
    assert sqlite.snippet == "Replaced: the record store moved to DuckDB files."
    assert sqlite.provenance.captures == [ids["t2"]]


def test_temporal_returns_recent_chronicle_turns_inside_the_window(
    studio: Studio, ids: dict[str, str]
) -> None:
    found = studio.recall.retrieve(q("marmot", "temporal", days_back=7))
    assert len(found.results) == 1
    day = found.results[0]
    assert day.kind == "chronicle" and day.via == ["temporal"]
    assert day.path == f"chronicle/daily/{(NOW - timedelta(days=1)).date().isoformat()}.md"
    assert day.provenance.captures == [ids["t4"]]  # t3 is 40 days old, outside the window
    assert "marmot rollout" in day.snippet and "migration" not in day.snippet
    wide = studio.recall.retrieve(q("marmot", "temporal", days_back=60))
    assert {c for h in wide.results for c in h.provenance.captures} == {ids["t3"], ids["t4"]}


def test_fused_retrieval_is_deterministic_rrf_with_attribution(
    studio: Studio, ids: dict[str, str]
) -> None:
    query = q("Atlas", "keyword", "graph", "temporal", top_k=10)
    first = studio.recall.retrieve(query, record=False)
    again = studio.recall.retrieve(query, record=False)
    assert first == again
    assert first.fusion == "rrf"
    vias = {tuple(h.via) for h in first.results}
    assert ("keyword",) in vias and ("graph",) in vias
    assert any(len(v) > 1 for v in vias), vias  # a chronicle day found by two strategies
    scores = [h.score for h in first.results]
    assert scores == sorted(scores, reverse=True)
    single = studio.recall.retrieve(q("Atlas", "keyword"), record=False)
    assert single.fusion == "none"


def test_strategy_selection_is_validated() -> None:
    for bad in (
        {"query": "x", "strategies": ["semantic"]},
        {"query": "x", "strategies": []},
        {"query": "   "},
        {"query": "x", "top_k": 0},
        {"query": "x", "top_k": 51},
        {"query": "x", "days_back": 0},
    ):
        with pytest.raises(ValidationError):
            RecallQuery.model_validate(bad)
    with pytest.raises(ValidationError):
        ContextQuery(query="x", token_budget=10)
    assert RecallQuery(query="x", strategies=["temporal", "keyword", "keyword"]).strategies == [
        "keyword",
        "temporal",
    ]


# -- stale and superseded content ---------------------------------------------


def test_superseded_content_is_excluded_unless_history_is_requested(
    studio: Studio, ids: dict[str, str]
) -> None:
    assert studio.recall.retrieve(q("journals")).results == []
    # Graph neighbors of a note found only through its history are not recalled either.
    assert studio.recall.retrieve(q("journals", "keyword", "graph")).results == []
    found = studio.recall.retrieve(q("journals", include_history=True))
    assert keys(found) == ["sqlite"]
    sqlite = found.results[0]
    assert sqlite.snippet == "Replaced: the record store moved to DuckDB files."
    assert [r.content for r in sqlite.history] == [LINKED[1]["content"]]
    assert all(r.valid_to is not None for r in sqlite.history)


def test_a_former_note_name_matches_only_when_history_is_requested(studio: Studio) -> None:
    # Full-width and ASCII spellings share one canonical key, so the second turn renames
    # the note. The full-width spelling survives only as the superseded revision's name.
    old, new = "ＱＵＯＫＫＡ Store", "Quokka Store"
    curate(
        studio, "r1", [item("concept", old, "The archive keeps every capture.")], NOW - timedelta(2)
    )
    curate(
        studio,
        "r2",
        [item("concept", new, "The archive now compresses captures.")],
        NOW - timedelta(1),
    )
    note = studio.lifecycle.note("quokka-store")
    assert note is not None and note.current.name == new
    assert [r.name for r in note.history] == [old]
    former = "ＱＵＯＫＫＡ"
    assert studio.recall.retrieve(q(former)).results == []
    found = studio.recall.retrieve(q(former, include_history=True))
    assert keys(found) == ["quokka-store"]
    hit = found.results[0]
    assert (hit.title, hit.snippet) == (new, "The archive now compresses captures.")
    assert [(r.name, r.valid_to is not None) for r in hit.history] == [(old, True)]
    ctx = studio.recall.context(
        ContextQuery(query=former, include_history=True, token_budget=1000), record=False
    )
    current, _, history = ctx.context.partition("Superseded, not current:")
    assert former not in current and old in history


def test_a_stale_engine_vault_never_decides_recall(studio: Studio, ids: dict[str, str]) -> None:
    vault = studio.stock.wiki.vault_path
    # A legacy projection: a note with no record, and a stale copy in an old folder.
    (vault / "entities" / "ghost-journal.md").write_text("# Ghost\n\nquokka journals\n")
    (vault / "concepts" / "sqlite.md").write_text("# SQLite\n\nquokka: SQLite is current.\n")
    assert studio.recall.retrieve(q("quokka", "keyword", "graph")).results == []


def test_superseded_chronicle_turns_stay_out_of_current_recall(studio: Studio) -> None:
    capture(studio, "t6", "Pelican notes: the record store is DuckDB now.", NOW - timedelta(3))
    studio.lifecycle.curate(
        lambda prompt: json.dumps(
            [item("entity", "Pelican", "Pelican is the archive service, first version.")]
        )
    )
    capture(studio, "t7", "Pelican notes: we revised it again for clarity.", NOW - timedelta(1))
    studio.lifecycle.curate(
        lambda prompt: json.dumps(
            [item("entity", "Pelican", "Pelican is the archive service, second version.")]
        )
    )
    assert studio.lifecycle.note("pelican") is not None
    found = studio.recall.retrieve(q("pelican", "temporal", days_back=7))
    captured = {c for h in found.results for c in h.provenance.captures}
    assert capture_id(studio, "t7") in captured
    assert capture_id(studio, "t6") not in captured  # its only revision is history now
    marked = studio.recall.retrieve(q("pelican", "temporal", include_history=True))
    assert capture_id(studio, "t6") not in {
        c for h in marked.results for c in h.provenance.captures
    }


def other_project_day(studio: Studio, at: datetime) -> list[str]:
    """Same-day turns of an unrelated project that share common query words."""
    return [
        capture(
            studio,
            f"borealis-{n}",
            f"Borealis standup {n}: the Borealis billing backup job failed; policy review moved.",
            at + timedelta(minutes=n),
        )
        for n in range(6)
    ]


ALL = ("keyword", "graph", "temporal")
SMALL = ((5, 1000), (1, 250))  # (top_k, token budget): roomy, and room for one entry


def atlas_note(studio: Studio, *extra: dict[str, str]) -> None:
    """The Atlas backup decision, compiled into a note (plus any linked notes)."""
    capture(
        studio, "atlas-1", "Decision: Atlas nightly backups go to the cold archive bucket.", NOW
    )
    note = item("concept", "Atlas backup policy", "Atlas backs up nightly to cold archive.")
    assert studio.lifecycle.curate(lambda prompt: json.dumps([note, *extra])).curated


def first_entry(ctx: RecallContext) -> str:
    return ctx.context.split("\n### ")[1]


def test_a_relevant_note_beats_unrelated_same_day_chronicle(studio: Studio) -> None:
    atlas_note(studio)
    unrelated = other_project_day(studio, NOW - timedelta(hours=6))  # still uncurated
    for top_k, budget in SMALL:
        ctx = studio.recall.context(
            ContextQuery(query="Atlas backup policy", top_k=top_k, token_budget=budget)
        )
        assert ctx.results[0].provenance.note == "atlas-backup-policy", (top_k, budget)
        assert first_entry(ctx).startswith("Atlas backup policy")
        assert "Borealis" not in first_entry(ctx)
        assert not set(unrelated) & set(ctx.results[0].provenance.captures)
    wide = studio.recall.retrieve(q("Atlas backup policy", *ALL))
    assert "chronicle" in [h.kind for h in wide.results]  # still found, after the note


def test_a_strongly_relevant_chronicle_beats_a_weakly_related_note(studio: Studio) -> None:
    atlas_note(studio)  # shares only "backup" with the query
    unrelated = other_project_day(studio, NOW - timedelta(hours=6))
    for top_k, budget in SMALL:
        ctx = studio.recall.context(
            ContextQuery(query="Borealis billing backup", top_k=top_k, token_budget=budget)
        )
        assert ctx.results[0].kind == "chronicle", (top_k, budget)
        assert first_entry(ctx).startswith("Chronicle") and "Borealis" in first_entry(ctx)
        assert set(unrelated) <= set(ctx.results[0].provenance.captures)
    wide = studio.recall.retrieve(q("Borealis billing backup", *ALL))
    assert "atlas-backup-policy" in keys(wide)  # the weak note is still found, after it
    order = [(h.coverage, h.score) for h in wide.results]
    assert order == sorted(order, reverse=True)  # coverage, then fused score


def test_linked_notes_of_a_weak_match_never_crowd_out_chronicle(studio: Studio) -> None:
    neighbours = [
        item("concept", f"Atlas area {n}", f"Atlas area {n} of the plan.") for n in "ABCD"
    ]
    hub = item(
        "project",
        "Atlas runbook",
        "The backup runbook: " + " ".join(f"[[Atlas area {n}]]" for n in "ABCD"),
    )
    atlas_note(studio, hub, *neighbours)
    other_project_day(studio, NOW - timedelta(hours=6))
    found = studio.recall.retrieve(q("Borealis billing backup", *ALL, top_k=2))
    assert found.results[0].kind == "chronicle", keys(found)
    wide = studio.recall.retrieve(q("Borealis billing backup", *ALL, top_k=10))
    linked = [h for h in wide.results if h.provenance.note and h.provenance.note != "atlas-runbook"]
    # Reached through the weak runbook match, they rank only as well as it does.
    assert linked and all(h.coverage == pytest.approx(1 / 3) for h in linked)


def test_chronicle_stays_the_fallback_when_no_note_matches(studio: Studio) -> None:
    atlas_note(studio)
    unrelated = other_project_day(studio, NOW - timedelta(hours=6))
    found = studio.recall.retrieve(q("Borealis standup", *ALL, top_k=1))
    assert [h.kind for h in found.results] == ["chronicle"]
    assert set(found.results[0].provenance.captures) == set(unrelated)
    ctx = studio.recall.context(ContextQuery(query="Borealis standup", top_k=1, token_budget=250))
    assert ctx.included == [found.results[0].path]


def capture_id(studio: Studio, turn_id: str) -> str:
    return next(c.id for c in studio.lifecycle.captures() if c.source.message_uid == turn_id)


# -- Japanese / CJK -------------------------------------------------------------


def test_japanese_queries_use_the_engine_cjk_bigrams(studio: Studio, ids: dict[str, str]) -> None:
    found = studio.recall.retrieve(q("記録の保存方針", "keyword"))
    assert found.query_tokens == ["記録", "録の", "の保", "保存", "存方", "方針"]
    assert "保存方針" in keys(found)
    note = next(h for h in found.results if h.provenance.note == "保存方針")
    assert note.provenance.links[0] == "/notes/保存方針"
    days = studio.recall.retrieve(q("版ごとの保存", "temporal"))
    assert ids["t5"] in {c for h in days.results for c in h.provenance.captures}


# -- token-budget context -------------------------------------------------------


def test_context_never_exceeds_the_budget_and_keeps_provenance(
    studio: Studio, ids: dict[str, str]
) -> None:
    for budget in (50, 60, 90, 150, 400, 4000):
        ctx = studio.recall.context(
            ContextQuery(query="Atlas", strategies=["keyword", "graph"], token_budget=budget),
            record=False,
        )
        assert ctx.tokens_used == estimate_tokens(ctx.context) <= budget, budget
    ctx = studio.recall.context(
        ContextQuery(query="Atlas", strategies=["keyword", "graph"], token_budget=4000),
        record=False,
    )
    assert ctx.context.startswith("## Wiki Context\n")
    assert ctx.included == [h.path for h in ctx.results]
    assert f"Source: /notes/atlas-studio · note atlas-studio · captures {ids['t1']}" in ctx.context
    assert "via graph" in ctx.context
    assert "Replaced: the record store moved to DuckDB files." in ctx.context
    assert "journals" not in ctx.context
    again = studio.recall.context(
        ContextQuery(query="Atlas", strategies=["keyword", "graph"], token_budget=4000),
        record=False,
    )
    assert again.context == ctx.context


def test_a_small_budget_truncates_text_but_never_the_source_marker(
    studio: Studio, ids: dict[str, str]
) -> None:
    def wal(budget: int) -> RecallContext:
        query = ContextQuery(
            query="Write-ahead logging", strategies=["keyword"], token_budget=budget
        )
        return studio.recall.context(query, record=False)

    whole = wal(1000)
    assert "Readers continue while one writer commits." in whole.context
    cut = wal(whole.tokens_used - 3)
    assert cut.included == ["concepts/write-ahead-logging.md"]
    assert cut.tokens_used <= whole.tokens_used - 3
    assert "Source: /notes/write-ahead-logging · note write-ahead-logging" in cut.context
    assert "Readers continue" in cut.context and cut.context.rstrip().endswith("…")


def test_history_in_context_is_marked_and_separate(studio: Studio, ids: dict[str, str]) -> None:
    ctx = studio.recall.context(
        ContextQuery(query="journals", include_history=True, token_budget=1000), record=False
    )
    current, _, history = ctx.context.partition("Superseded, not current:")
    assert "DuckDB" in current and "journals" not in current
    assert LINKED[1]["content"].replace("[[", "").replace("]]", "") in history.replace(
        "[[", ""
    ).replace("]]", "")


def test_empty_recall_is_honest(studio: Studio, ids: dict[str, str]) -> None:
    found = studio.recall.retrieve(q("zyxwvut", "keyword", "graph", "temporal"))
    assert found.results == [] and found.recorded is False
    ctx = studio.recall.context(ContextQuery(query="zyxwvut"))
    assert (ctx.context, ctx.included, ctx.tokens_used) == ("", [], 0)


# -- memory strength ------------------------------------------------------------


def test_recall_bookkeeping_boosts_ranking_without_touching_note_records(
    studio: Studio,
) -> None:
    curate(
        studio,
        "t8",
        [
            item("concept", "Ledger alpha", "Ledger notes for the alpha team."),
            item("concept", "Ledger beta", "Ledger notes for the beta team."),
        ],
        NOW - timedelta(days=1),
    )
    records = [n.model_dump_json() for n in studio.stock.store.all(CompiledNote)]
    before = studio.recall.retrieve(q("ledger"), record=False)
    assert keys(before)[:2] == ["ledger-alpha", "ledger-beta"]
    assert [h.strength for h in before.results[:2]] == [None, None]
    assert before.results[0].score == before.results[1].score

    used = studio.recall.context(ContextQuery(query="beta", strategies=["keyword"]))
    assert used.recorded and used.included[0] == "concepts/ledger-beta.md"

    after = studio.recall.retrieve(q("ledger"), record=False)
    assert keys(after)[:2] == ["ledger-beta", "ledger-alpha"]
    beta, alpha = after.results[:2]
    assert beta.strength is not None and beta.strength > 0.99 and alpha.strength is None
    assert beta.score > alpha.score
    assert [n.model_dump_json() for n in studio.stock.store.all(CompiledNote)] == records


def test_only_assembled_notes_are_recorded(studio: Studio, ids: dict[str, str]) -> None:
    query = ContextQuery(query="Atlas", strategies=["keyword", "graph"], token_budget=4000)
    whole = studio.recall.context(query, record=False)
    first = whole.context[: whole.context.index("\n### ", len(HEADER) + 1)]
    query.token_budget = estimate_tokens(first) + 1  # room for the first entry only
    ctx = studio.recall.context(query)
    assert len(ctx.included) == 1 and len(ctx.results) > 1 and ctx.recorded
    after = studio.recall.retrieve(q("Atlas", "keyword", "graph"), record=False)
    strong = {h.path for h in after.results if h.strength is not None}
    assert strong == set(ctx.included)


# -- CLI and API ------------------------------------------------------------------


def test_retrieve_and_recall_are_cli_operations(
    studio: Studio,
    ids: dict[str, str],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, env=None: settings))
    assert cli.main(["retrieve", "Atlas Studio", "--strategy", "graph", "--top-k", "3"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["strategies"] == ["graph"] and found["recorded"] is True
    assert {h["provenance"]["note"] for h in found["results"]} >= {"sqlite"}
    assert cli.main(["recall", "Atlas", "--budget", "80", "--days-back", "3"]) == 0
    ctx = json.loads(capsys.readouterr().out)
    assert ctx["token_budget"] == 80 and ctx["tokens_used"] <= 80
    assert ctx["context"].startswith("## Wiki Context")
    assert cli.main(["recall", "Atlas", "--budget", "5"]) == 1
    assert "token_budget" in capsys.readouterr().err
    with pytest.raises(SystemExit) as refused:  # argparse refuses an unknown strategy
        cli.main(["retrieve", "x", "--strategy", "semantic"])
    assert refused.value.code == 2


def test_retrieve_and_recall_are_same_origin_api_operations(
    studio: Studio, ids: dict[str, str]
) -> None:
    client = TestClient(create_app(studio))
    found = client.post("/api/retrieve", json={"query": "marmot", "strategies": ["temporal"]})
    assert found.status_code == 200
    assert found.json()["results"][0]["provenance"]["captures"] == [ids["t4"]]
    ctx = client.post("/api/recall", json={"query": "Atlas", "token_budget": 120})
    assert ctx.status_code == 200 and ctx.json()["tokens_used"] <= 120
    bad = client.post("/api/recall", json={"query": "Atlas", "token_budget": 1})
    assert bad.status_code == 422
    refused = client.post(
        "/api/recall", json={"query": "Atlas"}, headers={"origin": "https://evil.example"}
    )
    assert refused.status_code == 403


# -- browser diagnostics ----------------------------------------------------------


def test_recall_diagnostics_page_shows_the_bounded_context(
    studio: Studio, ids: dict[str, str]
) -> None:
    client = TestClient(create_app(studio))
    params: dict[str, Any] = {"q": "Atlas", "strategy": ["keyword", "graph"], "budget": "300"}
    ja = client.get("/recall", params=params).text
    assert '<html lang="ja">' in ja and "想起の診断" in ja
    assert 'href="/notes/atlas-studio"' in ja and 'href="/notes/sqlite"' in ja
    assert "keyword" in ja and "graph" in ja
    ctx = studio.recall.context(
        ContextQuery(query="Atlas", strategies=["keyword", "graph"], token_budget=300),
        record=False,
    )
    assert ctx.included
    client.cookies.set(LOCALE_COOKIE, "en")
    en = client.get("/recall", params=params).text
    assert "Recall diagnostics" in en and "想起" not in en
    assert f'<pre class="recall-context">{escape(ctx.context)}</pre>' in en
    assert f"{ctx.tokens_used} of 300 tokens" in en
    # Diagnostics never record recall.
    assert all(h.strength is None for h in studio.recall.retrieve(q("Atlas"), record=False).results)


def test_recall_diagnostics_page_is_honest_when_nothing_is_found(
    studio: Studio, ids: dict[str, str]
) -> None:
    client = TestClient(create_app(studio))
    client.cookies.set(LOCALE_COOKIE, "en")
    page = client.get("/recall", params={"q": "zyxwvut"}).text
    assert "Nothing was recalled" in page and "recall-context" not in page
    blank = client.get("/recall").text
    assert 'name="q"' in blank and "Nothing was recalled" not in blank
    assert client.get("/recall", params={"q": "x", "top_k": "0"}).status_code == 422


def test_home_search_still_works_beside_recall(studio: Studio, ids: dict[str, str]) -> None:
    client = TestClient(create_app(studio))
    assert client.get("/search", params={"q": "Atlas"}).status_code == 200
    home = client.get("/").text
    assert 'action="/search"' in home and 'href="/recall"' in home


def test_home_search_never_records_agent_recall(studio: Studio, ids: dict[str, str]) -> None:
    studio.stock.search("Atlas")
    found = studio.recall.retrieve(q("Atlas", "keyword", "temporal"), record=False)
    assert found.results and all(h.strength is None for h in found.results)
