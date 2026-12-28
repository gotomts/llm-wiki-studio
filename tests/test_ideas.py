"""Ideas: uncommitted proposals, stored apart from the wiki and never promoted into it.

Driven through the supported interfaces (web, CLI, MCP) and the stored rows.
"""

import json
import re
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from llm_wiki_studio import cli, health, i18n
from llm_wiki_studio.artifacts import ArtifactInput
from llm_wiki_studio.backup import BackupError, export, restore, snapshot
from llm_wiki_studio.config import Settings
from llm_wiki_studio.questions import CSRF_COOKIE
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.web import create_app
from tests.conftest import FakeHermes, with_settings
from tests.synthetic import ATLAS_THREAD, GUILD, OTHER_THREAD, atlas_messages
from tests.synthetic import session as hermes_session
from tests.test_mcp_server import capture_args, server_env, session

ORIGIN = {"origin": "http://testserver"}
TOPIC = f"discord-{ATLAS_THREAD}"
MARK = "plumbago"  # a word only Ideas contain
MESSAGE = "900000000000000042"
JUMP = f"https://discord.com/channels/{GUILD}/{ATLAS_THREAD}/{MESSAGE}"
SOURCE = {
    "session_id": "20260101_090000_abc12345",
    "message_uid": "m42",
    "platform": "discord",
    "speaker": "Robin <b>",
    "speaker_id": "700000000000000001",
    "chat_id": ATLAS_THREAD,
    "platform_message_id": MESSAGE,
    "url": JUMP,
    "timestamp": "2026-12-01T09:30:00Z",
}
SOURCE_FLAGS = (
    *("--session-id", SOURCE["session_id"], "--message-uid", "m42", "--platform", "discord"),
    *("--chat-id", ATLAS_THREAD, "--message-id", MESSAGE, "--source-url", JUMP),
    *("--source-at", "2026-12-01T18:30:00+09:00"),
    *("--speaker", SOURCE["speaker"], "--speaker-id", SOURCE["speaker_id"]),
)
SPEAKER = (SOURCE["speaker"], SOURCE["speaker_id"])
Run = Callable[..., Any]


@pytest.fixture
def run(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Run:
    """Run one CLI command that must succeed; its printed JSON."""
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, env=None: settings))

    def invoke(*argv: str) -> Any:
        assert cli.main(list(argv)) == 0, capsys.readouterr().err
        return json.loads(capsys.readouterr().out)

    return invoke


@pytest.fixture
def client(studio: Studio) -> TestClient:
    return TestClient(create_app(studio))


def linked(studio: Studio) -> None:
    """One synchronized topic and one artifact to relate Ideas to."""
    studio.sync()
    html = b"<!DOCTYPE html><html><body>map</body></html>"
    studio.stock.artifacts.register(ArtifactInput(key="atlas-map", title="Atlas map", html=html))


def stored(studio: Studio) -> list[dict[str, Any]]:
    return [json.loads(data) for kind, _, data in studio.stock.store.rows() if kind == "idea"]


def token(client: TestClient, path: str = "/ideas") -> str:
    page = client.get(path)
    assert page.status_code == 200
    return page.text.split('name="csrf" value="', 1)[1].split('"', 1)[0]


def post(client: TestClient, path: str, page: str = "/ideas", **fields: Any) -> Any:
    data = {"csrf": token(client, page), **fields}
    return client.post(path, data=data, headers=ORIGIN, follow_redirects=False)


def create(client: TestClient, **fields: str) -> str:
    """Create an Idea through the owner's form; its detail address."""
    made = post(client, "/ideas", **fields)
    assert made.status_code == 303, made.text
    location = str(made.headers["location"])
    assert re.fullmatch(r"/ideas/[a-z0-9_-]+", location)
    return location


def main_of(page: Any) -> str:
    return unescape(page.text.split("<main", 1)[1].split("</main>", 1)[0])


def entries(page: Any) -> list[str]:
    return re.findall(r'<h3>.*?href="(/ideas/[a-z0-9_-]+)"', main_of(page), re.DOTALL)


# -- the owner's journey on the web ------------------------------------------------


