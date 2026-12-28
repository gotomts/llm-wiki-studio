"""Owner questions asked from the Artifact review surface, delivered to Discord."""

import json
import logging
import threading
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from llm_wiki_studio.artifacts import ArtifactInput
from llm_wiki_studio.config import Settings
from llm_wiki_studio.i18n import LOCALE_COOKIE
from llm_wiki_studio.models import SourceRef
from llm_wiki_studio.questions import (
    CSRF_COOKIE,
    DeliveryError,
    DiscordClient,
    RateLimit,
    destination,
)
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.web import create_app
from tests.conftest import with_settings
from tests.synthetic import ATLAS_THREAD, GUILD, OTHER_THREAD

KEY = "atlas-review"
HTML = b"<!DOCTYPE html><html><body><svg><text>Atlas review map</text></svg></body></html>"
REQUEST_MESSAGE = "700000000000000001"
POSTED = "900000000000000001"
UNSYNCED = "800000000000000099"  # a channel no synchronized session came from
TOKEN = "synthetic-bot-token-not-real"  # noqa: S105 - synthetic
ORIGIN = "http://testserver"
REVIEW = f"/artifacts/{KEY}/versions/1/review"
ASK = f"/artifacts/{KEY}/versions/1/questions"
STORED = SourceRef(
    session_id="20260101_090000_abc12345",
    chat_id=ATLAS_THREAD,
    platform_message_id=REQUEST_MESSAGE,
    url=f"https://discord.com/channels/{GUILD}/{ATLAS_THREAD}/{REQUEST_MESSAGE}",
)


@dataclass
class FakeDiscord:
    """A deterministic stand-in for the Discord REST transport."""

    status: int = 200
    reply: bytes = json.dumps({"id": POSTED, "channel_id": ATLAS_THREAD}).encode()
    error: Exception | None = None
    requests: list[urllib.request.Request] = field(default_factory=list)

    def __call__(self, request: urllib.request.Request, timeout: float) -> tuple[int, bytes]:
        self.requests.append(request)
        if self.error:
            raise self.error
        return self.status, self.reply

    def payload(self) -> dict[str, Any]:
        data = self.requests[-1].data
        assert isinstance(data, bytes)
        loaded: dict[str, Any] = json.loads(data)
        return loaded


def register(studio: Studio, source: SourceRef | None = STORED, key: str = KEY) -> None:
    studio.stock.artifacts.register(
        ArtifactInput(
            key=key,
            title="Atlas review map",
            html=HTML,
            source=source,
            source_type="hermes",
        )
    )


@pytest.fixture
def discord() -> FakeDiscord:
    return FakeDiscord()


@pytest.fixture
def client(studio: Studio, discord: FakeDiscord) -> TestClient:
    register(studio)
    studio.discord = DiscordClient(TOKEN, transport=discord)
    return TestClient(create_app(studio))


def english(client: TestClient) -> TestClient:
    client.cookies.set(LOCALE_COOKIE, "en")
    return client


def form_token(client: TestClient, path: str = REVIEW) -> str:
    page = client.get(path)
    assert page.status_code == 200
    found = page.text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    return found


def ask(client: TestClient, path: str = ASK, **fields: str) -> Any:
    data = {"csrf": form_token(client), "area": "Top-left legend", "question": "What is v1?"}
    data.update(fields)
    return client.post(path, data=data, headers={"origin": ORIGIN})


# -- the review surface ------------------------------------------------------------


def test_review_route_frames_the_exact_stored_version_in_studio_chrome(
    client: TestClient,
) -> None:
    page = english(client).get(REVIEW)
    assert page.status_code == 200
    text = unescape(page.text)
    assert '<header class="masthead">' in page.text  # Studio-owned chrome around it
    assert f'src="/artifacts/{KEY}/versions/1/content"' in page.text
    assert 'sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox"' in page.text
    assert KEY in text and "Version 1" in text
    assert page.headers["referrer-policy"] == "same-origin"  # so the form posts its Origin
    assert client.get(f"/artifacts/{KEY}/versions/9/review").status_code == 404
    assert client.get("/artifacts/no-such/versions/1/review").status_code == 404


def test_review_keeps_raw_stored_bytes_unchanged(client: TestClient, studio: Studio) -> None:
    ask(client)
    raw = client.get(f"/artifacts/{KEY}/versions/1/content")
    assert raw.content == HTML
    assert (studio.settings.data_dir / "artifacts" / KEY / "v1.html").read_bytes() == HTML


