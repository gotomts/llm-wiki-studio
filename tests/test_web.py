import json
import re
from collections.abc import Iterator
from datetime import timedelta
from html import unescape

import pytest
from fastapi.testclient import TestClient

from llm_wiki_studio.artifacts import ArtifactInput
from llm_wiki_studio.i18n import LOCALE_COOKIE
from llm_wiki_studio.models import KnowledgeItem, KnowledgeKind, Topic
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.topic_map import source_anchor
from llm_wiki_studio.web import create_app
from tests.conftest import CURATION, FakeHermes, with_settings
from tests.synthetic import ATLAS_THREAD, OTHER_THREAD, atlas_messages, session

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


def english(client: TestClient) -> TestClient:
    client.cookies.set(LOCALE_COOKIE, "en")
    return client


def test_home_is_stock_first(client: TestClient) -> None:
    page = client.get("/").text
    assert CURATION["title"] in page
    assert "Atlas architecture diagram" in page
    assert 'action="/search"' in page
    for absent in (EVIDENCE_ONLY, "Ask Hermes", "Kanban", "20260101_090000_abc12345", "Evidence"):
        assert absent not in page


def test_topic_page_answers_what_is_known_and_where_it_came_from(client: TestClient) -> None:
    page = english(client).get(f"/topics/{TOPIC}").text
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
    assert "No matches" in english(client).get("/search", params={"q": "zzzqqq"}).text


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
    page = english(client).get("/artifacts/atlas-architecture", params={"version": 1}).text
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
    status = english(client).get("/status").text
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


# -- Japanese / English shell ------------------------------------------------

PAGES = (
    "/",
    "/topics",
    f"/topics/{TOPIC}",
    f"/topics/{TOPIC}/sources",
    "/artifacts",
    "/artifacts/atlas-architecture",
    "/search?q=diagram",
    "/status",
    "/no-such-page",
)
NAV = ('class="brand" href="/">LLM Wiki Studio</a>', ">Topics</a>", ">Artifacts</a>")
# One shell phrase per page and locale; stored content never appears in this table.
SHELL = {
    "/": ("最近の更新", "Recently updated"),
    "/topics": ("ナレッジマップ", "Knowledge map"),
    f"/topics/{TOPIC}": ("決定事項", "Decided"),
    f"/topics/{TOPIC}/sources": ("元のメッセージ", "Source messages"),
    "/artifacts": ("現在のバージョンで開きます", "Each opens at its current version"),
    "/artifacts/atlas-architecture": ("バージョン履歴", "Versions"),
    "/search?q=diagram": ("の検索結果", "Results for"),
    "/status": ("前回の同期", "Last sync"),
    "/no-such-page": ("見つかりません", "Not found"),
}


def test_japanese_is_the_default_shell(client: TestClient) -> None:
    for path, (ja, en) in SHELL.items():
        page = client.get(path).text
        assert '<html lang="ja">' in page
        assert ja in page, path
        assert en not in page, path


def test_every_page_offers_the_language_switch_and_keeps_english_nav(client: TestClient) -> None:
    for path in PAGES:
        for locale in ("ja", "en"):
            client.cookies.set(LOCALE_COOKIE, locale)
            page = client.get(path).text
            assert 'href="/locale/ja?next=' in page and 'href="/locale/en?next=' in page, path
            assert all(label in page for label in NAV), path


def test_switching_language_persists_across_pages(client: TestClient) -> None:
    switched = client.get("/locale/en", params={"next": f"/topics/{TOPIC}"}, follow_redirects=False)
    assert switched.status_code == 303
    assert switched.headers["location"] == f"/topics/{TOPIC}"
    cookie = switched.headers["set-cookie"].lower()
    assert f"{LOCALE_COOKIE}=en" in cookie
    assert "httponly" in cookie and "samesite=lax" in cookie and "max-age=" in cookie
    for path, (ja, en) in SHELL.items():
        page = client.get(path).text  # the cookie, not a query parameter, carries the choice
        assert '<html lang="en">' in page and en in page and ja not in page, path
    back = client.get("/locale/ja", params={"next": "/search?q=atlas"}, follow_redirects=False)
    assert back.headers["location"] == "/search?q=atlas"
    assert '<html lang="ja">' in client.get("/").text


