import json
import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from llm_wiki_studio.artifacts import ArtifactInput
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.web import create_app
from tests.conftest import CURATION, FakeHermes, with_settings
from tests.synthetic import ATLAS_THREAD

TOPIC = f"discord-{ATLAS_THREAD}"
V1 = b"<!DOCTYPE html><html><body><svg><text>Atlas map v1</text></svg></body></html>"
V2 = b"<!DOCTYPE html><html><body><svg><text>Atlas map v2</text></svg></body></html>"
EVIDENCE_ONLY = "marmalade-ledger"  # appears in the raw conversation, never in the curation


@pytest.fixture
def client(studio: Studio, fake_hermes: FakeHermes) -> TestClient:
    studio.sync()
    for html in (V1, V2):
        studio.stock.artifacts.register(
            ArtifactInput(
                key="atlas-architecture",
                title="Atlas architecture diagram",
                description="Visual map of the stock pipeline",
                html=html,
                topic_ids=[TOPIC],
                source_type="hermes",
            )
        )
    return TestClient(create_app(studio))


def test_home_is_stock_first(client: TestClient) -> None:
    page = client.get("/").text
    assert CURATION["title"] in page
    assert "Atlas architecture diagram" in page
    assert 'action="/search"' in page
    for absent in (EVIDENCE_ONLY, "Ask Hermes", "Kanban", "20260101_090000_abc12345", "Evidence"):
        assert absent not in page


def test_topic_page_answers_what_is_known_and_where_it_came_from(client: TestClient) -> None:
    page = client.get(f"/topics/{TOPIC}").text
    assert CURATION["summary"] in page
    assert "Artifacts are versioned and never overwritten." in page
    assert '/artifacts/atlas-architecture"' in page
    assert "Version 2" in page
    assert f"https://discord.com/channels/600000000000000001/{ATLAS_THREAD}" in page
    assert EVIDENCE_ONLY not in page  # the transcript stays behind the sources page
    sources = client.get(f"/topics/{TOPIC}/sources").text
    assert EVIDENCE_ONLY in sources
    assert "/900000000000000002" in sources  # per-message Discord jump link


def test_search_combines_topics_and_artifacts(client: TestClient) -> None:
    page = client.get("/search", params={"q": "diagram"}).text
    assert "/artifacts/atlas-architecture" in page
    page = client.get("/search", params={"q": EVIDENCE_ONLY}).text
    assert f"/topics/{TOPIC}" in page
    assert "/artifacts/atlas-architecture" in page  # the topic hit shows its artifacts
    assert EVIDENCE_ONLY in page  # the query echo only
    assert "No matches" in client.get("/search", params={"q": "zzzqqq"}).text


def test_artifact_library_and_detail(client: TestClient) -> None:
    library = client.get("/artifacts").text
    assert "Atlas architecture diagram" in library
    page = client.get("/artifacts/atlas-architecture").text
    frame = re.search(r"<iframe[^>]*class=\"artifact-frame\"[^>]*>", page)
    assert frame is not None
    assert 'src="/artifacts/atlas-architecture/versions/2/content"' in frame.group(0)
    assert "allow-same-origin" not in frame.group(0)
    assert 'sandbox="' in frame.group(0)
    assert "/versions/1/content" in page and "/versions/2/content" in page
    assert f"/topics/{TOPIC}" in page
    old = client.get("/artifacts/atlas-artifacts/does-not-exist")
    assert old.status_code == 404


def test_previous_versions_stay_viewable(client: TestClient) -> None:
    page = client.get("/artifacts/atlas-architecture", params={"version": 1}).text
    assert 'src="/artifacts/atlas-architecture/versions/1/content"' in page
    assert "Version 2 is current" in page
    assert client.get("/artifacts/atlas-architecture/versions/1/content").content == V1
    assert client.get("/artifacts/atlas-architecture/versions/9/content").status_code == 404
    assert client.get("/artifacts/atlas-architecture", params={"version": 9}).status_code == 404


def test_artifact_content_is_sandboxed(client: TestClient) -> None:
    response = client.get("/artifacts/atlas-architecture/versions/2/content")
    assert response.content == V2
    assert response.headers["content-type"].startswith("text/html")
    csp = response.headers["content-security-policy"]
    assert "sandbox allow-scripts" in csp and "allow-same-origin" not in csp
    assert "connect-src 'none'" in csp
    assert "frame-ancestors 'self'" in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"


