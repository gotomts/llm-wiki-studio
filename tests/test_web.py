import json
import re
from collections.abc import Iterator
from datetime import timedelta
from html import unescape

import pytest
from fastapi.testclient import TestClient

from llm_wiki_studio.artifacts import ArtifactInput
from llm_wiki_studio.config import Settings
from llm_wiki_studio.i18n import LOCALE_COOKIE
from llm_wiki_studio.models import KnowledgeItem, KnowledgeKind, Topic
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.topic_map import source_anchor
from llm_wiki_studio.web import create_app
from tests.conftest import CURATION, FakeHermes, with_settings
from tests.synthetic import ATLAS_THREAD, OTHER_THREAD, atlas_messages, session
from tests.test_stock import LEDGER, compile_note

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


CONSOLE_ENV = "LLM_WIKI_STUDIO_CONSOLE_URL"
CONSOLE_URL = "https://console.example.ts.net:8443/"
CONSOLE_LABELS = [("ja", "ローカルツールコンソールを開く"), ("en", "Open Local Tools Console")]


@pytest.mark.parametrize(("locale", "label"), CONSOLE_LABELS)
def test_home_links_to_the_configured_console(studio: Studio, locale: str, label: str) -> None:
    configured = with_settings(studio, console_url=CONSOLE_URL)
    client = TestClient(create_app(configured))
    client.cookies.set(LOCALE_COOKIE, locale)
    page = client.get("/").text
    assert f'<a href="{CONSOLE_URL}">{label}</a>' in page
    assert page.index(CONSOLE_URL) < page.index('class="stock-kinds"')  # near the top
    assert CONSOLE_URL not in client.get("/topics").text  # Home only


@pytest.mark.parametrize(("locale", "label"), CONSOLE_LABELS)
def test_home_hides_the_console_link_when_unset(studio: Studio, locale: str, label: str) -> None:
    client = TestClient(create_app(studio))
    client.cookies.set(LOCALE_COOKIE, locale)
    page = client.get("/").text
    assert label not in page and 'class="console-link"' not in page


def test_console_url_is_optional_and_read_from_the_environment() -> None:
    assert Settings.from_env({}).console_url is None
    assert Settings.from_env({CONSOLE_ENV: ""}).console_url is None
    assert Settings.from_env({CONSOLE_ENV: CONSOLE_URL}).console_url == CONSOLE_URL


@pytest.mark.parametrize(
    "bad",
    [
        "http://console.example.ts.net/",
        "javascript:alert(1)",
        "//console.example.ts.net/",
        "console.example.ts.net",
        "https://",
        "https://:8443/",
        "https://user:synthetic@console.example.ts.net/",
        "https://console.example.ts.net:port/",
        "https://console.example.ts.net/a b",
        "https://[console.example.ts.net/",
    ],
)
def test_console_url_must_be_plain_https_and_is_not_echoed(bad: str) -> None:
    with pytest.raises(ValueError) as refused:
        Settings.from_env({CONSOLE_ENV: bad})
    assert str(refused.value) == f"{CONSOLE_ENV} must be an https:// URL without credentials"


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


ATLAS_LEDGER = {
    "type": "project",
    "name": "Atlas ledger",
    "content": "Atlas reviews follow [[Ledger cadence]] each quarter.",
}
CAPTURED_ONLY = "zephyrine"  # in the captured turn, never in a compiled note
RESULT_TYPES = {
    "ja": ("会話トピック", "Wiki ノート", "ビジュアルアーティファクト"),
    "en": ("Conversation topic", "Wiki note", "Visual artifact"),
}


def with_notes(studio: Studio) -> None:
    user = f"Record the Atlas ledger review and its {CAPTURED_ONLY} draft, please."
    compile_note(studio, "t1", user, LEDGER, ATLAS_LEDGER)