def test_artifact_page_links_to_the_review_of_the_shown_version(client: TestClient) -> None:
    page = client.get(f"/artifacts/{KEY}")
    assert f'href="{REVIEW}"' in page.text


def test_question_form_is_localized(client: TestClient) -> None:
    ja = client.get(REVIEW).text
    assert "このバージョンについて質問する" in ja and "画面上の場所" in ja and "質問を送る" in ja
    en = english(client).get(REVIEW).text
    assert "Ask about this version" in en and "Area of the screen" in en
    assert "Send question" in en


def test_one_stored_discord_destination_enables_the_form(client: TestClient) -> None:
    page = client.get(REVIEW).text
    assert f'action="{ASK}#ask-h"' in page and 'name="area"' in page and 'name="question"' in page
    assert '<h2 id="ask-h" tabindex="-1">' in page  # the answer lands at the result, not the frame
    assert 'maxlength="120"' in page and "required" in page


# -- where questions may go ------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        None,
        SourceRef(session_id="s"),
        SourceRef(chat_id="not-a-snowflake"),
        SourceRef(chat_id=ATLAS_THREAD, platform="telegram"),
        SourceRef(chat_id=ATLAS_THREAD, url=f"https://discord.com/channels/{GUILD}/{OTHER_THREAD}"),
        SourceRef(chat_id=ATLAS_THREAD, url="https://example.com/thread"),
        SourceRef(chat_id=UNSYNCED, url=f"https://discord.com/channels/{GUILD}/{UNSYNCED}"),
    ],
    ids=[
        "none",
        "no-chat",
        "bad-chat",
        "not-discord",
        "two-places",
        "not-a-discord-link",
        "thread-studio-does-not-read",
    ],
)
def test_missing_ambiguous_or_non_discord_destination_fails_closed(
    studio: Studio, discord: FakeDiscord, source: SourceRef | None
) -> None:
    register(studio, source)
    studio.discord = DiscordClient(TOKEN, transport=discord)
    client = english(TestClient(create_app(studio)))
    page = client.get(REVIEW)
    assert "Questions are unavailable" in page.text and 'name="question"' not in page.text
    client.cookies.set(CSRF_COOKIE, "t")
    sent = client.post(
        ASK, data={"csrf": "t", "area": "a", "question": "q"}, headers={"origin": ORIGIN}
    )
    assert sent.status_code == 409 and discord.requests == []


def test_destination_comes_only_from_the_version_provenance() -> None:
    from llm_wiki_studio.models import ArtifactVersion, utcnow

    version = ArtifactVersion(
        id=f"{KEY}@1",
        artifact_id=KEY,
        version=1,
        title="t",
        content_hash="h",
        size_bytes=1,
        filename="v1.html",
        source_type="hermes",
        source=SourceRef(chat_id=ATLAS_THREAD),
        created_at=utcnow(),
    )
    found = destination(version, allowed={ATLAS_THREAD}, guild_id=GUILD)
    assert found is not None and found.chat_id == ATLAS_THREAD
    assert found.jump_url(POSTED) == f"https://discord.com/channels/{GUILD}/{ATLAS_THREAD}/{POSTED}"
    unlinked = destination(version, allowed={ATLAS_THREAD})
    assert unlinked is not None and unlinked.jump_url(POSTED) is None
    assert destination(version, allowed=set()) is None  # nothing authorized: fail closed


def test_a_synchronized_thread_stays_a_destination(studio: Studio, discord: FakeDiscord) -> None:
    studio.sync()  # stores the topic of ATLAS_THREAD from the trusted synchronizer
    register(studio)
    later = with_settings(studio, sync_chat_ids=())
    later.discord = DiscordClient(TOKEN, transport=discord)
    assert ask(TestClient(create_app(later))).status_code == 200


def test_a_link_into_another_guild_fails_closed(studio: Studio, discord: FakeDiscord) -> None:
    register(studio)
    guarded = with_settings(studio, discord_guild_id="600000000000000077")
    guarded.discord = DiscordClient(TOKEN, transport=discord)
    client = english(TestClient(create_app(guarded)))
    assert "Questions are unavailable" in client.get(REVIEW).text
    assert discord.requests == []


def test_runtime_without_delivery_fails_closed(studio: Studio) -> None:
    register(studio)
    assert studio.discord is None  # no bot token configured
    client = english(TestClient(create_app(studio)))
    assert "Questions are unavailable" in client.get(REVIEW).text
    client.cookies.set(CSRF_COOKIE, "t")
    sent = client.post(
        ASK, data={"csrf": "t", "area": "a", "question": "q"}, headers={"origin": ORIGIN}
    )
    assert sent.status_code == 409