def test_owner_creates_finds_opens_and_moves_ideas_in_japanese(
    client: TestClient, studio: Studio
) -> None:
    general = create(client, title="共有カレンダーの色分け", body="一行目\n二行目")
    scoped = create(client, title="焙煎記録カード", scope="Social Coffee Note")
    page = client.get("/ideas")
    assert entries(page) == [scoped, general]  # newest first
    text = main_of(page)
    assert "未分類" in text and "Social Coffee Note" in text and "受信箱" in text

    detail = main_of(client.get(general))
    assert "共有カレンダーの色分け" in detail and "一行目\n二行目" in detail
    moved = post(client, f"{general}/status", general, status="considering", reason="来月見直す")
    assert (moved.status_code, moved.headers["location"]) == (303, general)
    detail = main_of(client.get(general))
    assert "検討中" in detail and "来月見直す" in detail
    assert entries(client.get("/ideas")) == [general, scoped]  # newest updated first

    kinds = Counter(kind for kind, _, _ in studio.stock.store.rows())
    assert kinds == {"idea": 2}  # nothing else was created
    for action in re.findall(r'<form[^>]*method="post"[^>]*action="([^"]+)"', detail):
        assert action.startswith(general)  # no Issue or implementation action exists


def test_empty_list_explains_that_ideas_are_not_committed_work(client: TestClient) -> None:
    assert "まだアイデアはありません" in main_of(client.get("/ideas"))
    client.cookies.set(i18n.LOCALE_COOKIE, "en")
    text = main_of(client.get("/ideas"))
    assert "No Ideas yet" in text and "not committed work" in text


def test_list_filters_by_status_scope_and_text(client: TestClient) -> None:
    one = create(client, title="Alpha", scope="Harbor App", body=f"needs {MARK}")
    two = create(client, title="Beta", scope="Kelp Site")
    post(client, f"{two}/status", two, status="parked")

    def found(**params: str) -> list[str]:
        return entries(client.get("/ideas", params=params))

    assert found(status="parked") == [two] and found(status="inbox") == [one]
    assert found(scope="harbor") == [one] and found(scope="nowhere") == []
    assert found(q=MARK) == [one] and found(q="kelp") == [two] and found(q="beta") == [two]
    assert found(q="alpha", status="parked") == [] and found(status="", scope="", q="") == [
        two,
        one,
    ]
    assert client.get("/ideas", params={"status": "invented"}).status_code == 422
    client.cookies.set(i18n.LOCALE_COOKIE, "en")
    assert "No Ideas match" in main_of(client.get("/ideas", params={"q": "zzzqqq"}))


def test_edit_changes_content_and_keeps_history(client: TestClient, studio: Studio) -> None:
    path = create(client, title="Draft", body="old", scope="Harbor App")
    before = stored(studio)[0]
    edited = post(client, path, path, title="Final", body="new", scope="")
    assert edited.status_code == 303
    after = stored(studio)[0]
    assert (after["title"], after["body"], after["scope"]) == ("Final", "new", "")
    assert after["history"] == before["history"] and after["created_at"] == before["created_at"]
    assert after["updated_at"] > before["updated_at"]
    assert post(client, path, path, title="Final", body="new", scope="").status_code == 303
    assert stored(studio)[0] == after  # saving no change changes nothing


def test_adopting_records_an_issue_only_when_supplied(client: TestClient, studio: Studio) -> None:
    path = create(client, title="Tide table")
    post(client, f"{path}/status", path, status="adopted", reason="Worth doing", issue="")
    assert stored(studio)[0]["adopted_issue"] is None
    issue = "https://tracker.example/issues/7"
    post(client, f"{path}/status", path, status="adopted", issue=issue)
    record = stored(studio)[0]
    assert record["adopted_issue"] == issue and record["status"] == "adopted"
    assert [(h["status"], h["reason"]) for h in record["history"]] == [
        ("inbox", ""),
        ("adopted", "Worth doing"),
    ]
    assert f'href="{issue}"' in client.get(path).text
    post(client, f"{path}/status", path, status="adopted", issue="javascript:alert(1)")
    assert 'href="javascript' not in client.get(path).text  # a plain reference is only text