def test_search_names_topic_note_and_artifact_results(client: TestClient, studio: Studio) -> None:
    with_notes(studio)
    for locale, (topic, note, artifact) in RESULT_TYPES.items():
        client.cookies.set(LOCALE_COOKIE, locale)
        page = client.get("/search", params={"q": "Atlas"}).text
        assert f'<span class="result-type result-topic">{topic}</span>' in page, locale
        assert f'<span class="result-type result-note">{note}</span>' in page, locale
        assert f'<span class="result-type result-artifact">{artifact}</span>' in page, locale
        assert f'href="/topics/{TOPIC}"' in page and 'href="/notes/atlas-ledger"' in page
        assert 'href="/artifacts/atlas-architecture"' in page
        assert "Atlas reviews follow" in page  # the stored note text, untranslated
    assert CAPTURED_ONLY not in client.get("/search", params={"q": "Atlas"}).text
    nothing = client.get("/search", params={"q": CAPTURED_ONLY}).text
    assert "Wiki" in nothing and 'href="/captures' not in nothing.split("<main")[1]


def test_a_note_result_opens_its_detail_with_provenance(client: TestClient, studio: Studio) -> None:
    with_notes(studio)
    page = english(client).get("/search", params={"q": "quillwort"}).text
    assert 'href="/notes/ledger-cadence"' in page
    detail = client.get("/notes/ledger-cadence").text
    assert LEDGER["content"] in detail and CAPTURED_ONLY in detail  # its source turn


def test_no_result_state_is_localized(client: TestClient) -> None:
    ja = client.get("/search", params={"q": "zzzqqq"}).text
    assert "「zzzqqq」に一致するものはありません" in ja and "Wiki ノート" in ja
    en = english(client).get("/search", params={"q": "zzzqqq"}).text
    assert 'No matches for "zzzqqq"' in en and "Wiki note" in en


def test_home_explains_and_counts_topics_notes_and_artifacts(
    client: TestClient, studio: Studio
) -> None:
    with_notes(studio)
    counts = {
        "ja": ("会話トピック 1 件", "Wiki ノート 2 件", "ビジュアルアーティファクト 1 件"),
        "en": ("1 conversation topic", "2 Wiki notes", "1 visual artifact"),
    }
    for locale, expected in counts.items():
        client.cookies.set(LOCALE_COOKIE, locale)
        page = client.get("/").text
        assert all(text in page for text in expected), locale
        for route in ("/topics", "/notes", "/artifacts"):
            assert f'<a class="stock-kind" href="{route}">' in page, (locale, route)
        assert 'href="/notes/ledger-cadence"' in page  # recent additions name the note
        assert "Ledger cadence" in page and CAPTURED_ONLY not in page
    assert "compiled knowledge" in page.lower() and "Chronicle</a>" in page  # nav only


def test_home_counts_are_zero_not_missing_without_notes(client: TestClient) -> None:
    page = english(client).get("/").text
    assert "0 Wiki notes" in page and "1 conversation topic" in page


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


