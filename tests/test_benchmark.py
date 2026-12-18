"""The synthetic baseline benchmark: Wiki recall disabled vs enabled, measured from the
assembled context against explicit expected claims, never from generated answers."""

import json
from pathlib import Path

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