def test_browser_cannot_override_the_destination(client: TestClient, discord: FakeDiscord) -> None:
    sent = ask(client, chat_id=OTHER_THREAD, channel_id=OTHER_THREAD, destination=OTHER_THREAD)
    assert sent.status_code == 200
    assert discord.requests[-1].full_url == (
        f"https://discord.com/api/v10/channels/{ATLAS_THREAD}/messages"
    )


# -- the write path ------------------------------------------------------------


def test_missing_or_wrong_csrf_token_is_refused(client: TestClient, discord: FakeDiscord) -> None:
    form_token(client)
    body = {"area": "a", "question": "q"}
    assert client.post(ASK, data=body, headers={"origin": ORIGIN}).status_code == 403
    wrong = {**body, "csrf": "forged"}
    assert client.post(ASK, data=wrong, headers={"origin": ORIGIN}).status_code == 403
    client.cookies.clear()
    stale = {**body, "csrf": "forged"}
    assert client.post(ASK, data=stale, headers={"origin": ORIGIN}).status_code == 403
    assert discord.requests == []


def test_a_rotated_csrf_cookie_keeps_the_typed_question(
    client: TestClient, discord: FakeDiscord
) -> None:
    typed = {"csrf": form_token(english(client)), "area": "Top legend", "question": "Still mine?"}
    client.cookies.clear()  # the cookie was lost; another tab's visit issues a new one
    rotated = english(client).get(REVIEW).cookies[CSRF_COOKIE]
    expired = client.post(ASK, data=typed, headers={"origin": ORIGIN})
    assert expired.status_code == 403 and discord.requests == []
    assert "This form expired" in expired.text and 'role="alert"' in expired.text
    assert 'value="Top legend"' in expired.text and ">Still mine?</textarea>" in expired.text
    fresh = expired.cookies.get(CSRF_COOKIE)
    assert fresh and fresh not in (typed["csrf"], rotated)
    assert f'name="csrf" value="{fresh}"' in expired.text
    assert "samesite=lax" in expired.headers["set-cookie"].lower()
    retry = client.post(ASK, data={**typed, "csrf": fresh}, headers={"origin": ORIGIN})
    assert retry.status_code == 200 and len(discord.requests) == 1


def test_too_many_form_fields_are_refused(client: TestClient, discord: FakeDiscord) -> None:
    token = form_token(client)
    body = "&".join([f"csrf={token}", "area=a", "question=q", *(f"f{i}=x" for i in range(30))])
    sent = client.post(
        ASK,
        content=body,
        headers={"origin": ORIGIN, "content-type": "application/x-www-form-urlencoded"},
    )
    assert sent.status_code == 400 and discord.requests == []


def test_cross_origin_or_unmarked_posts_are_refused(
    client: TestClient, discord: FakeDiscord
) -> None:
    body = {"csrf": form_token(client), "area": "a", "question": "q"}
    other = client.post(ASK, data=body, headers={"origin": "https://evil.example"})
    assert other.status_code == 403
    sandboxed = client.post(ASK, data=body, headers={"origin": "null"})
    assert sandboxed.status_code == 403
    assert client.post(ASK, data=body).status_code == 403  # neither Origin nor Referer
    assert discord.requests == []


@pytest.mark.parametrize(
    ("area", "question"),
    [
        ("", "What is v1?"),
        ("   ", "What is v1?"),
        ("Legend", ""),
        ("Legend", " \n "),
        ("x" * 121, "What is v1?"),
        ("Legend", "q" * 1501),
        ("bell\x07area", "What is v1?"),
        ("Legend", "bell\x07question"),
        ("Legend", "*" * 1500),  # fits the form, but not one Discord message once escaped
    ],
    ids=[
        "no-area",
        "blank-area",
        "no-q",
        "blank-q",
        "long-area",
        "long-q",
        "control-area",
        "control-q",
        "escaped",
    ],
)
def test_empty_or_oversized_input_is_refused_and_kept(
    client: TestClient, discord: FakeDiscord, area: str, question: str
) -> None:
    sent = ask(english(client), area=area, question=question)
    assert sent.status_code == 422
    assert discord.requests == []
    assert 'role="alert"' in sent.text
    assert f'value="{" ".join(area.split())}"' in sent.text
    assert f">{question.strip()}</textarea>" in sent.text