def test_stored_text_is_rendered_escaped(client: TestClient) -> None:
    attack = '</textarea><img src=x onerror="alert(1)">'
    path = create(client, title=attack, body=attack, scope=attack)
    post(client, f"{path}/status", path, status="parked", reason=attack, issue=attack)
    for page in (path, "/ideas", "/", f"/search?q={'onerror'}"):
        text = client.get(page).text
        assert "<img src=x" not in text and "&lt;img src=x" in text, page


def ticked(page: Any, name: str) -> list[str]:
    """The ids whose checkbox is ticked in the related-records form."""
    boxes = re.findall(rf'<input type="checkbox" name="{name}" value="([^"]+)"([^>]*)>', page.text)
    return [value for value, rest in boxes if "checked" in rest]


def related(studio: Studio) -> tuple[list[str], list[str]]:
    record = stored(studio)[0]
    return record["topic_ids"], record["artifact_ids"]


def two_of_each(studio: Studio, fake_hermes: FakeHermes) -> tuple[str, str]:
    """A second synchronized topic and a second artifact; the topic ids."""
    sessions = [
        hermes_session("20260101_090000_abc12345", title="Atlas", messages=atlas_messages()),
        hermes_session(
            "20260102_090000_abc12345",
            title="Kelp",
            thread=OTHER_THREAD,
            thread_name="Kelp thread",
            messages=atlas_messages(),
        ),
    ]
    fake_hermes.write(sessions)
    wide = with_settings(studio, sync_chat_ids=(ATLAS_THREAD, OTHER_THREAD))
    linked(wide)
    html = b"<!DOCTYPE html><html><body>kelp</body></html>"
    studio.stock.artifacts.register(ArtifactInput(key="kelp-map", title="Kelp map", html=html))
    return TOPIC, f"discord-{OTHER_THREAD}"


def test_owner_adds_changes_and_clears_related_records(
    client: TestClient, studio: Studio, fake_hermes: FakeHermes
) -> None:
    first, second = two_of_each(studio, fake_hermes)
    path = create(client, title="Tide table", body="kept", scope="Harbor")
    page = client.get(path)
    form = page.text.split(f'action="{path}/links"', 1)[1].split("</form>", 1)[0]
    assert "Atlas map" in form and "Kelp map" in form and first in form and second in form
    assert ticked(page, "topic") == ticked(page, "artifact") == []
    assert set(re.findall(r'<input type="([a-z]+)"', form)) == {"hidden", "checkbox"}  # no URL

    def save(**chosen: Any) -> Any:
        return post(client, f"{path}/links", path, **chosen)

    added = save(topic=first, artifact=["kelp-map", "atlas-map"])
    assert (added.status_code, added.headers["location"]) == (303, path)
    assert related(studio)[0] == [first] and set(related(studio)[1]) == {"atlas-map", "kelp-map"}
    page = client.get(path)
    assert ticked(page, "topic") == [first] and len(ticked(page, "artifact")) == 2
    before = stored(studio)[0]
    assert save(topic=first, artifact=["atlas-map", "kelp-map"]).status_code == 303
    assert stored(studio)[0] == before  # the same choice in another order is no change

    assert save(topic=second, artifact="kelp-map").status_code == 303
    assert related(studio) == ([second], ["kelp-map"])
    assert f'href="/topics/{second}"' in client.get(path).text
    assert save().status_code == 303  # nothing ticked clears both
    record = stored(studio)[0]
    assert related(studio) == ([], []) and record["history"] == before["history"]
    assert (record["title"], record["body"], record["scope"]) == ("Tide table", "kept", "Harbor")


