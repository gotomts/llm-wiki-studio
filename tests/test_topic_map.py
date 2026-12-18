from datetime import UTC, datetime

from llm_wiki_studio.models import Artifact, Topic
from llm_wiki_studio.topic_map import KnowledgeMap, build_map, fit_label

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
