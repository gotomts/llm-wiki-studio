from pathlib import Path

import pytest

from llm_wiki_studio.artifacts import (
    ArtifactError,
    ArtifactInput,
    ArtifactIntegrityError,
    ArtifactRepository,
)
from llm_wiki_studio.models import SourceRef
from llm_wiki_studio.store import RecordStore
from llm_wiki_studio.wiki import WikiProjection

V1 = b"<!DOCTYPE html><html><body><svg><text>Atlas map v1</text></svg></body></html>"
V2 = b"<!DOCTYPE html><html><body><svg><text>Atlas map v2</text></svg></body></html>"


@pytest.fixture
def repo(tmp_path: Path) -> ArtifactRepository:
    return ArtifactRepository(
        RecordStore(tmp_path / "studio.db"),
        WikiProjection(tmp_path / "vault"),
        tmp_path / "artifacts",
        max_bytes=4096,
    )


def item(html: bytes = V1, **overrides: object) -> ArtifactInput:
    fields: dict[str, object] = {
        "key": "atlas-architecture",
        "title": "Atlas architecture",
        "description": "How Atlas memory flows",
        "html": html,
        "topic_ids": ["discord-800000000000000001"],
        "source": SourceRef(session_id="20260101_090000_abc12345", platform="discord"),
        "source_type": "hermes",
    }
    fields.update(overrides)
    return ArtifactInput.model_validate(fields)


def test_first_registration_creates_version_one(repo: ArtifactRepository) -> None:
    result = repo.register(item())
    assert result.status == "created"
    assert result.artifact.id == "atlas-architecture"
    assert result.artifact.current_version == 1
    assert result.version.version == 1
    assert result.artifact.topic_ids == ["discord-800000000000000001"]
    assert result.artifact.sources[0].session_id == "20260101_090000_abc12345"
    assert repo.content("atlas-architecture", 1) == V1


def test_identical_html_is_idempotent(repo: ArtifactRepository) -> None:
    repo.register(item())
    again = repo.register(item())
    assert again.status == "unchanged"
    assert again.version.version == 1
    assert len(repo.versions("atlas-architecture")) == 1
    assert len(repo.all()) == 1


def test_changed_html_creates_next_immutable_version(repo: ArtifactRepository) -> None:
    first = repo.register(item())
    second = repo.register(item(V2, title="Atlas architecture (revised)"))
    assert second.status == "new-version"
    assert second.artifact.current_version == 2
    assert second.artifact.title == "Atlas architecture (revised)"
    versions = repo.versions("atlas-architecture")
    assert [v.version for v in versions] == [1, 2]
    assert versions[0] == first.version  # the earlier record is untouched
    assert repo.content("atlas-architecture", 1) == V1
    assert repo.content("atlas-architecture", 2) == V2
    # Repeating the current HTML is idempotent.
    assert repo.register(item(V2)).status == "unchanged"
    assert len(repo.versions("atlas-architecture")) == 2


def test_reverting_to_earlier_html_appends_a_new_current_version(
    repo: ArtifactRepository,
) -> None:
    repo.register(item(V1))
    repo.register(item(V2))
    reverted = repo.register(item(V1))  # A -> B -> A
    assert reverted.status == "new-version"
    assert reverted.artifact.current_version == 3
    assert [v.version for v in repo.versions("atlas-architecture")] == [1, 2, 3]
    assert repo.content("atlas-architecture", 3) == V1
    assert repo.content("atlas-architecture", 2) == V2


def test_reregistration_links_additional_topics(repo: ArtifactRepository) -> None:
    repo.register(item())
    result = repo.register(item(topic_ids=["discord-800000000000000002"]))
    assert result.artifact.topic_ids == [
        "discord-800000000000000001",
        "discord-800000000000000002",
    ]


def test_content_is_copied_into_the_data_directory(
    repo: ArtifactRepository, tmp_path: Path
) -> None:
    result = repo.register(item())
    stored = tmp_path / "artifacts" / "atlas-architecture" / result.version.filename
    assert stored.read_bytes() == V1


@pytest.mark.parametrize(
    "key", ["../escape", "a/b", "Upper", "", "-leading", "trailing-", "x" * 81, "dot.dot"]
)
def test_unsafe_keys_are_refused(repo: ArtifactRepository, key: str) -> None:
    with pytest.raises(ArtifactError):
        repo.register(item(key=key))


@pytest.mark.parametrize(
    "html",
    [
        b"",
        b"plain text, not html",
        b"<!DOCTYPE html>\x00<html></html>",
        "<!DOCTYPE html><p>caf\u00e9</p>".encode("latin-1"),
        b"<!DOCTYPE html>" + b"x" * 5000,
    ],
)
def test_bad_or_oversized_content_is_refused(repo: ArtifactRepository, html: bytes) -> None:
    with pytest.raises(ArtifactError):
        repo.register(item(html))
    assert repo.all() == []


def test_unknown_versions_are_absent(repo: ArtifactRepository) -> None:
    repo.register(item())
    assert repo.content("atlas-architecture", 2) is None
    assert repo.content("../etc", 1) is None
    assert repo.get("missing") is None


def test_tampered_stored_content_is_refused(repo: ArtifactRepository, tmp_path: Path) -> None:
    result = repo.register(item())
    stored = tmp_path / "artifacts" / "atlas-architecture" / result.version.filename
    stored.write_bytes(V1.replace(b"v1", b"XX"))  # same size, different bytes
    with pytest.raises(ArtifactIntegrityError):
        repo.content("atlas-architecture", 1)