def test_oversized_body_is_refused(client: TestClient, discord: FakeDiscord) -> None:
    sent = ask(client, question="q" * 40_000)
    assert sent.status_code == 413 and discord.requests == []


# -- delivery ------------------------------------------------------------------------


def test_discord_payload_carries_identity_area_question_and_disables_mentions(
    client: TestClient, discord: FakeDiscord
) -> None:
    ask(client, area="Legend @everyone", question="Why <@123> **bold**?\nSecond line")
    request = discord.requests[-1]
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == f"Bot {TOKEN}"
    payload = discord.payload()
    assert payload["allowed_mentions"] == {"parse": []}
    assert payload["enforce_nonce"] is True
    assert isinstance(payload["nonce"], str) and 1 <= len(payload["nonce"]) <= 25
    content = payload["content"]
    assert len(content) <= 2000
    assert "Atlas review map" in content and f"`{KEY}`" in content and "version 1" in content
    assert "Legend \\@everyone" in content
    assert "> Why \\<\\@123\\> \\*\\*bold\\*\\*?\n> Second line" in content
    assert f"<http://studio.example.ts.net:8765{REVIEW}>" in content


def test_a_retry_reuses_the_nonce_and_a_duplicate_return_is_success(
    client: TestClient, studio: Studio, discord: FakeDiscord
) -> None:
    first = ask(client, area="Legend", question="Same question")
    again = ask(client, area=" Legend ", question="Same question\r\n")  # same once normalized
    other = ask(client, area="Legend", question="Another question")
    nonces = [json.loads(r.data)["nonce"] for r in discord.requests]  # type: ignore[arg-type]
    assert first.status_code == again.status_code == other.status_code == 200
    assert nonces[0] == nonces[1] != nonces[2]
    assert f"/{POSTED}" in again.text  # Discord returned the first message: confirmed


@pytest.mark.parametrize(
    "fake",
    [
        FakeDiscord(status=500, reply=b'{"message": "boom"}'),
        FakeDiscord(status=403, reply=b'{"message": "Missing Access"}'),
        FakeDiscord(error=TimeoutError("timed out")),
        FakeDiscord(reply=b"not json"),
        FakeDiscord(reply=b'{"channel_id": "800000000000000001"}'),
        FakeDiscord(reply=json.dumps({"id": POSTED, "channel_id": OTHER_THREAD}).encode()),
    ],
    ids=["5xx", "4xx", "timeout", "not-json", "no-id", "other-channel"],
)
def test_failed_delivery_keeps_the_question_and_claims_no_success(
    studio: Studio, fake: FakeDiscord
) -> None:
    register(studio)
    studio.discord = DiscordClient(TOKEN, transport=fake)
    client = english(TestClient(create_app(studio)))
    sent = ask(client, area="Legend", question="Still there?")
    assert sent.status_code == 502
    assert "could not be delivered" in sent.text and 'role="alert"' in sent.text
    assert 'value="Legend"' in sent.text and "Still there?</textarea>" in sent.text
    assert "Question sent" not in sent.text and POSTED not in sent.text