def test_refused_related_records_keep_the_choice_and_the_authority(
    client: TestClient, studio: Studio, fake_hermes: FakeHermes
) -> None:
    first, second = two_of_each(studio, fake_hermes)
    path = create(client, title="Tide table")
    assert post(client, f"{path}/links", path, topic=first).status_code == 303
    before = stored(studio)
    many = [second, *(f"discord-{n}" for n in range(30))]
    for topics, artifact in (([second, "discord-<gone>"], "kelp-map"), (many, "kelp-map")):
        refused = post(client, f"{path}/links", path, topic=topics, artifact=artifact)
        assert refused.status_code == 422 and 'role="alert"' in refused.text
        assert ticked(refused, "topic") == [second] and ticked(refused, "artifact") == ["kelp-map"]
        assert stored(studio) == before
    named = post(client, f"{path}/links", path, topic="discord-<gone>")
    assert "discord-&lt;gone&gt;" in named.text and "discord-<gone>" not in named.text
    gone = post(client, f"{path}/links", path, artifact="gone-map")
    assert gone.status_code == 422 and "gone-map" in gone.text

    chosen = {"topic": second, "artifact": "kelp-map"}
    stale = client.post(f"{path}/links", data={**chosen, "csrf": "wrong"}, headers=ORIGIN)
    assert stale.status_code == 403 and ticked(stale, "topic") == [second]
    assert ticked(stale, "artifact") == ["kelp-map"] and f'next={path}"' in stale.text
    good = {**chosen, "csrf": token(client)}
    for headers in ({"origin": "https://evil.example"}, {}):
        assert client.post(f"{path}/links", data=good, headers=headers).status_code == 403
    assert stored(studio) == before


# -- refused mutations keep the typed text and the authority -----------------------


@pytest.mark.parametrize(
    "fields",
    [
        {"title": "  ", "body": "kept body", "scope": "kept scope"},
        {"title": "t" * 201, "body": "kept body", "scope": "kept scope"},
        {"title": "ok", "body": "kept body" + "本" * 20_000, "scope": "kept scope"},
        {"title": "ok", "body": "kept body", "scope": "kept scope" + "s" * 200},
        {"title": "bad\x00title", "body": "kept body", "scope": "kept scope"},
    ],
)
def test_invalid_input_is_refused_and_kept(
    client: TestClient, studio: Studio, fields: dict[str, str]
) -> None:
    refused = post(client, "/ideas", **fields)
    assert refused.status_code == 422 and 'role="alert"' in refused.text
    assert fields["body"] in refused.text and fields["scope"] in refused.text
    assert stored(studio) == []
    path = create(client, title="Kept")
    before = stored(studio)
    refused = post(client, path, path, **fields)
    assert refused.status_code == 422 and fields["body"] in refused.text
    assert stored(studio) == before


def test_invalid_status_changes_are_refused_and_kept(client: TestClient, studio: Studio) -> None:
    path = create(client, title="Kept")
    before = stored(studio)
    for fields in (
        {"status": "shipped", "reason": "typed reason", "issue": "typed issue"},
        {"status": "inbox", "reason": "typed reason", "issue": "typed issue"},  # no transition
        {"status": "parked", "reason": "typed reason" + "r" * 2000, "issue": "typed issue"},
    ):
        refused = post(client, f"{path}/status", path, **fields)
        assert refused.status_code == 422 and 'role="alert"' in refused.text
        assert fields["reason"] in refused.text and "typed issue" in refused.text
        assert f'next={path}"' in refused.text  # switching language returns to the Idea
        assert stored(studio) == before


def test_stale_csrf_keeps_typed_text_and_foreign_origins_change_nothing(
    client: TestClient, studio: Studio
) -> None:
    path = create(client, title="Kept")
    before = stored(studio)
    targets: list[tuple[str, dict[str, str]]] = [
        ("/ideas", {"title": "typed title", "body": "typed body"}),
        (path, {"title": "typed title", "body": "typed body"}),
        (f"{path}/status", {"status": "parked", "reason": "typed reason"}),
    ]
    for target, fields in targets:
        for csrf in ("", "wrong"):
            stale = client.post(target, data={**fields, "csrf": csrf}, headers=ORIGIN)
            assert stale.status_code == 403
            assert all(v in stale.text for v in fields.values()), target
        good = {**fields, "csrf": token(client)}
        for headers in ({"origin": "https://evil.example"}, {"origin": "null"}, {}):
            assert client.post(target, data=good, headers=headers).status_code == 403
        huge = client.post(target, data={**good, "body": "x" * 2_000_000}, headers=ORIGIN)
        assert huge.status_code == 413
        client.cookies.delete(CSRF_COOKIE)
        assert client.post(target, data=good, headers=ORIGIN).status_code == 403
        assert stored(studio) == before
    assert client.get("/ideas/none").status_code == 404
    assert post(client, "/ideas/none", title="x").status_code == 404


