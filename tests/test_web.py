import json
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from llm_wiki_studio.config import Settings
from llm_wiki_studio.hermes_export import parse_export
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.web import create_app

FIXTURES = Path(__file__).parent / "fixtures"
FAKE = Path(__file__).parent / "fake_hermes.py"
TOPIC = "20260101_090000_abc12345"


@pytest.fixture
def argv_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "argv.json"
    monkeypatch.setenv("FAKE_HERMES_ARGV", str(path))
    monkeypatch.setenv("FAKE_HERMES_MODE", "ok")
    return path


@pytest.fixture
def studio(tmp_path: Path, argv_file: Path) -> Studio:
    settings = Settings(
        data_dir=tmp_path / "data",
        project="atlas",
        hermes_command=(sys.executable, str(FAKE)),
        hermes_home=tmp_path / "hermes-home",
        hermes_timeout=10,
        allowed_hosts=("testserver", "127.0.0.1", "localhost", "*.ts.net"),
    )
    studio = Studio(settings)
    studio.memory.ingest(parse_export(FIXTURES / "hermes_export.jsonl"))
    return studio


@pytest.fixture
def client(studio: Studio) -> TestClient:
    return TestClient(create_app(studio))


def sqlite_fact_id(client: TestClient) -> str:
    topic = client.get(f"/api/topics/{TOPIC}").json()
    return str(next(f["id"] for f in topic["facts"] if "SQLite" in f["statement"]))


def test_overview_renders_counts_map_sessions_and_tasks(client: TestClient) -> None:
    page = client.get("/")

    assert page.status_code == 200
    html = page.text
    assert 'id="overview"' in html and 'id="topic-map"' in html
    assert f'href="/topics/{TOPIC}"' in html
    assert "Atlas visual wiki" in html
    assert "20260102_101500_def67890" in html  # Hermes session list
    assert "Draft Atlas topic map" in html  # Kanban task
    assert 'name="question"' in html