def test_switch_links_return_to_the_current_page(client: TestClient) -> None:
    page = client.get("/search", params={"q": "a&b"}).text
    assert 'href="/locale/en?next=/search%3Fq%3Da%2526b"' in page


@pytest.mark.parametrize(
    "target",
    ["https://evil.example/", "//evil.example/x", "/\\evil.example", "javascript:alert(1)", ""],
)
def test_switch_never_redirects_off_site(client: TestClient, target: str) -> None:
    switched = client.get("/locale/en", params={"next": target}, follow_redirects=False)
    assert switched.headers["location"] == "/"


def test_unknown_locales_are_refused_or_ignored(client: TestClient) -> None:
    refused = client.get("/locale/fr", follow_redirects=False)
    assert refused.status_code == 404
    assert "set-cookie" not in refused.headers
    for bogus in ("fr", "EN", "ja-JP", "x" * 200):
        client.cookies.set(LOCALE_COOKIE, bogus)
        assert '<html lang="ja">' in client.get("/topics").text


def test_stored_content_is_never_translated(client: TestClient) -> None:
    stored = (
        CURATION["title"],
        CURATION["summary"],
        "Artifacts are versioned and never overwritten.",
        "Atlas architecture diagram",
        "Visual map of the stock pipeline",
    )
    for locale in ("ja", "en"):
        client.cookies.set(LOCALE_COOKIE, locale)
        topic = client.get(f"/topics/{TOPIC}").text
        assert all(text in topic for text in stored[:4])
        assert stored[4] in client.get("/artifacts/atlas-architecture").text
        assert EVIDENCE_ONLY in client.get(f"/topics/{TOPIC}/sources").text
        content = client.get("/artifacts/atlas-architecture/versions/2/content")
        assert content.content == V2


def test_dates_follow_the_locale(client: TestClient) -> None:
    ja = client.get("/").text
    assert re.search(r"\d{4}年\d{1,2}月\d{1,2}日", ja)
    status = client.get("/status").text
    assert re.search(r"\d{4}年\d{1,2}月\d{1,2}日 \d{2}:\d{2} UTC", status)
    en = english(client).get("/").text
    assert re.search(r">\d{1,2} [A-Z][a-z]{2} \d{4}<", en)
    assert "年" not in en


# -- Knowledge map on the Topics surface -------------------------------------


def svg(page: str) -> str:
    found = re.search(r"<svg[^>]*knowledge-map.*?</svg>", page, re.S)
    assert found is not None
    return found.group(0)


def test_topics_page_maps_a_single_topic_and_its_artifact(client: TestClient) -> None:
    page = client.get("/topics").text
    drawing = svg(page)
    assert f'href="/topics/{TOPIC}"' in drawing
    assert 'href="/artifacts/atlas-architecture"' in drawing
    assert drawing.count('class="map-edge"') == 1
    assert f'aria-label="トピック: {CURATION["title"]}"' in drawing
    text = page.split('class="map-text"', 1)[1]  # the non-visual equivalent
    assert f'href="/topics/{TOPIC}"' in text and 'href="/artifacts/atlas-architecture"' in text
    en = english(client).get("/topics").text
    assert f'aria-label="Topic: {CURATION["title"]}"' in svg(en)
    assert "The map as a list" in en