def test_studio_pages_carry_a_strict_policy(client: TestClient) -> None:
    csp = client.get("/").headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp and "script-src 'none'" in csp


def test_api_registers_versions_idempotently(client: TestClient) -> None:
    body = {"key": "atlas-flow", "title": "Atlas flow", "html": "<!DOCTYPE html><p>one</p>"}
    created = client.post("/api/artifacts", json={**body, "topic_ids": [TOPIC]})
    assert created.status_code == 201
    assert created.json()["status"] == "created"
    assert created.json()["url"] == "http://studio.example.ts.net:8765/artifacts/atlas-flow"
    same = client.post("/api/artifacts", json=body)
    assert (same.status_code, same.json()["status"]) == (200, "unchanged")
    changed = client.post("/api/artifacts", json={**body, "html": "<!DOCTYPE html><p>two</p>"})
    assert changed.json()["version"]["version"] == 2
    detail = client.get("/api/artifacts/atlas-flow").json()
    assert detail["artifact"]["current_version"] == 2
    assert [v["version"] for v in detail["versions"]] == [1, 2]


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"key": "../x", "title": "t", "html": "<!DOCTYPE html>"}, 422),
        ({"key": "ok", "title": "t", "html": "not html"}, 422),
        ({"key": "ok", "title": "t", "html": "<!DOCTYPE html>" + "x" * 11_000_000}, 413),
    ],
)
def test_api_refuses_unsafe_registrations(
    client: TestClient, body: dict[str, str], status: int
) -> None:
    assert client.post("/api/artifacts", json=body).status_code == status


def test_api_caps_chunked_uploads_without_content_length(studio: Studio) -> None:
    small = TestClient(create_app(with_settings(studio, max_artifact_bytes=1000)))

    def chunks() -> Iterator[bytes]:  # never valid JSON: only the streaming cap answers 413
        for _ in range(64):
            yield b"x" * 8192

    response = small.post("/api/artifacts", content=chunks())
    assert response.status_code == 413


def test_cross_origin_writes_and_unknown_hosts_are_refused(client: TestClient) -> None:
    body = json.dumps({"key": "evil", "title": "t", "html": "<!DOCTYPE html>"})
    for origin in ("https://evil.example", "null"):
        refused = client.post(
            "/api/artifacts",
            content=body,
            headers={"origin": origin, "content-type": "application/json"},
        )
        assert refused.status_code == 403
    assert client.get("/", headers={"host": "attacker.example"}).status_code == 400


def test_sync_status_is_secondary(client: TestClient) -> None:
    home = client.get("/").text
    assert 'href="/status"' in home
    status = client.get("/status").text
    assert "Last sync" in status and "1 matched" in status
    assert client.get("/api/status").json()["matched"] == 1


def test_topic_and_search_api(client: TestClient) -> None:
    topic = client.get(f"/api/topics/{TOPIC}").json()
    assert topic["topic"]["title"] == CURATION["title"]
    assert [a["id"] for a in topic["artifacts"]] == ["atlas-architecture"]
    hits = client.get("/api/search", params={"q": "diagram"}).json()
    assert {h["kind"] for h in hits} >= {"artifact"}
    assert client.get("/api/topics/nope").status_code == 404


def test_tampered_artifact_content_is_not_served(client: TestClient, studio: Studio) -> None:
    stored = studio.settings.data_dir / "artifacts" / "atlas-architecture" / "v2.html"
    stored.write_bytes(V2.replace(b"v2", b"XX"))
    response = client.get("/artifacts/atlas-architecture/versions/2/content")
    assert response.status_code == 500
    assert b"XX" not in response.content
    assert client.get("/artifacts/atlas-architecture/versions/1/content").content == V1


@pytest.mark.parametrize("value", ["?1", "TRUE", "1"])
def test_tailscale_funnel_requests_are_refused(client: TestClient, value: str) -> None:
    tailnet = {"host": "studio.example.ts.net"}
    assert client.get("/", headers=tailnet).status_code == 200  # tailnet access stays
    funnel = {**tailnet, "tailscale-funnel-request": value}
    assert client.get("/", headers=funnel).status_code == 403
    refused = client.post(
        "/api/artifacts",
        json={"key": "via-funnel", "title": "t", "html": "<!DOCTYPE html>"},
        headers={"Tailscale-Funnel-Request": value, "host": "studio.example.ts.net"},
    )
    assert refused.status_code == 403
    assert client.get("/api/artifacts/via-funnel", headers=tailnet).status_code == 404
