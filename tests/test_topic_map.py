import re
from datetime import UTC, datetime, timedelta

from llm_wiki_studio.models import (
    Artifact,
    Evidence,
    KnowledgeItem,
    SourceRef,
    Topic,
    stable_id,
)
from llm_wiki_studio.topic_map import (
    KnowledgeMap,
    build_map,
    build_topic_map,
    fit_label,
    source_anchor,
)

AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def topic(topic_id: str, title: str) -> Topic:
    return Topic(
        id=topic_id,
        title=title,
        source_title=title,
        platform="discord",
        chat_id=None,
        chat_name=None,
        started_at=AT,
        last_message_at=AT,
        created_at=AT,
        updated_at=AT,
        synced_at=AT,
        content_hash="x",
    )


def artifact(key: str, title: str) -> Artifact:
    return Artifact(
        id=key,
        title=title,
        source_type="hermes",
        created_at=AT,
        updated_at=AT,
        current_version=1,
        current_hash="x",
    )


A = topic("t-a", "Atlas storage plan")
B = topic("t-b", "Atlas retention review")
C = topic("t-c", "Atlas storage budget")  # shares keywords with A, but no artifact
X = artifact("shared-diagram", "Storage diagram")
Y = artifact("budget-chart", "Budget chart")
Z = artifact("loose-sketch", "Loose sketch")


def edges(kmap: KnowledgeMap) -> set[tuple[str, str]]:
    return {(e.topic_id, e.artifact_id) for e in kmap.edges}


def test_one_topic_and_one_artifact_form_a_linked_pair() -> None:
    kmap = build_map([(A, [X])], [X])
    assert [(n.kind, n.id, n.href) for n in kmap.nodes] == [
        ("topic", "t-a", "/topics/t-a"),
        ("artifact", "shared-diagram", "/artifacts/shared-diagram"),
    ]
    assert edges(kmap) == {("t-a", "shared-diagram")}
    assert len(kmap.clusters) == 1


def test_a_single_topic_without_artifacts_is_still_drawn() -> None:
    kmap = build_map([(A, [])], [])
    assert [n.id for n in kmap.nodes] == ["t-a"]
    assert kmap.edges == []
    assert kmap.height > 0


def test_topics_connect_only_through_a_shared_artifact() -> None:
    kmap = build_map([(A, [X]), (B, [X]), (C, [Y])], [X, Y, Z])
    assert edges(kmap) == {
        ("t-a", "shared-diagram"),
        ("t-b", "shared-diagram"),
        ("t-c", "budget-chart"),
    }
    clusters = [
        ([t.id for t, _ in c.topics], [a.id for a, _ in c.artifacts]) for c in kmap.clusters
    ]
    # A and C share words, never an artifact: they stay in separate clusters.
    assert clusters == [
        (["t-a", "t-b"], ["shared-diagram"]),
        (["t-c"], ["budget-chart"]),
        ([], ["loose-sketch"]),
    ]
    shared = kmap.clusters[0].artifacts[0]
    assert [t.id for t in shared[1]] == ["t-a", "t-b"]


def test_links_to_unknown_records_are_ignored() -> None:
    kmap = build_map([(A, [X])], [])  # the artifact list is authoritative for artifact nodes
    assert edges(kmap) == set()
    assert [n.id for n in kmap.nodes] == ["t-a"]


def test_layout_is_deterministic_and_non_overlapping() -> None:
    linked = [(A, [X, Y]), (B, [X]), (C, [])]
    first = build_map(linked, [X, Y, Z])
    assert build_map(linked, [Z, Y, X]) == first  # artifact input order does not matter
    assert build_map(linked, [X, Y, Z]) == first
    for kind in ("topic", "artifact"):
        ys = sorted(n.y for n in first.nodes if n.kind == kind)
        assert all(b - a >= first.node_height for a, b in zip(ys, ys[1:], strict=False))
    for n in first.nodes:
        assert n.x >= 0 and n.x + first.node_width <= first.width
        assert n.y >= 0 and n.y + first.node_height <= first.height


def test_labels_fit_their_box_but_titles_stay_whole() -> None:
    long_ja = "保存されたアーティファクトの版管理と検索性についての長い議論"
    kmap = build_map([(topic("t-j", long_ja), [])], [])
    node = kmap.nodes[0]
    assert node.title == long_ja
    assert node.label.endswith("…") and long_ja.startswith(node.label[:-1])
    assert fit_label("Short title") == "Short title"
    assert len(fit_label("x" * 80)) < 30


# -- Topic detail: the topic above its most recent current statements ----------

T = topic("t-k", "Atlas storage plan")


def ev(uid: str, session: str = "s1") -> Evidence:
    """A synthetic evidence row whose id follows the stock's (session, uid) identity."""
    return Evidence(
        id=stable_id("ev", session, uid),
        topic_id="t-k",
        role="user",
        speaker="Robin",
        text=f"Message {uid}",
        source=SourceRef(session_id=session, message_uid=uid, timestamp=AT),
        content_hash="x",
        ingested_at=AT,
    )