def test_form_pages_send_their_origin_and_run_no_script(client: TestClient) -> None:
    path = create(client, title="Kept")
    for page in ("/ideas", path):
        response = client.get(page)
        assert response.headers["referrer-policy"] == "same-origin"
        assert "script-src 'none'" in response.headers["content-security-policy"]
        assert "<script" not in response.text
    cookie = client.get("/ideas").headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/ideas" in cookie


# -- CLI and MCP -------------------------------------------------------------------


def test_cli_creates_reads_lists_and_updates_with_exact_provenance(
    run: Run, client: TestClient, studio: Studio
) -> None:
    linked(studio)
    made = run(
        *("idea", "add", "--title", "Tide table", "--body", f"{MARK} view", "--scope", "Harbor"),
        *("--topic", TOPIC, "--artifact", "atlas-map", *SOURCE_FLAGS),
    )
    assert made == stored(studio)[0] == run("idea", "show", made["id"])
    assert made["sources"] == [SOURCE]  # exact, with the same instant in UTC
    assert (made["status"], made["adopted_issue"]) == ("inbox", None)
    assert made["topic_ids"] == [TOPIC] and made["artifact_ids"] == ["atlas-map"]
    page = client.get(f"/ideas/{made['id']}").text
    for part in (JUMP, SOURCE["session_id"], MESSAGE, f"/topics/{TOPIC}", "/artifacts/atlas-map"):
        assert part in page, part
    assert "Robin &lt;b&gt;" in page and SOURCE["speaker_id"] in page and "<b>" not in page

    changed = run(
        *("idea", "update", made["id"], "--status", "adopted", "--reason", "Agreed"),
        *("--issue", "tracker#7", "--topic", ""),
    )
    assert changed["topic_ids"] == [] and changed["artifact_ids"] == ["atlas-map"]
    assert changed["adopted_issue"] == "tracker#7" and changed["title"] == "Tide table"
    assert [h["status"] for h in changed["history"]] == ["inbox", "adopted"]
    assert changed["sources"] == [SOURCE]
    other = run("idea", "add", "--title", "Other")
    assert [i["id"] for i in run("idea", "list")["ideas"]] == [other["id"], made["id"]]
    listed = run("idea", "list", "--query", MARK, "--status", "adopted", "--scope", "harbor")
    assert listed["total"] == 1 and listed["ideas"] == [changed]


def test_an_author_is_stored_only_when_given_and_never_lost(
    run: Run, client: TestClient, studio: Studio, capsys: pytest.CaptureFixture[str]
) -> None:
    unknown = run("idea", "add", "--title", "No author", "--message-id", MESSAGE)
    assert (unknown["sources"][0]["speaker"], unknown["sources"][0]["speaker_id"]) == (None, None)
    client.cookies.set(i18n.LOCALE_COOKIE, "en")
    assert "Author" not in client.get(f"/ideas/{unknown['id']}").text
    grown = run("idea", "update", unknown["id"], *SOURCE_FLAGS)
    assert grown["sources"] == [*unknown["sources"], SOURCE]
    assert run("idea", "update", unknown["id"], *SOURCE_FLAGS) == grown  # the same source once
    renamed = run("idea", "update", unknown["id"], "--title", "Renamed")
    assert renamed["sources"] == grown["sources"]
    detail = main_of(client.get(f"/ideas/{unknown['id']}"))
    assert "Author" in detail and "Author ID" in detail and "Robin <b>" in detail
    for bad in ("  ", "x" * 201, "a\x07b"):
        assert cli.main(["idea", "add", "--title", "x", "--speaker", bad]) == 1
        capsys.readouterr()


def test_records_stored_before_the_author_fields_still_read_and_back_up(
    run: Run, studio: Studio, tmp_path: Path
) -> None:
    made = run("idea", "add", "--title", "Older", "--message-id", MESSAGE)
    row = json.loads(json.dumps(made))
    del row["sources"][0]["speaker"], row["sources"][0]["speaker_id"]
    row["id"] = "idea_older"
    studio.stock.store.put_rows([("idea", "idea_older", json.dumps(row))])
    assert run("idea", "show", "idea_older")["sources"] == made["sources"]
    manifest = export(studio.stock, tmp_path / "backup.tar")
    assert restore(tmp_path / "backup.tar", tmp_path / "restored") == manifest