def test_topics_page_map_shows_only_stored_links(studio: Studio, fake_hermes: FakeHermes) -> None:
    fake_hermes.write(
        [
            session("20260101_090000_abc12345", title="Atlas", messages=atlas_messages()),
            session(
                "20260102_090000_def67890",
                title="Other",
                thread=OTHER_THREAD,
                thread_name="Other thread",
                messages=atlas_messages(),
            ),
        ]
    )
    both = with_settings(studio, sync_chat_ids=(ATLAS_THREAD, OTHER_THREAD))
    both.sync()
    other = f"discord-{OTHER_THREAD}"
    register = both.stock.artifacts.register
    register(ArtifactInput(key="atlas-only", title="Atlas only", html=V1, topic_ids=[TOPIC]))
    client = TestClient(create_app(both))
    drawing = svg(client.get("/topics").text)
    assert drawing.count('class="map-edge"') == 1  # same curated wording, still unrelated
    assert f'href="/topics/{other}"' in drawing
    register(ArtifactInput(key="shared", title="Shared", html=V2, topic_ids=[TOPIC, other]))
    page = client.get("/topics").text
    assert svg(page).count('class="map-edge"') == 3
    text = page.split('class="map-text"', 1)[1]
    assert 'href="/artifacts/shared"' in text


def test_topics_page_without_stock_has_no_map(studio: Studio) -> None:
    page = TestClient(create_app(studio)).get("/topics").text
    assert "knowledge-map" not in page
    assert "まだトピックがありません" in page


def test_every_shell_string_has_a_japanese_translation() -> None:
    from pathlib import Path

    from llm_wiki_studio.i18n import JA

    call = re.compile(r"(?<![\w.])_n?\(\s*([\"'])(.*?)\1(?:\s*,\s*([\"'])(.*?)\3)?", re.S)
    folder = Path(__file__).parents[1] / "src" / "llm_wiki_studio" / "templates"
    keys = {
        key
        for path in folder.glob("*.html")
        for m in call.finditer(path.read_text())
        for key in (m.group(2), m.group(4))
        if key
    }
    assert len(keys) > 80
    assert sorted(keys - JA.keys()) == []


# -- Topic detail map: the topic above its most recent current statements ------

EXACT = 'Keep "A & B" <exact> — 保存は版ごと'  # stored text with markup-like characters
HISTORICAL = "Superseded: artifacts could be overwritten."


def topic_with_items(studio: Studio, count: int) -> None:
    stored = studio.stock.store.get(Topic, TOPIC)
    assert stored is not None
    kinds: tuple[KnowledgeKind, ...] = ("decision", "knowledge", "open-question")
    start = stored.started_at
    items = [
        KnowledgeItem(
            id=f"k{n:02d}",
            kind=kinds[n % 3],
            statement=EXACT if n == count - 1 else f"Current statement {n}",
            source_message_uids=["not-a-message"] if n == count - 2 else ["gone", f"m{n % 4 + 1}"],
            valid_from=start + timedelta(minutes=n),
        )
        for n in range(count)
    ]
    items.append(
        KnowledgeItem(
            id="k99",
            kind="decision",
            statement=HISTORICAL,
            source_message_uids=["m3"],
            valid_from=start + timedelta(days=1),
            valid_to=start + timedelta(days=2),
        )
    )
    studio.stock.store.put(stored.model_copy(update={"knowledge": items}))


def topic_map(page: str) -> str:
    found = re.search(r'<section class="topic-map".*?</section>', page, re.S)
    assert found is not None
    return found.group(0)


def map_list(page: str) -> str:
    return topic_map(page).split('class="map-text"', 1)[1]


