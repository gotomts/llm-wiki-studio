"""The compiled wiki lifecycle: chronological capture → bounded curation → compiled notes."""

import json
import shutil
from datetime import UTC, datetime

import pytest

from llm_wiki_studio.lifecycle import Lifecycle, TurnInput
from llm_wiki_studio.models import Capture
from llm_wiki_studio.studio import Studio
from tests.conftest import FakeHermes

AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

WAL_USER = "Why does the Studio store run SQLite in WAL mode instead of the default journal?"
WAL_ASSISTANT = (
    "Because the web server, its sync thread and the CLI all write at once; WAL lets "
    "readers continue while one writer commits."
)


def turn(
    turn_id: str,
    user: str = WAL_USER,
    assistant: str = WAL_ASSISTANT,
    occurred_at: datetime = AT,
    context: str = "primary",
) -> TurnInput:
    return TurnInput(
        source="hermes",
        session_id="20261201_090000_cap00001",
        turn_id=turn_id,
        user=user,
        assistant=assistant,
        occurred_at=occurred_at,
        context=context,
    )


def test_a_meaningful_turn_is_captured_with_its_provenance(studio: Studio) -> None:
    result = studio.lifecycle.capture(turn("t1"))
    assert result.status == "captured"
    capture = studio.lifecycle.capture_record(str(result.id))
    assert capture is not None
    assert (capture.user, capture.assistant) == (WAL_USER, WAL_ASSISTANT)
    assert capture.source.session_id == "20261201_090000_cap00001"
    assert capture.source.message_uid == "t1"
    assert capture.source.platform == "hermes"
    assert capture.source.timestamp == AT
    assert capture.curated_at is None


def test_repeated_capture_is_idempotent(studio: Studio) -> None:
    first = studio.lifecycle.capture(turn("t1"))
    again = studio.lifecycle.capture(turn("t1"))
    assert again.status == "duplicate" and again.id == first.id
    assert len(studio.lifecycle.captures()) == 1


