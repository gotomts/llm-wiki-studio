"""The synthetic baseline benchmark: Wiki recall disabled vs enabled, measured from the
assembled context against explicit expected claims, never from generated answers."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from llm_wiki_studio import benchmark, cli
from llm_wiki_studio.benchmark import (
    BenchmarkResult,
    Expected,
    Question,
    evaluate,
    load_corpus,
    normalize,
)
from llm_wiki_studio.i18n import LOCALE_COOKIE
from llm_wiki_studio.recall import HEADER, HISTORY_MARK
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.web import create_app


@pytest.fixture(scope="module")
def result() -> BenchmarkResult:
    return benchmark.run()


def test_corpus_covers_the_baseline_and_questions_never_hold_their_answers() -> None:
    corpus, digest = load_corpus()
    assert len(digest) == 64
    types = {n.type for t in corpus.turns for n in t.notes}
    assert {"project", "entity", "decision"} <= types
    assert any(t.contradicts and t.correct for t in corpus.turns)  # an explicit correction
    assert any(t.contradicts and not t.correct for t in corpus.turns)  # an open conflict
    assert any("[[" in n.content for t in corpus.turns for n in t.notes)  # wikilinks
    assert any(t.notes == [] and not t.contradicts for t in corpus.turns)  # chronicle only
    for q in corpus.questions:
        for claim in [e.claim for e in q.expect] + q.stale:
            assert normalize(claim) not in normalize(q.query), q.id


def test_enabled_recall_improves_on_the_disabled_baseline(result: BenchmarkResult) -> None:
    off, on = result.runs["disabled"].metrics, result.runs["enabled"].metrics
    assert off.retrieval_coverage == 0.0 and off.entries == 0
    assert off.provenance_coverage is None  # nothing recalled, nothing to attribute
    assert on.retrieval_coverage == 1.0
    assert result.improvement["retrieval_coverage"] == 1.0
    assert on.entries > 0 and on.provenance_coverage == 1.0
    assert on.stale_exclusion == 1.0
    assert on.conflict_detection == 1.0 and off.conflict_detection == 0.0
    assert on.token_budget_compliance == 1.0
    assert all(c.passed for c in result.checks) and result.passed


def test_every_question_reports_what_its_context_held(result: BenchmarkResult) -> None:
    enabled = {q.id: q for q in result.runs["enabled"].questions}
    freeze = enabled["q02"]
    assert freeze.claims[0].covered and freeze.claims[0].note == "release-freeze-window"
    assert "7 April to 18 April 2025" in freeze.context
    assert "3 March to 14 March 2025" not in freeze.context
    assert enabled["q04"].conflicts_surfaced == ["deployment-region"]
    assert enabled["q07"].claims[0].covered  # a chronicle-only turn, found with its capture
    tight = enabled["q08"]
    assert tight.tokens_used <= tight.budget == 80
    for q in result.runs["disabled"].questions:
        assert q.context == "" and q.tokens_used == 0 and q.included == []


def test_results_are_reproducible_and_machine_readable(result: BenchmarkResult) -> None:
    again = benchmark.run()
    assert again.model_dump_json() == result.model_dump_json()
    data = json.loads(result.model_dump_json())
    assert data["format"] == "llm-wiki-studio-benchmark-result" and data["version"] == 1
    assert data["sha256"] == result.digest()


ENTRY = (
    "### Release freeze window\n"
    "Source: /notes/release-freeze-window · note release-freeze-window · captures {cap} "
    "· via keyword · revision {rev}\n"
    "{text}\n"
)


def test_the_evaluator_measures_the_context_not_a_flag() -> None:
    """Crafted contexts: a stale claim stated as current, a forged revision and a claim
    only under the superseded-history mark are each measured as such."""
    with benchmark.built() as (studio, captures):
        note = studio.lifecycle.note("release-freeze-window")
        assert note is not None
        question = Question(
            id="x",
            query="release freeze window",
            budget=1000,
            expect=[Expected.model_validate({"claim": "7 April to 18 April 2025", "from": "t09"})],
            stale=["3 March to 14 March 2025"],
            conflicts=["release-freeze-window"],
        )
        cap, rev = captures["t09"], note.current.id
        good = ENTRY.format(cap=cap, rev=rev, text="Runs from 7 April to 18 April 2025.")
        history = f"{HISTORY_MARK}\n- (2025-01-13 to 2025-02-20) Freeze: 3 March to 14 March 2025\n"
        measured = evaluate(studio, captures, question, HEADER + "\n" + good + history, [])
        assert measured.claims[0].covered and measured.stale[0].present is False
        assert measured.provenanced == measured.entries == 1
        assert measured.conflicts_surfaced == []  # expected but not returned: not detected

        stale = ENTRY.format(cap=cap, rev=rev, text="Runs from 3 March to 14 March 2025.")
        assert evaluate(studio, captures, question, HEADER + "\n" + stale, []).stale[0].present

        forged = ENTRY.format(cap=cap, rev="rev_forged", text="7 April to 18 April 2025")
        measured = evaluate(studio, captures, question, HEADER + "\n" + forged, [])
        assert measured.provenanced == 0 and not measured.claims[0].covered


def test_cli_api_and_browser_present_the_same_result(
    result: BenchmarkResult, studio: Studio, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "bench.json"
    assert cli.main(["benchmark", "--output", str(out)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == json.loads(out.read_text()) == json.loads(result.model_dump_json())

    client = TestClient(create_app(studio))
    assert client.get("/api/benchmark").json()["sha256"] == result.digest()
    for locale, phrase in (("ja", "ベンチマーク"), ("en", "Baseline benchmark")):
        client.cookies.set(LOCALE_COOKIE, locale)
        page = client.get("/benchmark").text
        assert phrase in page and result.digest() in page
        assert "release freeze window" in page  # corpus queries are shown as stored


def corpus_variant(tmp_path: Path, change: Any) -> Path:
    data = json.loads(benchmark.CORPUS.read_text(encoding="utf-8"))
    change({q["id"]: q for q in data["questions"]})
    path = tmp_path / "corpus.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_the_gate_is_absolute_and_machine_readable(result: BenchmarkResult) -> None:
    gates = {(c.run, c.metric): (c.required, c.actual, c.passed) for c in result.checks}
    assert gates[("enabled", "retrieval_coverage")] == (1.0, 1.0, True)
    assert gates[("disabled", "retrieval_coverage")] == (0.0, 0.0, True)
    assert gates[("enabled", "conflicts_unexpected")] == (0, 0, True)
    assert result.passed


def test_partial_coverage_fails_the_gate(tmp_path: Path) -> None:
    def add_unrecallable_claim(questions: dict[str, Any]) -> None:
        questions["q01"]["expect"].append({"claim": "a claim no turn ever stated", "from": "t01"})

    partial = benchmark.run(corpus_variant(tmp_path, add_unrecallable_claim))
    on = partial.runs["enabled"].metrics
    assert (on.covered, on.claims) == (8, 9) and on.retrieval_coverage < 1.0
    assert on.retrieval_coverage > partial.runs["disabled"].metrics.retrieval_coverage
    failed = [c for c in partial.checks if not c.passed]
    assert [(c.run, c.metric) for c in failed] == [("enabled", "retrieval_coverage")]
    assert not partial.passed


def test_an_unexpected_conflict_fails_the_gate(tmp_path: Path) -> None:
    def expect_no_conflict(questions: dict[str, Any]) -> None:
        questions["q01"]["conflicts"] = questions["q04"]["conflicts"] = []

    extra = benchmark.run(corpus_variant(tmp_path, expect_no_conflict))
    q04 = next(q for q in extra.runs["enabled"].questions if q.id == "q04")
    assert q04.conflicts_surfaced == q04.conflicts_unexpected == ["deployment-region"]
    assert q04.conflicts_missed == []
    on = extra.runs["enabled"].metrics
    assert on.conflicts_unexpected == 2 and on.conflict_precision == 0.0  # q01 and q04
    assert on.conflict_detection == 1.0  # nothing expected, nothing missed
    assert [c.metric for c in extra.checks if not c.passed] == ["conflicts_unexpected"]
    assert not extra.passed


def test_missed_and_unexpected_conflicts_are_recorded_per_question() -> None:
    with benchmark.built() as (studio, captures):
        question = Question(id="x", query="q", budget=100, conflicts=["deployment-region"])
        measured = evaluate(studio, captures, question, "", ["other-note", "other-note"])
    assert measured.conflicts_surfaced == ["other-note"]
    assert measured.conflicts_missed == ["deployment-region"]
    assert measured.conflicts_unexpected == ["other-note"]