def test_search_api_returns_only_the_current_revision_of_a_note(
    client: TestClient, studio: Studio
) -> None:
    old = {"type": "entity", "name": "Ledger rhythm", "content": "Reviews use the quillwort list."}
    compile_note(studio, "t1", "Record how the Atlas ledger review works, please.", old)
    first = studio.lifecycle.note("ledger-rhythm")
    assert first is not None
    newer = {**old, "content": "Reviews now use the saxifrage list."}
    compile_note(studio, "t2", "Correction: the Atlas ledger review changed its list.", newer)
    note = studio.lifecycle.note("ledger-rhythm")
    assert note is not None and len(note.history) == 1
    superseded = note.history[0]

    assert client.get("/api/search", params={"q": "quillwort"}).json() == []
    hits = client.get("/api/search", params={"q": "saxifrage"}).json()
    assert [h["kind"] for h in hits] == ["note"]
    current = note.current
    assert hits[0]["note"] == {
        "id": "ledger-rhythm",
        "type": "entity",
        "name": "Ledger rhythm",
        "content": "Reviews now use the saxifrage list.",
        "links": [],
        "revision": current.id,
        "valid_from": current.model_dump(mode="json")["valid_from"],
        "capture_ids": current.capture_ids,
        "updated_at": note.model_dump(mode="json")["updated_at"],
    }
    payload = json.dumps(hits)
    for absent in ("quillwort", superseded.id, *superseded.capture_ids, "revisions", "history"):
        assert absent not in payload, absent
    page = client.get("/search", params={"q": "saxifrage"}).text
    assert 'href="/notes/ledger-rhythm"' in page and "Reviews now use the saxifrage list." in page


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
    "/notes",
    "/captures",
    "/graph",
    "/health",
    "/ideas",
    "/no-such-page",
)
NAV = (
    'class="brand" href="/">LLM Wiki Studio</a>',
    ">Topics</a>",
    ">Artifacts</a>",
    ">Notes</a>",
    ">Chronicle</a>",
    ">Graph</a>",
    ">Recall</a>",
    ">Health</a>",
    ">Ideas</a>",
)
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
    "/notes": ("まだノートはありません", "No compiled notes yet"),
    "/captures": ("まだ記録された発言はありません", "No turns captured yet"),
    "/graph": ("Wiki グラフ", "Wiki graph"),
    "/recall": ("想起の診断", "Recall diagnostics"),
    "/health": ("導出された状態", "Derived state"),
    "/ideas": ("まだアイデアはありません", "No Ideas yet"),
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


# -- compiled wiki lifecycle -----------------------------------------------------

ATLAS_SESSION = "20260101_090000_abc12345"  # the synced Atlas thread's session
TURN = {
    "source": "hermes",
    "session_id": ATLAS_SESSION,
    "turn_id": "turn-1",
    "occurred_at": "2026-12-01T09:00:00Z",
    "user": "Why does the Atlas stock keep every artifact version instead of overwriting?",
    "assistant": "Because the team rediscovers decisions later; an overwritten diagram loses that.",
}
ARTIFACT_POLICY = "Artifacts keep every version; [[Atlas Studio]] links them to topics."
NOTE_ITEMS = [
    {"type": "concept", "name": "Artifact versioning", "content": ARTIFACT_POLICY},
    {"type": "project", "name": "Atlas Studio", "content": "The team's stock of topics and maps."},
    {"type": "query", "name": "Should old versions expire?", "content": "Open: storage limits."},
]


def compile_notes(studio: Studio, items: list[dict[str, str]] = NOTE_ITEMS) -> None:
    from llm_wiki_studio.lifecycle import TurnInput

    studio.lifecycle.capture(TurnInput.model_validate(TURN))
    studio.lifecycle.curate(lambda prompt: json.dumps(items))


def test_api_captures_and_curates_turns(client: TestClient, studio: Studio) -> None:
    created = client.post("/api/captures", json=TURN)
    assert created.status_code == 201 and created.json()["status"] == "captured"
    again = client.post("/api/captures", json=TURN)
    assert again.status_code == 200 and again.json()["status"] == "duplicate"
    trivial = client.post(
        "/api/captures", json={**TURN, "turn_id": "t2", "user": "ok", "assistant": "ok"}
    )
    assert trivial.json() == {"status": "excluded", "id": None, "reason": "trivial"}
    assert client.post("/api/captures", json={**TURN, "user": 5}).status_code == 422
    cross = client.post("/api/curate", json={}, headers={"origin": "https://evil.example"})
    assert cross.status_code == 403
    curated = client.post("/api/curate", json={"limit": 5})
    assert curated.status_code == 200 and curated.json()["curated"] == 1

    captures = client.get("/api/captures").json()
    assert [c["id"] for c in captures] == [created.json()["id"]]
    capture = client.get(f"/api/captures/{created.json()['id']}").json()
    assert capture["capture"]["topic_id"] == TOPIC  # linked through the synced session
    assert client.get("/api/captures/nope").status_code == 404