def test_overview_shows_honest_empty_task_state(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_HERMES_MODE", "empty")

    html = client.get("/").text

    assert "No Kanban tasks" in html


def test_hermes_failure_degrades_panels_not_the_page(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_HERMES_MODE", "crash")

    page = client.get("/")

    assert page.status_code == 200
    assert "synthetic failure" in page.text
    assert f'href="/topics/{TOPIC}"' in page.text
    api = client.get("/api/tasks").json()
    assert api["items"] == [] and "synthetic failure" in api["error"]


def test_topic_page_is_diagram_first_with_evidence_links(client: TestClient) -> None:
    page = client.get(f"/topics/{TOPIC}")

    assert page.status_code == 200
    html = page.text
    for section in ("decision-flow", "timeline", "evidence", "transitions"):
        assert f'id="{section}"' in html
    assert (
        'href="https://discord.com/channels/600000000000000001/800000000000000001/900000000000000001"'
        in html
    )
    assert "<svg" in html
    assert 'action="/facts/' in html  # correction form


def test_unknown_topic_is_404(client: TestClient) -> None:
    assert client.get("/topics/nope").status_code == 404
    assert client.get("/api/topics/nope").status_code == 404


def test_question_form_invokes_hermes_with_wiki_context(
    client: TestClient, argv_file: Path
) -> None:
    response = client.post(
        "/ask", data={"question": "Where is <b>Atlas</b> memory stored?"}, follow_redirects=False
    )

    assert response.status_code == 303
    argv = json.loads(argv_file.read_text())["argv"]
    query = next(a for a in argv if a.startswith("--query="))
    assert "Store Atlas memory in SQLite tables" in query
    assert "Where is <b>Atlas</b> memory stored?" in query
    html = client.get("/").text
    assert "Synthetic answer." in html
    assert "&lt;b&gt;Atlas&lt;/b&gt;" in html  # escaped, never injected
    [question] = client.get("/api/questions").json()
    assert question["answer"] == "Synthetic answer."
    assert question["hermes_session_id"] == "local-synthetic-1"
    assert question["context_fact_ids"]


def test_question_failure_is_persisted_and_shown(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_HERMES_MODE", "error")

    response = client.post("/api/questions", json={"question": "Will this fail?"})

    assert response.status_code == 502
    assert "Unsupported gateway CLI options" in response.json()["error"]
    assert "Unsupported gateway CLI options" in client.get("/").text


def test_question_validation(client: TestClient) -> None:
    assert client.post("/api/questions", json={"question": "   "}).status_code == 422
    assert client.post("/api/questions", json={"question": "x" * 2001}).status_code == 422


def test_correction_flow_shows_state_transition(client: TestClient) -> None:
    old_id = sqlite_fact_id(client)

    response = client.post(
        f"/facts/{old_id}/correct",
        data={"statement": "Store Atlas memory as JSON records.", "reason": "Owner changed plan"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith(f"/topics/{TOPIC}")
    history = client.get(f"/api/facts/{old_id}").json()
    assert [f["status"] for f in history["history"]] == ["superseded", "current"]
    html = client.get(f"/topics/{TOPIC}").text
    assert "Owner changed plan" in html
    assert "Store Atlas memory as JSON records." in html
    assert "superseded" in html
    search = client.get("/api/search", params={"q": "SQLite"}).json()
    assert search[0]["fact"]["statement"] == "Store Atlas memory as JSON records."
    assert search[0]["replaces"] == old_id
    assert search[1]["fact"]["status"] == "superseded"


def test_correcting_a_superseded_fact_is_rejected(client: TestClient) -> None:
    old_id = sqlite_fact_id(client)
    body = {"statement": "Store Atlas memory as JSON records.", "reason": "changed"}
    assert client.post(f"/api/facts/{old_id}/corrections", json=body).status_code == 201

    again = client.post(f"/api/facts/{old_id}/corrections", json=body)
    form = client.post(f"/facts/{old_id}/correct", data=body, follow_redirects=False)

    assert again.status_code == 409
    assert again.headers["content-type"].startswith("application/json")
    assert form.status_code == 409
    assert form.headers["content-type"].startswith("text/html")
    assert "already superseded" in form.text


def test_overview_api_contract(client: TestClient) -> None:
    data = client.get("/api/overview").json()

    assert data["project"] == "atlas"
    assert data["counts"] == {
        "topics": 1,
        "evidence": 7,
        "current_facts": 2,
        "superseded_facts": 0,
        "questions": 0,
    }
    assert data["topics"][0]["topic"]["id"] == TOPIC


def test_cross_origin_posts_are_rejected_before_hermes_runs(
    client: TestClient, argv_file: Path
) -> None:
    form = client.post(
        "/ask", data={"question": "run something"}, headers={"Origin": "https://evil.example"}
    )
    api = client.post(
        "/api/questions",
        json={"question": "run something"},
        headers={"Referer": "https://evil.example/page"},
    )

    assert form.status_code == 403
    assert api.status_code == 403
    assert not argv_file.exists()  # Hermes was never invoked


def test_only_the_studio_own_origin_may_write(client: TestClient) -> None:
    tailnet = "studio-host.example-tailnet.ts.net"
    allowed = [
        {"Origin": "http://testserver"},
        {"Origin": f"https://{tailnet}", "Host": tailnet},
        # Tailscale Serve may rewrite Host to the local listener and forward the public name.
        {"Origin": f"https://{tailnet}", "Host": "127.0.0.1", "X-Forwarded-Host": tailnet},
    ]
    for headers in allowed:
        response = client.post(
            "/ask", data={"question": "hello"}, headers=headers, follow_redirects=False
        )
        assert response.status_code == 303, headers
    # Another tailnet's (possibly public Funnel) *.ts.net page is a different origin.
    for origin in ("https://attacker.ts.net", "null", "http://testserver.evil.example"):
        response = client.post("/ask", data={"question": "x"}, headers={"Origin": origin})
        assert response.status_code == 403, origin


def test_unknown_host_header_is_rejected(client: TestClient) -> None:
    # Blocks DNS-rebinding reads of private memory through an attacker-controlled name.
    assert client.get("/api/overview", headers={"Host": "rebind.evil.example"}).status_code == 400


@pytest.mark.parametrize("path", ["/", f"/topics/{TOPIC}"])
def test_pages_are_mobile_safe(client: TestClient, path: str) -> None:
    html = client.get(path).text

    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in html
    for svg in re.findall(r"<svg[^>]*>", html):
        assert "viewBox" in svg
        assert not re.search(r'\swidth="\d', svg), svg
    assert "overflow-wrap: anywhere" in html