def test_cli_refuses_unknown_and_invalid_references(
    run: Run, studio: Studio, capsys: pytest.CaptureFixture[str]
) -> None:
    for argv in (
        ["idea", "add", "--title", " "],
        ["idea", "add", "--title", "x", "--topic", "discord-none"],
        ["idea", "add", "--title", "x", "--artifact", "none"],
        ["idea", "add", "--title", "x", "--source-url", "http://chat.example/1"],
        ["idea", "show", "idea_none"],
        ["idea", "update", "idea_none", "--title", "x"],
    ):
        assert cli.main(argv) == 1, argv
        assert "error:" in capsys.readouterr().err
    assert stored(studio) == []


def test_mcp_creates_the_exact_record_the_web_shows_without_capture_or_curation(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    args = {"title": "Tide table", "body": f"{MARK} view", "scope": "Harbor", "sources": [SOURCE]}
    _, (made, listed, extra, bad) = session(
        data,
        ("idea_create", args),
        ("idea_list", {"query": MARK}),
        ("idea_create", {"title": "x", "priority": 1}),
        ("idea_create", {"title": "x", "sources": [{"thread": "unknown field"}]}),
        env=server_env(data, 2),  # automatic curation on, as in production
    )
    assert not made.is_error, made.content
    record = made.structured_content
    assert record["sources"] == [SOURCE] and listed.structured_content["ideas"] == [record]
    assert extra.is_error and bad.is_error
    _, (read, changed, noop, missing) = session(
        data,
        ("idea_read", {"id": record["id"]}),
        ("idea_update", {"id": record["id"], "status": "considering", "reason": "Later"}),
        ("idea_update", {"id": record["id"]}),
        ("idea_read", {"id": "idea_none"}),
    )
    assert read.structured_content == record and missing.is_error
    after = changed.structured_content
    assert after["history"][-1]["reason"] == "Later" and after["body"] == args["body"]
    assert noop.structured_content == after

    assert not (data / "curation.request").exists() and not (data / "curation.log").exists()
    studio = Studio(Settings(data_dir=data, auto_curate=0, allowed_hosts=("testserver",)))
    assert stored(studio) == [after]
    assert {kind for kind, _, _ in studio.stock.store.rows()} == {"idea"}
    page = main_of(TestClient(create_app(studio)).get(f"/ideas/{record['id']}"))
    for part in ("Tide table", MARK, "Harbor", JUMP, MESSAGE, "Later", *SPEAKER):
        assert part in page, part


# -- isolation from the wiki -------------------------------------------------------


def test_idea_text_never_reaches_the_vault_recall_or_curation(
    run: Run, studio: Studio, fake_hermes: FakeHermes
) -> None:
    idea = run("idea", "add", "--title", f"{MARK} harbor", "--body", f"Atlas {MARK}")
    run("idea", "update", idea["id"], "--status", "adopted", "--reason", f"{MARK} yes")
    run(*("capture", "--session-id", "s1", "--turn-id", "t1"), *_turn())
    run("curate")  # by the (fake) Hermes curator, which records its prompt
    assert fake_hermes.prompt.is_file() and MARK not in fake_hermes.prompt.read_text()
    studio.recover()
    for command in ("retrieve", "recall"):
        found = run(command, "Atlas harbor", "--history")  # the Idea's other words
        assert found["results"] and MARK not in json.dumps(found), command
        assert run(command, MARK)["results"] == [], command
    vault = studio.stock.wiki.vault_path
    texts = [p.read_bytes() for p in vault.rglob("*") if p.is_file()]
    assert texts and not any(MARK.encode() in t for t in texts)
    kinds = Counter(kind for kind, _, _ in studio.stock.store.rows())
    assert kinds["idea"] == 1 and kinds["conflict"] == 0
    assert not any(MARK in d for k, _, d in studio.stock.store.rows() if k != "idea")
    assert health.check(studio).status == "ok"


def _turn() -> tuple[str, ...]:
    turn = capture_args()
    return ("--user", f"{turn['user']} The harbor team agreed.", "--assistant", turn["assistant"])


# -- search, home, backup and health -----------------------------------------------


def test_search_labels_ideas_and_leaves_other_results_unchanged(
    client: TestClient, studio: Studio, run: Run
) -> None:
    linked(studio)
    before = client.get("/api/search", params={"q": "Atlas"}).json()
    made = run("idea", "add", "--title", "Atlas tide", "--body", MARK, "--scope", "Quayside")
    after = client.get("/api/search", params={"q": "Atlas"}).json()
    assert after[:-1] == before and before and after[-1]["kind"] == "idea"
    assert after[-1]["idea"] == made
    for query in ("tide", MARK, "quayside"):  # title, body, scope
        for locale, label in (("ja", "アイデア"), ("en", "Idea")):
            client.cookies.set(i18n.LOCALE_COOKIE, locale)
            page = client.get("/search", params={"q": query}).text
            assert f'<span class="result-type result-idea">{label}</span>' in page, query
            assert f"/ideas/{made['id']}" in page


def test_home_counts_ideas_and_shows_them_as_recent(client: TestClient, studio: Studio) -> None:
    linked(studio)
    client.cookies.set(i18n.LOCALE_COOKIE, "en")
    assert "0 Ideas" in client.get("/").text
    path = create(client, title="Tide table")
    page = client.get("/").text
    assert '<a class="stock-kind" href="/ideas"><strong>1 Idea</strong></a>' in page
    assert '<a href="/ideas">Ideas</a>' in page  # primary navigation
    recent = page.split('class="timeline"', 1)[1].split("</ol>", 1)[0]
    assert f'href="{path}">Tide table</a> <span class="kind">Idea</span>' in recent
    assert "1 conversation topic" in page and "1 visual artifact" in page and "0 Wiki" in page


def test_backup_restores_every_field_and_transition_exactly(
    run: Run, studio: Studio, tmp_path: Path
) -> None:
    linked(studio)
    made = run(
        *("idea", "add", "--title", "Tide table", "--body", "a\n\n b", "--scope", "Harbor"),
        *("--topic", TOPIC, "--artifact", "atlas-map", *SOURCE_FLAGS),
    )
    for status in ("considering", "parked", "adopted"):
        run("idea", "update", made["id"], "--status", status, "--reason", f"because {status}")
    full = run("idea", "update", made["id"], "--issue", "tracker#7")
    assert len(full["history"]) == 4
    manifest = export(studio.stock, tmp_path / "backup.tar")
    assert manifest.records["idea"].count == 1
    assert restore(tmp_path / "backup.tar", tmp_path / "restored") == manifest
    copy = Studio(replace(studio.settings, data_dir=tmp_path / "restored"))
    assert stored(copy) == stored(studio) == [full]
    assert full["sources"] == [SOURCE]
    assert snapshot(copy.stock) == manifest
    page = main_of(TestClient(create_app(copy)).get(f"/ideas/{made['id']}"))
    assert all(f"because {s}" in page for s in ("considering", "parked", "adopted"))


def test_health_counts_ideas_and_reports_broken_ones(
    run: Run, client: TestClient, studio: Studio, tmp_path: Path
) -> None:
    made = run("idea", "add", "--title", f"{MARK} idea")
    report = health.authority(studio)
    assert report.status == "ok" and report.records["idea"] == 1
    page = main_of(client.get("/health"))
    assert "アイデア 1 件" in page and MARK not in page
    row = {**made, "topic_ids": ["discord-gone"], "status": "parked"}  # damaged on disk
    studio.stock.store.put_rows([("idea", "idea_broken", json.dumps({**row, "id": "idea_broken"}))])
    assert health.authority(studio).defects == {"idea-history": 1, "idea-reference-missing": 1}
    with pytest.raises(BackupError):
        export(studio.stock, tmp_path / "backup.tar")


def test_every_idea_shell_text_is_translated() -> None:
    folder = Path(sys.modules["llm_wiki_studio"].__file__ or "").parent / "templates"
    text = "".join(
        (folder / name).read_text() for name in ("ideas.html", "idea.html", "_idea_macros.html")
    )
    keys = {m[1] for m in re.findall(r"""_n?\(\s*(["'])(.+?)\1""", text)}
    assert len(keys) > 20 and keys <= set(i18n.JA)