def link(row: Evidence) -> str:
    return f"/topics/t-k/sources#{source_anchor(row.id)}"


EVIDENCE = [ev(f"m{i}") for i in range(20)]


def item(
    n: int, kind: str = "knowledge", *, sources: list[str] | None = None, **extra: object
) -> KnowledgeItem:
    return KnowledgeItem.model_validate(
        {
            "id": f"k{n:02d}",
            "kind": kind,
            "statement": f"Statement {n}",
            "source_message_uids": [f"m{n}"] if sources is None else sources,
            "valid_from": AT + timedelta(hours=n),
            **extra,
        }
    )


def with_items(*items: KnowledgeItem) -> Topic:
    return T.model_copy(update={"knowledge": list(items)})


def test_topic_map_without_current_items_is_empty() -> None:
    tmap = build_topic_map(with_items(), EVIDENCE)
    assert tmap.items == [] and tmap.more == 0


def test_topic_map_shows_one_item_linked_to_its_source() -> None:
    tmap = build_topic_map(with_items(item(1)), EVIDENCE)
    assert [n.item.statement for n in tmap.items] == ["Statement 1"]
    assert tmap.items[0].href == link(EVIDENCE[1])
    assert tmap.more == 0


def test_topic_map_shows_exactly_six_without_a_remainder() -> None:
    tmap = build_topic_map(with_items(*(item(n) for n in range(6))), EVIDENCE)
    assert len(tmap.items) == 6 and tmap.more == 0


def test_topic_map_keeps_the_most_recent_six_current_items_in_order() -> None:
    historical = item(19, valid_to=AT)  # the newest record, but no longer current
    items = [item(n) for n in (7, 0, 5, 2, 1, 6, 3, 4)] + [historical]
    tmap = build_topic_map(with_items(*items), EVIDENCE)
    assert [n.item.id for n in tmap.items] == ["k02", "k03", "k04", "k05", "k06", "k07"]
    assert tmap.more == 2
    assert tmap.more_href == "#current-knowledge"
    assert build_topic_map(with_items(*reversed(items)), EVIDENCE) == tmap  # input order is moot


def test_topic_map_breaks_equal_times_by_stable_id() -> None:
    same = [item(n).model_copy(update={"valid_from": AT}) for n in range(8)]
    tmap = build_topic_map(with_items(*reversed(same)), EVIDENCE)
    assert [n.item.id for n in tmap.items] == [f"k{n:02d}" for n in range(2, 8)]


def test_topic_map_carries_the_three_kinds() -> None:
    kinds = ["decision", "knowledge", "open-question"]
    tmap = build_topic_map(with_items(*(item(n, k) for n, k in enumerate(kinds))), EVIDENCE)
    assert [n.item.kind for n in tmap.items] == kinds


def test_topic_map_links_only_to_real_source_messages() -> None:
    hostile = '"><script>alert(1)</script>'
    rows = [ev("m3"), ev("m4"), ev(hostile)]
    tmap = build_topic_map(
        with_items(
            item(1, sources=["gone", hostile, "m3", "m4", "m3"]),
            item(2, sources=[]),
            item(3, sources=["gone"]),
        ),
        rows,
    )
    first, empty, missing = tmap.items
    assert first.sources == [link(rows[2]), link(rows[0]), link(rows[1])]
    assert first.href == first.sources[0]
    for node in (empty, missing):
        assert node.sources == [] and node.href == "/topics/t-k/sources"
    assert all(re.fullmatch(r"msg_[0-9a-f]{16}", source_anchor(r.id)) for r in rows)


def test_a_uid_shared_by_two_sessions_links_to_both_rows() -> None:
    rows = [ev("m3", "s1"), ev("m4", "s1"), ev("m3", "s2")]
    tmap = build_topic_map(with_items(item(1, sources=["m3", "m4"])), rows)
    (node,) = tmap.items
    assert node.sources == [link(rows[0]), link(rows[2]), link(rows[1])]
    assert node.href == link(rows[0])
    assert len({source_anchor(r.id) for r in rows}) == 3  # one distinct anchor per row


def test_topic_map_is_vertical_and_fits_its_box() -> None:
    long_ja = "保存されたアーティファクトの版管理と検索性についての非常に長い決定事項の記述です"
    items = [item(n) for n in range(7)] + [item(9).model_copy(update={"statement": long_ja})]
    tmap = build_topic_map(with_items(*items), EVIDENCE)
    ys = [n.y for n in tmap.items]
    assert ys == sorted(ys) and all(
        b - a >= tmap.item_height for a, b in zip(ys, ys[1:], strict=False)
    )
    assert tmap.more_y >= ys[-1] + tmap.item_height
    assert tmap.more_y + tmap.item_height <= tmap.height
    assert tmap.items[-1].item.statement == long_ja
    assert tmap.items[-1].label.endswith("…") and long_ja.startswith(tmap.items[-1].label[:-1])