def test_topic_page_maps_the_six_most_recent_current_items(
    client: TestClient, studio: Studio
) -> None:
    topic_with_items(studio, 8)
    page = english(client).get(f"/topics/{TOPIC}").text
    drawing = topic_map(page)
    assert drawing.count('class="map-item map-') == 6
    assert "Current statement 0<" not in drawing and "Current statement 1<" not in drawing
    assert HISTORICAL not in drawing
    assert ">+2 more<" in drawing and 'href="#current-knowledge"' in drawing
    assert 'id="current-knowledge"' in page
    for kind in ("map-decision", "map-knowledge", "map-open-question"):
        assert f'class="map-item {kind}"' in drawing
    # The statement lists and the artifact section stay as they were.
    assert "Current statement 0" in page and 'class="topic-artifacts"' in page
    listing = map_list(page)
    assert EXACT in unescape(listing)
    assert "<exact>" not in listing  # stored text is escaped, never markup
    assert "Decided" in listing and "Known" in listing and "Still open" in listing
    row = {e.source.message_uid: e.id for e in studio.stock.evidence(TOPIC)}
    first = f"/topics/{TOPIC}/sources#{source_anchor(row['m3'])}"  # item 2: "gone" is skipped
    assert f'href="{first}"' in drawing and f'href="{first}"' in listing
    assert f'href="/topics/{TOPIC}/sources"' in listing  # item 6 has no real source
    assert "not-a-message" not in page and "gone" not in drawing
    sources = client.get(f"/topics/{TOPIC}/sources").text
    for uid in ("m1", "m2", "m3", "m4"):
        assert f'id="{source_anchor(row[uid])}"' in sources


def test_topic_map_shell_follows_the_locale_but_statements_stay_exact(
    client: TestClient, studio: Studio
) -> None:
    topic_with_items(studio, 8)
    ja = client.get(f"/topics/{TOPIC}").text
    en = english(client).get(f"/topics/{TOPIC}").text
    assert "+2 件" in topic_map(ja) and "+2 more" not in ja
    assert ">+2 more<" in topic_map(en)
    assert "The topic appears above up to six of its most recent current statements" in en
    assert "トピックの下に、現在有効な記述のうち新しいもの最大 6 件" in ja
    assert "マップの内容（リスト）" in topic_map(ja) and "The map as a list" in topic_map(en)
    assert 'aria-label="決定事項: ' in topic_map(ja) and 'aria-label="Decided: ' in topic_map(en)
    for page in (ja, en):
        assert EXACT in unescape(map_list(page))
        titles = re.findall(r"<title>(.*?)</title>", topic_map(page))
        assert EXACT in [unescape(t) for t in titles]


def test_topic_map_with_six_items_has_no_remainder(client: TestClient, studio: Studio) -> None:
    topic_with_items(studio, 6)
    drawing = topic_map(english(client).get(f"/topics/{TOPIC}").text)
    assert drawing.count('class="map-item map-') == 6
    assert "more<" not in drawing


def test_topic_map_with_one_item(client: TestClient, studio: Studio) -> None:
    topic_with_items(studio, 1)
    drawing = topic_map(english(client).get(f"/topics/{TOPIC}").text)
    assert drawing.count('class="map-item map-') == 1


def test_topic_without_current_items_has_no_map(client: TestClient, studio: Studio) -> None:
    topic_with_items(studio, 0)
    page = english(client).get(f"/topics/{TOPIC}").text
    assert 'class="topic-map"' not in page
    assert "No curated statements yet." in page


def test_a_message_uid_shared_by_two_sessions_gets_distinct_anchors(
    studio: Studio, fake_hermes: FakeHermes
) -> None:
    # Two Hermes sessions of one thread carry the same message uids (m1..m4).
    fake_hermes.write(
        [
            session("20260101_090000_abc12345", title="Atlas", messages=atlas_messages()),
            session("20260102_090000_def67890", title="Atlas again", messages=atlas_messages()),
        ]
    )
    studio.sync()
    rows = [e for e in studio.stock.evidence(TOPIC) if e.source.message_uid == "m3"]
    assert len(rows) == 2
    topic_with_items(studio, 3)  # item 2 cites "gone" then m3
    client = TestClient(create_app(studio))
    sources = client.get(f"/topics/{TOPIC}/sources").text
    ids = re.findall(r'<li class="message[^"]*" id="([^"]+)"', sources)
    assert len(ids) == len(studio.stock.evidence(TOPIC)) == len(set(ids))
    page = english(client).get(f"/topics/{TOPIC}").text
    links = re.findall(rf'href="/topics/{TOPIC}/sources#([^"]+)"', map_list(page))
    assert {source_anchor(r.id) for r in rows} <= set(links)
    assert set(links) <= set(ids)  # every source link lands on a real row