def test_api_reads_compiled_notes_with_lineage_and_links(
    client: TestClient, studio: Studio
) -> None:
    compile_notes(studio)
    listed = client.get("/api/notes").json()
    assert [(n["id"], n["type"]) for n in listed] == [
        ("artifact-versioning", "concept"),
        ("atlas-studio", "project"),
        ("should-old-versions-expire", "query"),
    ]
    view = client.get("/api/notes/artifact-versioning").json()
    assert view["note"]["revisions"][0]["content"] == ARTIFACT_POLICY
    assert view["links"] == [{"name": "Atlas Studio", "key": "atlas-studio", "exists": True}]
    assert [c["source"]["message_uid"] for c in view["captures"]] == ["turn-1"]
    assert view["topics"] == [TOPIC]
    assert client.get("/api/notes/missing").status_code == 404
    topic = client.get(f"/api/topics/{TOPIC}").json()
    assert [n["id"] for n in topic["notes"]] == [n["id"] for n in listed]


CORRECTED = "Artifacts keep every version for a year; [[Atlas Studio]] links them to topics."


def corrected(studio: Studio) -> None:
    from llm_wiki_studio.lifecycle import TurnInput

    compile_notes(studio)
    later = {
        **TURN,
        "turn_id": "turn-2",
        "occurred_at": "2026-12-02T09:00:00Z",
        "user": "Correction: we keep artifact versions for one year, then archive them.",
    }
    studio.lifecycle.capture(TurnInput.model_validate(later))
    item = {"type": "concept", "name": "artifact versioning", "content": CORRECTED}
    studio.lifecycle.curate(lambda prompt: json.dumps([item]))


def test_notes_page_lists_compiled_notes_by_type(client: TestClient, studio: Studio) -> None:
    compile_notes(studio)
    page = english(client).get("/notes").text
    for heading in ("Concepts", "Projects", "Queries"):
        assert f">{heading}<" in page
    assert '/notes/artifact-versioning"' in page and "Should old versions expire?" in page
    assert ">Chronicle</a>" in page
    ja = client.get("/locale/ja", params={"next": "/notes"}).text
    assert "コンセプト" in ja and "Artifact versioning" in ja


def test_note_page_shows_type_aliases_links_evidence_state_and_history(
    client: TestClient, studio: Studio
) -> None:
    corrected(studio)
    page = unescape(english(client).get("/notes/artifact-versioning").text)
    assert "Concept" in page
    assert CORRECTED in page
    assert "Also known as" in page and "Artifact versioning" in page
    assert 'href="/notes/atlas-studio"' in page  # outbound wikilink
    assert "Correction: we keep artifact versions" in page  # evidence of the current revision
    assert f"/topics/{TOPIC}" in page
    assert "Earlier revisions (1)" in page and ARTIFACT_POLICY in page
    assert "Created" in page and "Updated" in page and "Curated" in page
    capture = studio.lifecycle.captures()[0]
    assert f'href="/captures#{capture.id}"' in page


def test_chronicle_page_shows_captured_turns_and_their_curation(
    client: TestClient, studio: Studio
) -> None:
    compile_notes(studio)
    page = unescape(english(client).get("/captures").text)
    assert TURN["user"] in page and TURN["assistant"] in page
    assert ATLAS_SESSION in page
    assert "Curated" in page and 'href="/notes/atlas-studio"' in page


def test_topic_and_artifact_pages_link_their_compiled_notes(
    client: TestClient, studio: Studio
) -> None:
    compile_notes(studio)
    topic = english(client).get(f"/topics/{TOPIC}").text
    assert "Compiled notes" in topic and 'href="/notes/artifact-versioning"' in topic
    artifact = client.get("/artifacts/atlas-architecture").text
    assert 'href="/notes/atlas-studio"' in artifact
    assert "Visual artifacts" in topic  # the existing projections stay


def test_compiled_note_pages_keep_stored_text_exact_in_both_locales(
    client: TestClient, studio: Studio
) -> None:
    compile_notes(studio, [{"type": "concept", "name": "保存は版ごと", "content": EXACT + " ok"}])
    for locale in ("ja", "en"):
        client.cookies.set(LOCALE_COOKIE, locale)
        page = unescape(client.get("/notes/保存は版ごと").text)
        assert EXACT in page and TURN["user"] in page
        assert '<html lang="' + locale + '">' in page
    assert client.get("/notes/missing").status_code == 404