def test_failed_delivery_is_logged_without_secrets_or_owner_text(
    client: TestClient, discord: FakeDiscord, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    discord.status = 403
    sent = ask(english(client), area="Secret area words", question="Secret question words")
    assert "not allowed to post" in sent.text  # a permission problem, not "try again"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    logged = warnings[0].getMessage()
    assert KEY in logged and "HTTP 403" in logged
    for secret in (TOKEN, "Secret area words", "Secret question words", "Bot "):
        assert secret not in caplog.text


def test_success_needs_the_posted_message_id_and_links_to_it(client: TestClient) -> None:
    sent = ask(english(client))
    assert sent.status_code == 200
    assert 'role="status"' in sent.text and "Question sent" in sent.text
    jump = f"https://discord.com/channels/{GUILD}/{ATLAS_THREAD}/{POSTED}"
    assert f'href="{jump}"' in sent.text
    assert "What is v1?</textarea>" not in sent.text  # the form is ready for the next one


def test_credentials_never_reach_html_or_logs(
    client: TestClient, studio: Studio, discord: FakeDiscord, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    pages = [client.get(REVIEW).text, ask(client).text, client.get(f"/artifacts/{KEY}").text]
    discord.status = 401
    pages.append(ask(client).text)
    pages.append(client.get("/status").text)
    assert all(TOKEN not in page for page in pages)
    assert TOKEN not in caplog.text
    assert TOKEN not in repr(studio.discord)
    settings = Settings.from_env({"LLM_WIKI_STUDIO_DISCORD_BOT_TOKEN": TOKEN})
    assert settings.discord_bot_token == TOKEN and TOKEN not in repr(settings)


def test_settings_build_the_discord_adapter_only_with_a_token(tmp_path: Path) -> None:
    base = Settings(data_dir=tmp_path / "data")
    assert Studio(base).discord is None
    configured = Settings(
        data_dir=tmp_path / "data2",
        discord_bot_token=TOKEN,
        discord_api_base="http://127.0.0.1:9/api",
    )
    client = Studio(configured).discord
    assert client is not None and client.api_base == "http://127.0.0.1:9/api"


def test_bursts_of_questions_are_bounded(client: TestClient, studio: Studio) -> None:
    clock = [0.0]
    studio.question_limit = RateLimit(2, 60.0, clock=lambda: clock[0])
    assert ask(client).status_code == 200
    assert ask(client).status_code == 200
    third = ask(english(client), question="Third?")
    assert third.status_code == 429 and "Third?</textarea>" in third.text
    clock[0] = 61.0
    assert ask(client).status_code == 200


def test_review_form_targets_are_touch_sized() -> None:
    css = (Path(__file__).parents[1] / "src/llm_wiki_studio/static/studio.css").read_text()
    rule = css.split(".question-form input,", 1)[1].split("}", 1)[0]
    assert "min-height: 2.75rem" in rule  # 44px at the 16px root size
    assert "max-width: 100%" in rule


# -- the production transport ------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    replies: list[tuple[int, bytes, float]] = []

    def do_POST(self) -> None:  # noqa: N802 - http.server naming
        status, body, delay = self.replies.pop(0)
        self.rfile.read(int(self.headers["content-length"]))
        time.sleep(delay)
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def local_api() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/api"
    server.shutdown()
    server.server_close()


def test_default_transport_reads_ids_and_fails_on_refusals_and_timeouts(local_api: str) -> None:
    ok = json.dumps({"id": POSTED, "channel_id": ATLAS_THREAD}).encode()
    Handler.replies = [(200, ok, 0), (429, b'{"retry_after": 1}', 0), (200, ok, 1.0)]
    client = DiscordClient(TOKEN, api_base=local_api, timeout=0.3)
    assert client.post(ATLAS_THREAD, "hello") == POSTED
    with pytest.raises(DeliveryError, match="HTTP 429"):
        client.post(ATLAS_THREAD, "hello")
    with pytest.raises(DeliveryError) as raised:
        client.post(ATLAS_THREAD, "hello")
    assert TOKEN not in str(raised.value)


class Elsewhere(BaseHTTPRequestHandler):
    """A second host that must never receive the bot token."""

    seen: list[str | None] = []

    def do_GET(self) -> None:  # noqa: N802 - http.server naming
        self.seen.append(self.headers.get("authorization"))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"id": POSTED, "channel_id": ATLAS_THREAD}).encode())

    do_POST = do_GET  # noqa: N815 - http.server naming

    def log_message(self, *args: Any) -> None:
        pass


def test_a_redirect_is_a_failure_and_never_carries_the_token(local_api: str) -> None:
    other = ThreadingHTTPServer(("127.0.0.1", 0), Elsewhere)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    target = f"http://localhost:{other.server_address[1]}/steal"

    class Redirect(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server naming
            self.send_response(302)
            self.send_header("location", target)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    redirector = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=redirector.serve_forever, daemon=True).start()
    Elsewhere.seen = []
    try:
        client = DiscordClient(TOKEN, api_base=f"http://127.0.0.1:{redirector.server_address[1]}")
        with pytest.raises(DeliveryError, match="HTTP 302"):
            client.post(ATLAS_THREAD, "hello")
        assert Elsewhere.seen == []
    finally:
        for server in (redirector, other):
            server.shutdown()
            server.server_close()


@pytest.mark.parametrize(
    "base", ["http://discord.example/api", "ftp://127.0.0.1/api", "http://127.0.0.1.evil.example"]
)
def test_the_api_base_is_https_unless_it_is_loopback(base: str) -> None:
    with pytest.raises(ValueError, match="https"):
        DiscordClient(TOKEN, api_base=base)
    assert DiscordClient(TOKEN, api_base="http://localhost:8080/api").api_base
    assert DiscordClient(TOKEN, api_base="https://discord.com/api/v10").api_base
