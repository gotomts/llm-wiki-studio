"""First-class HTML artifacts: stable identity, immutable versions, stored copies."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from llm_wiki_studio.models import (
    Artifact,
    ArtifactSourceType,
    ArtifactVersion,
    SourceRef,
    content_hash,
    utcnow,
)
from llm_wiki_studio.store import RecordStore
from llm_wiki_studio.wiki import WikiProjection

ARTIFACT_KEY = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,78}[a-z0-9])?$")
TOPIC_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,127}$")
HTML_START = re.compile(rb"^\s*(?:<!doctype\s+html|<html[\s>])", re.IGNORECASE)
DEFAULT_MAX_BYTES = 10 * 1024 * 1024


class ArtifactError(ValueError):
    """The artifact registration request is unsafe or malformed."""


class ArtifactIntegrityError(ArtifactError):
    """Stored artifact HTML no longer matches the hash recorded for its version."""


class ArtifactInput(BaseModel):
    key: str
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    html: bytes
    topic_ids: list[str] = []
    source: SourceRef | None = None
    source_type: ArtifactSourceType = "manual"


class RegisterResult(BaseModel):
    status: Literal["created", "new-version", "unchanged"]
    artifact: Artifact
    version: ArtifactVersion


def check_html(html: bytes, max_bytes: int) -> None:
    """Accept only a bounded, UTF-8, NUL-free document that starts as HTML."""
    if not html or len(html) > max_bytes:
        raise ArtifactError(f"artifact HTML must be 1 to {max_bytes} bytes")
    if b"\x00" in html:
        raise ArtifactError("artifact HTML must not contain NUL bytes")
    try:
        html.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ArtifactError("artifact HTML must be UTF-8") from exc
    if not HTML_START.match(html.removeprefix(b"\xef\xbb\xbf")):
        raise ArtifactError("artifact content must start with <!DOCTYPE html> or <html>")


class ArtifactRepository:
    def __init__(
        self,
        store: RecordStore,
        wiki: WikiProjection,
        root: Path,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        self.store = store
        self.wiki = wiki
        self.root = root
        self.max_bytes = max_bytes

    def _path(self, key: str, filename: str) -> Path | None:
        if not ARTIFACT_KEY.fullmatch(key):
            return None
        path = (self.root / key / filename).resolve()
        return path if path.is_relative_to(self.root.resolve()) else None

    def register(self, item: ArtifactInput) -> RegisterResult:
        if not ARTIFACT_KEY.fullmatch(item.key):
            raise ArtifactError(
                "artifact key must be 1-80 lowercase letters, digits or inner hyphens"
            )
        if bad := [t for t in item.topic_ids if not TOPIC_ID.fullmatch(t)]:
            raise ArtifactError(f"invalid topic id {bad[0]!r}")
        check_html(item.html, self.max_bytes)
        digest = content_hash(item.html)
        now = utcnow()
        with self.store.transaction():
            artifact = self.get(item.key)
            versions = self.versions(item.key)
            # Only a repeat of the current HTML is a no-op; returning to an earlier
            # revision is a new edit and appends a version (A -> B -> A is v3).
            known = versions[-1] if artifact and artifact.current_hash == digest else None
            topics = list(
                dict.fromkeys([*(artifact.topic_ids if artifact else []), *item.topic_ids])
            )
            sources = [*(artifact.sources if artifact else [])]
            if item.source and item.source not in sources:
                sources.append(item.source)
            if artifact and known:
                artifact = artifact.model_copy(update={"topic_ids": topics, "sources": sources})
                self.store.put(artifact)
                self.project(artifact)
                return RegisterResult(status="unchanged", artifact=artifact, version=known)
            number = versions[-1].version + 1 if versions else 1
            version = ArtifactVersion(
                id=f"{item.key}@{number}",
                artifact_id=item.key,
                version=number,
                title=item.title,
                content_hash=digest,
                size_bytes=len(item.html),
                filename=f"v{number}.html",
                source_type=item.source_type,
                source=item.source,
                created_at=now,
            )
            artifact = Artifact(
                id=item.key,
                title=item.title,
                description=item.description,
                topic_ids=topics,
                sources=sources,
                source_type=artifact.source_type if artifact else item.source_type,
                created_at=artifact.created_at if artifact else now,
                updated_at=now,
                current_version=number,
                current_hash=digest,
            )
            self._write_file(item.key, version.filename, item.html)
            self.store.put(version, artifact)
        self.project(artifact)
        return RegisterResult(
            status="created" if number == 1 else "new-version", artifact=artifact, version=version
        )

    def _write_file(self, key: str, filename: str, html: bytes) -> None:
        path = self._path(key, filename)
        if path is None:  # unreachable after key validation; kept as the containment check
            raise ArtifactError("artifact path escapes the data directory")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(html)
        os.replace(tmp, path)

    def project(self, artifact: Artifact) -> None:
        self.wiki.write_note(
            f"artifact.{artifact.id}",
            artifact.title,
            artifact.description,
            {"id": artifact.id, "kind": "artifact", "topics": artifact.topic_ids},
        )

    # -- reads -----------------------------------------------------------------

    def get(self, key: str) -> Artifact | None:
        return self.store.get(Artifact, key)

    def all(self) -> list[Artifact]:
        return sorted(self.store.all(Artifact), key=lambda a: a.updated_at, reverse=True)

    def versions(self, key: str) -> list[ArtifactVersion]:
        found = [v for v in self.store.all(ArtifactVersion) if v.artifact_id == key]
        return sorted(found, key=lambda v: v.version)

    def version(self, key: str, number: int) -> ArtifactVersion | None:
        return self.store.get(ArtifactVersion, f"{key}@{number}")

    def content(self, key: str, number: int) -> bytes | None:
        """The stored HTML of one version; refuses bytes that no longer match its hash."""
        version = self.version(key, number)
        return self.read(version) if version else None

    def read(self, version: ArtifactVersion) -> bytes | None:
        """The stored HTML of this version record, checked against its hash."""
        path = self._path(version.artifact_id, version.filename)
        if path is None or not path.is_file():
            return None
        html = path.read_bytes()
        if content_hash(html) != version.content_hash:
            raise ArtifactIntegrityError(
                f"stored HTML of {version.artifact_id} version {version.version} was modified"
            )
        return html