def test_chronicle_shows_failed_curation_with_its_last_attempt(
    client: TestClient, studio: Studio
) -> None:
    from llm_wiki_studio.lifecycle import TurnInput

    studio.lifecycle.capture(TurnInput.model_validate(TURN))

    def broken(prompt: str) -> str:
        raise RuntimeError("model unavailable")

    studio.lifecycle.curate(broken)
    page = english(client).get("/captures").text
    assert re.search(r"Curation failed \d{4}-\d\d-\d\d \d\d:\d\d UTC: model unavailable", page)
    assert "Waiting for curation" not in page
    api = client.get("/api/captures").json()[0]
    assert api["attempted_at"] and api["curation_error"] == "model unavailable"


# -- linked compiled-note graph ----------------------------------------------------

GRAPH_ITEMS = [
    {"type": "concept", "name": "Artifact versioning", "content": ARTIFACT_POLICY},
    {
        "type": "project",
        "name": "Atlas Studio",
        "content": "The stock; see [[Should old versions expire?]] and [[Retention policy]].",
    },
    {"type": "query", "name": "Should old versions expire?", "content": "Open: storage limits."},
]


def test_api_exposes_the_wiki_graph_with_dead_links_orphans_and_statistics(
    client: TestClient, studio: Studio
) -> None:
    compile_notes(studio, GRAPH_ITEMS)
    graph = client.get("/api/graph").json()
    assert [(n["key"], n["type"], n["orphan"]) for n in graph["nodes"]] == [
        ("artifact-versioning", "concept", True),
        ("atlas-studio", "project", False),
        ("should-old-versions-expire", "query", False),
    ]
    assert graph["edges"] == [
        {"source": "artifact-versioning", "target": "atlas-studio"},
        {"source": "atlas-studio", "target": "should-old-versions-expire"},
    ]
    assert graph["dead_links"] == [
        {"source": "atlas-studio", "target": "retention-policy", "name": "Retention policy"}
    ]
    assert graph["orphans"] == ["artifact-versioning"]
    assert graph["stats"]["compiled"] == {"notes": 3, "links": 2, "dead_links": 1, "orphans": 1}
    assert graph["stats"]["engine"]["graph"]["edges"] >= 2


def test_api_exposes_a_note_neighborhood(client: TestClient, studio: Studio) -> None:
    compile_notes(studio, GRAPH_ITEMS)
    view = client.get("/api/notes/atlas-studio/graph").json()
    assert view["links"] == [
        {
            "name": "Should old versions expire?",
            "key": "should-old-versions-expire",
            "exists": True,
        },
        {"name": "Retention policy", "key": "retention-policy", "exists": False},
    ]
    assert [n["key"] for n in view["backlinks"]] == ["artifact-versioning"]
    first = client.get("/api/notes/artifact-versioning/graph").json()
    assert [(n["key"], n["via"]) for n in first["two_hop"]] == [
        ("should-old-versions-expire", ["atlas-studio"])
    ]
    assert client.get("/api/notes/missing/graph").status_code == 404


def test_api_updates_and_rebuilds_the_graph_explicitly(client: TestClient, studio: Studio) -> None:
    compile_notes(studio, GRAPH_ITEMS)
    updated = client.post("/api/graph/update")
    assert updated.status_code == 200 and updated.json()["processed"] >= 1
    assert client.post("/api/graph/update").json() == {"processed": 0}
    rebuilt = client.post("/api/graph/rebuild").json()
    assert rebuilt["notes"] >= 3 and "links" in rebuilt
    cross = client.post("/api/graph/rebuild", headers={"origin": "https://evil.example"})
    assert cross.status_code == 403