def test_trivial_turns_are_excluded_by_the_capture_policy(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    cases = {
        "trivial": turn("t2", user="Thanks!", assistant="You're welcome."),
        "empty": turn("t3", user="   ", assistant=WAL_ASSISTANT),
        "non-primary": turn("t4", context="subagent"),
    }
    for reason, item in cases.items():
        result = lifecycle.capture(item)
        assert (result.status, result.reason) == ("excluded", reason)
    assert lifecycle.captures() == []


# -- curation ------------------------------------------------------------------


class FakeModel:
    """A deterministic stand-in for the curation model: replies by a marker in the prompt."""

    def __init__(self, replies: dict[str, list[dict[str, object]]]) -> None:
        self.replies = replies
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        for marker, items in self.replies.items():
            if marker in prompt:
                return json.dumps(items)
        return "[]"


def item(kind: str, name: str, content: str) -> dict[str, object]:
    return {"type": kind, "name": name, "content": content}


SQLITE_V1 = (
    "SQLite stores Studio records; it runs in WAL mode so [[Studio sync]] and the CLI write."
)
SQLITE_V2 = "SQLite stores Studio records in STRICT tables, still in WAL mode for [[Studio sync]]."
WAL_ITEMS = [
    item("entity", "SQLite", SQLITE_V1),
    item("concept", "Write-ahead logging", "A journal mode where commits append to a log first."),
    item(
        "comparison", "WAL vs rollback journal", "WAL lets readers continue; rollback blocks them."
    ),
    item("project", "Studio sync", "The background pass that imports Hermes Discord threads."),
    item("query", "Should the store be sharded?", "Open: whether one SQLite file is enough later."),
    item(
        "decision", "Keep one database file", "Studio keeps all records in a single database file."
    ),
    item("note", "Daily Chronicle: 2026-12-01", "An untyped daily summary is not a compiled note."),
    item("entity", "Too short", "tiny"),
]


def test_meaningful_turns_compile_into_the_five_note_types(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    cap = lifecycle.capture(turn("t1")).id
    model = FakeModel({"WAL mode": WAL_ITEMS})
    run = lifecycle.curate(model)
    assert (run.curated, run.failed, run.errors) == (1, 0, [])
    assert len(model.prompts) == 1 and WAL_USER in model.prompts[0]
    types = {n.id: n.current.type for n in lifecycle.notes()}
    assert types == {
        "sqlite": "entity",
        "write-ahead-logging": "concept",
        "keep-one-database-file": "concept",
        "wal-vs-rollback-journal": "comparison",
        "studio-sync": "project",
        "should-the-store-be-sharded": "query",
    }
    for note in lifecycle.notes():
        assert note.current.capture_ids == [cap]  # every compiled claim reaches its turn
    capture = lifecycle.capture_record(str(cap))
    assert capture is not None and capture.curated_at is not None
    assert sorted(capture.note_ids) == sorted(types)


def test_repeated_capture_and_curation_do_not_duplicate_records(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    lifecycle.capture(turn("t1"))
    model = FakeModel({"WAL mode": WAL_ITEMS})
    lifecycle.curate(model)
    before = lifecycle.notes()
    lifecycle.capture(turn("t1"))
    again = lifecycle.curate(model)
    assert (again.curated, len(model.prompts)) == (0, 1)  # nothing new to curate
    assert lifecycle.notes() == before


STRICT_USER = "Correction: the Studio store now uses STRICT tables in SQLite, still WAL mode."
STRICT_ASSISTANT = "Noted. STRICT tables reject values of the wrong type, so bad rows fail early."
LATER = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


def test_a_correction_supersedes_and_keeps_history_and_provenance(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    first = lifecycle.capture(turn("t1")).id
    lifecycle.curate(FakeModel({"WAL mode instead": WAL_ITEMS}))
    second = lifecycle.capture(
        turn("t2", user=STRICT_USER, assistant=STRICT_ASSISTANT, occurred_at=LATER)
    ).id
    lifecycle.curate(FakeModel({"STRICT tables": [item("entity", "sqlite", SQLITE_V2)]}))
    note = lifecycle.note("sqlite")
    assert note is not None
    assert (note.current.content, note.current.capture_ids) == (SQLITE_V2, [second])
    [old] = note.history
    assert (old.content, old.capture_ids, old.valid_to) == (SQLITE_V1, [first], LATER)
    assert note.current.name == "sqlite" and note.aliases == ["SQLite"]
    assert note.created_at < note.updated_at

    # The same statement again only adds lineage: no new revision, no new note.
    third = lifecycle.capture(
        turn("t3", user=STRICT_USER + " Again.", assistant=STRICT_ASSISTANT, occurred_at=LATER)
    ).id
    lifecycle.curate(FakeModel({"STRICT tables": [item("entity", "sqlite", SQLITE_V2)]}))
    note = lifecycle.note("sqlite")
    assert note is not None and len(note.revisions) == 2
    assert note.current.capture_ids == [second, third]
    assert len(lifecycle.notes()) == 6


def test_explicit_wikilinks_are_kept_as_outbound_links(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    lifecycle.capture(turn("t1"))
    linked = "Readers continue while [[Write-ahead logging|WAL]] appends; see [[Studio sync#runs]]."
    lifecycle.curate(FakeModel({"WAL mode": [item("concept", "Concurrent readers", linked)]}))
    note = lifecycle.note("concurrent-readers")
    assert note is not None
    assert note.current.links == ["Write-ahead logging", "Studio sync"]


def test_a_failed_model_call_files_nothing_and_is_retried(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    cap = lifecycle.capture(turn("t1")).id

    def broken(prompt: str) -> str:
        raise RuntimeError("model unavailable")

    run = lifecycle.curate(broken)
    assert (run.curated, run.failed) == (0, 1)
    assert "model unavailable" in run.errors[0]
    capture = lifecycle.capture_record(str(cap))
    assert capture is not None and capture.curated_at is None
    assert capture.curation_error == "model unavailable"
    assert lifecycle.notes() == []  # the engine's regex fallback is never filed
    assert lifecycle.curate(FakeModel({"WAL mode": WAL_ITEMS})).curated == 1
    capture = lifecycle.capture_record(str(cap))
    assert capture is not None and capture.curation_error is None


def test_untrusted_model_output_is_bounded(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    lifecycle.capture(turn("t1"))
    flood = [item("concept", f"Idea {n} " + "長" * 300, "y" * 1000) for n in range(16)]
    lifecycle.curate(FakeModel({"WAL mode": flood}))
    notes = lifecycle.notes()
    assert len(notes) == 12
    assert all(len(n.current.name) <= 120 and len(n.current.content) <= 1500 for n in notes)
    assert all(not n.current.links for n in notes)


def test_an_engine_failure_is_recorded_not_raised(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    unwritable = "### Project: " + "z" * 300 + "\nA project name too long for any file system."
    cap = lifecycle.capture(turn("t1", assistant=WAL_ASSISTANT + "\n" + unwritable)).id
    run = lifecycle.curate(None)
    assert (run.curated, run.failed) == (0, 1)
    capture = lifecycle.capture_record(str(cap))
    assert capture is not None and capture.curated_at is None and capture.curation_error


def test_without_a_model_only_explicit_engine_markers_are_filed(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    marked = "Recorded.\n\n### Project: Atlas rollout\nShip the Atlas stock to the team in January."
    lifecycle.capture(turn("t1", assistant=WAL_ASSISTANT + "\n" + marked))
    assert lifecycle.curate(None).curated == 1
    assert [(n.id, n.current.type) for n in lifecycle.notes()] == [("atlas-rollout", "project")]


# -- the derived vault ---------------------------------------------------------


def vault_files(studio: Studio) -> dict[str, str]:
    root = studio.stock.wiki.vault_path
    return {
        str(p.relative_to(root)): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*.md"))
        if ".llmwiki" not in p.parts
    }


def compiled(studio: Studio) -> Studio:
    lifecycle = studio.lifecycle
    lifecycle.capture(turn("t1"))
    lifecycle.curate(FakeModel({"WAL mode instead": WAL_ITEMS}))
    lifecycle.capture(turn("t2", user=STRICT_USER, assistant=STRICT_ASSISTANT, occurred_at=LATER))
    lifecycle.curate(FakeModel({"STRICT tables": [item("project", "sqlite", SQLITE_V2)]}))
    return studio


def test_the_vault_projects_the_chronicle_and_compiled_notes(studio: Studio) -> None:
    files = vault_files(compiled(studio))
    day = files["chronicle/daily/2026-12-01.md"]
    assert day.startswith("# Daily Chronicle: 2026-12-01")
    assert WAL_USER in day and WAL_ASSISTANT in day and "20261201_090000_cap00001" in day
    assert STRICT_USER in files["chronicle/daily/2026-12-02.md"]
    sqlite = files["projects/sqlite.md"]  # the correction moved it from entities/
    assert "entities/sqlite.md" not in files
    assert 'aliases:\n  - "sqlite"\n  - "SQLite"\n' in sqlite  # a list form commas cannot split
    # A current link names its canonical note; history keeps its text but is no longer a link.
    current = SQLITE_V2.replace("[[Studio sync]]", "[[studio-sync|Studio sync]]")
    assert "## For future assistant\n" + current in sqlite
    assert SQLITE_V1.replace("[[", "[\\[") in sqlite  # history stays visible in the projection
    assert "queries/should-the-store-be-sharded.md" in files
    assert "comparisons/wal-vs-rollback-journal.md" in files


def test_the_vault_can_be_deleted_and_rebuilt_from_records(
    studio: Studio, fake_hermes: FakeHermes
) -> None:
    studio.stock.wiki.init()  # as `llm-wiki-studio init` does
    studio.sync()  # topics and evidence are projected too
    before = vault_files(compiled(studio))
    assert any(name.startswith("concepts/topic.") for name in before)
    shutil.rmtree(studio.stock.wiki.vault_path)
    studio.rebuild_vault()
    assert vault_files(studio) == before


# -- review fixes: the bounded curator reply -------------------------------------

MARKED = WAL_ASSISTANT + "\n### Project: Injected rollout\nA marker typed into the raw turn text."


class RawModel:
    """Replies with one fixed raw string, whatever the prompt."""

    def __init__(self, reply: str) -> None:
        self.reply = reply

    def __call__(self, prompt: str) -> str:
        return self.reply


def test_a_valid_empty_reply_files_nothing_not_even_raw_markers(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    cap = lifecycle.capture(turn("t1", assistant=MARKED)).id
    run = lifecycle.curate(RawModel("[]"))
    assert (run.curated, run.failed) == (1, 0)
    assert lifecycle.notes() == []  # the engine's regex fallback is discarded
    capture = lifecycle.capture_record(str(cap))
    assert capture is not None and capture.curated_at is not None and capture.note_ids == []


def test_an_unparseable_reply_is_a_curation_error(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    cap = lifecycle.capture(turn("t1", assistant=MARKED)).id
    for reply in ('[{"type": "entity", "name": "SQLite", "cont', "I found nothing useful."):
        run = lifecycle.curate(RawModel(reply))
        assert (run.curated, run.failed) == (0, 1), reply
        capture = lifecycle.capture_record(str(cap))
        assert capture is not None and capture.curated_at is None and capture.curation_error
    assert lifecycle.notes() == []


def test_fenced_and_wrapped_replies_are_bounded_like_bare_arrays(studio: Studio) -> None:
    flood = [item("concept", f"Idea {n} " + "長" * 300, "y" * 4000) for n in range(16)]
    for n, reply in enumerate(
        ["```json\n" + json.dumps(flood) + "\n```", json.dumps({"items": flood})]
    ):
        lifecycle = studio.lifecycle
        lifecycle.capture(turn(f"t{n}", user=f"{WAL_USER} ({n})"))
        run = lifecycle.curate(RawModel(reply))
        assert (run.curated, run.failed) == (1, 0), reply[:20]
    notes = studio.lifecycle.notes()
    assert len(notes) == 12  # the same 12 names, compiled from both replies
    assert all(len(n.current.name.encode()) <= 200 for n in notes)
    assert all(len(n.current.content) <= 1500 for n in notes)


# -- review fixes: concurrent and out-of-order reconciliation --------------------


def test_a_capture_curated_meanwhile_by_another_caller_is_not_reconciled_twice(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two callers pick the same pending capture; the second finishes first."""
    lifecycle = studio.lifecycle
    lifecycle.capture(turn("t1"))
    replies = iter([SQLITE_V1, SQLITE_V2])  # the model answers differently each time

    def varying(prompt: str) -> str:
        return json.dumps([item("entity", "SQLite", next(replies))])

    extract = Lifecycle._extract
    nested = {"done": False}

    def racing(self: Lifecycle, capture: Capture, generate: object) -> object:
        found = extract(self, capture, generate)  # type: ignore[arg-type]
        if not nested["done"]:  # the other caller curates the same capture now
            nested["done"] = True
            assert lifecycle.curate(varying).curated == 1
        return found

    monkeypatch.setattr(Lifecycle, "_extract", racing)
    run = lifecycle.curate(varying)
    assert run.curated == 0  # the stale caller filed nothing
    note = lifecycle.note("sqlite")
    assert note is not None
    assert [r.content for r in note.revisions] == [SQLITE_V2]
    assert len({r.id for r in note.revisions}) == len(note.revisions)
    assert all(r.valid_to is None or r.valid_to > r.valid_from for r in note.revisions)


def test_curation_order_does_not_decide_which_revision_is_current(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    days = {n: datetime(2026, 12, n, 9, 0, tzinfo=UTC) for n in (1, 2, 3)}
    for n in (3, 1, 2):  # the newest statement is curated first, the middle one last
        lifecycle.capture(turn(f"t{n}", user=f"{WAL_USER} (day {n})", occurred_at=days[n]))
        content = f"SQLite statement as of day {n}, kept for the knowledge stock."
        lifecycle.curate(FakeModel({f"(day {n})": [item("entity", "SQLite", content)]}))
    note = lifecycle.note("sqlite")
    assert note is not None
    assert note.current.valid_from == days[3] and "day 3" in note.current.content
    assert [(r.valid_from, r.valid_to) for r in note.revisions] == [
        (days[1], days[2]),
        (days[2], days[3]),
        (days[3], None),
    ]
    assert all(r.valid_to is None or r.valid_to >= r.valid_from for r in note.revisions)


# -- review fixes: batch selection and limits -------------------------------------


def test_failed_captures_cannot_starve_never_attempted_ones(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    old = [
        lifecycle.capture(turn(f"old{n}", user=f"{WAL_USER} (old {n})", occurred_at=AT)).id
        for n in (1, 2)
    ]

    def flaky(prompt: str) -> str:
        if "(old " in prompt:
            raise RuntimeError("model unavailable")
        return json.dumps([item("entity", "SQLite", SQLITE_V1)])

    assert lifecycle.curate(flaky, limit=2).failed == 2
    new = lifecycle.capture(turn("new", user=f"{WAL_USER} (new)", occurred_at=LATER)).id
    run = lifecycle.curate(flaky, limit=2)
    assert run.curated == 1  # the newer, never-attempted capture is selected first
    capture = lifecycle.capture_record(str(new))
    assert capture is not None and capture.curated_at is not None
    for cid in old:  # failed captures stay pending, visibly, and are retried later
        failed = lifecycle.capture_record(str(cid))
        assert failed is not None and failed.curated_at is None
        assert failed.curation_error == "model unavailable" and failed.attempted_at is not None
    assert lifecycle.curate(FakeModel({"(old": WAL_ITEMS}), limit=2).curated == 2


def test_failed_captures_are_retried_least_recently_attempted_first(studio: Studio) -> None:
    lifecycle = studio.lifecycle
    for n in (1, 2, 3):
        lifecycle.capture(turn(f"t{n}", user=f"{WAL_USER} ({n})"))
    seen: list[str] = []

    def broken(prompt: str) -> str:
        seen.append(next(n for n in "123" if f"({n})" in prompt))
        raise RuntimeError("model unavailable")

    for _ in range(3):
        lifecycle.curate(broken, limit=1)
    assert sorted(seen) == ["1", "2", "3"]  # each failed capture got its turn


@pytest.mark.parametrize("limit", [0, -1, 21])
def test_curate_refuses_limits_outside_one_to_the_batch_size(studio: Studio, limit: int) -> None:
    studio.lifecycle.capture(turn("t1"))
    with pytest.raises(ValueError, match="limit"):
        studio.lifecycle.curate(FakeModel({}), limit=limit)
    assert studio.lifecycle.captures()[0].attempted_at is None  # nothing was attempted