def section(page: str, marker: str) -> str:
    found = re.search(rf'<(\w+)[^>]*id="{marker}".*?</\1>', page, re.S)
    assert found is not None, marker
    return found.group(0)


def drawn(page: str) -> tuple[set[str], set[tuple[str, str]]]:
    """Node keys and lines of the drawing ("?" marks a note that is not compiled yet)."""
    svg = re.search(r"<svg.*?</svg>", page, re.S)
    assert svg is not None
    keys = set(re.findall(r'class="graph-node[^"]*"[^>]*data-key="([^"]+)"', svg.group(0)))
    lines = set(re.findall(r'data-from="([^"]+)" data-to="([^"]+)"', svg.group(0)))
    return keys, lines


def test_graph_page_draws_and_lists_the_same_nodes_links_dead_links_and_orphans(
    client: TestClient, studio: Studio
) -> None:
    compile_notes(studio, GRAPH_ITEMS)
    for locale in ("ja", "en"):
        client.cookies.set(LOCALE_COOKIE, locale)
        page = unescape(client.get("/graph").text)
        keys, lines = drawn(page)
        assert keys == {
            "artifact-versioning",
            "atlas-studio",
            "should-old-versions-expire",
            "?retention-policy",
        }
        assert lines == {
            ("artifact-versioning", "atlas-studio"),
            ("atlas-studio", "should-old-versions-expire"),
            ("atlas-studio", "?retention-policy"),
        }
        listed = re.findall(r'href="/notes/([^"]+)"', section(page, "graph-notes"))
        assert set(listed) == {k for k in keys if not k.startswith("?")}
        link = r'<li><a href="/notes/([^"]+)">[^<]*</a> → <a href="/notes/([^"]+)">'
        assert set(re.findall(link, section(page, "graph-links"))) == {
            line for line in lines if not line[1].startswith("?")
        }
        dead = section(page, "graph-dead")
        assert 'href="/notes/atlas-studio"' in dead and "Retention policy" in dead
        assert re.findall(r'href="/notes/([^"]+)"', section(page, "graph-orphans")) == [
            "artifact-versioning"
        ]
        assert 'class="graph-node graph-orphan" href="/notes/artifact-versioning"' in page


def test_graph_page_shell_follows_the_locale(client: TestClient, studio: Studio) -> None:
    compile_notes(studio, GRAPH_ITEMS)
    page = english(client).get("/graph").text
    assert "Dead links" in page and "Orphans" in page and "explicit" in page
    client.cookies.set(LOCALE_COOKIE, "ja")
    ja = client.get("/graph").text
    assert "リンク切れ" in ja and "孤立" in ja and "Dead links" not in ja
    assert "Should old versions expire?" in ja  # stored names stay exact


def test_note_page_draws_and_lists_its_links_backlinks_and_two_hop_neighbors(
    client: TestClient, studio: Studio
) -> None:
    compile_notes(studio, GRAPH_ITEMS)
    page = unescape(english(client).get("/notes/atlas-studio").text)
    keys, lines = drawn(page)
    assert keys == {
        "atlas-studio",
        "artifact-versioning",
        "should-old-versions-expire",
        "?retention-policy",
    }
    assert lines == {
        ("artifact-versioning", "atlas-studio"),
        ("atlas-studio", "should-old-versions-expire"),
        ("atlas-studio", "?retention-policy"),
    }
    explicit = section(page, "note-links")
    assert 'href="/notes/should-old-versions-expire"' in explicit
    assert "Retention policy" in explicit and "not compiled yet" in explicit
    derived = section(page, "note-backlinks")
    assert 'href="/notes/artifact-versioning"' in derived
    assert 'href="/graph"' in page

    first = unescape(client.get("/notes/artifact-versioning").text)
    keys, lines = drawn(first)
    assert lines == {
        ("artifact-versioning", "atlas-studio"),
        ("atlas-studio", "should-old-versions-expire"),
    }
    hop = section(first, "note-two-hop")
    assert 'href="/notes/should-old-versions-expire"' in hop and 'href="/notes/atlas-studio"' in hop
