"""Deterministic backup and verified restore of the authority.

The authority is every record in the record store and the stored HTML of every artifact
version; the vault, its index and its graph are derived and never backed up. An archive
is an uncompressed tar holding, in name order and with fixed metadata (so the same
authority always yields the same bytes):

- `manifest.json`: format, version, a count and SHA-256 per record kind and per artifact
  file, and one SHA-256 over all of them;
- `records/<kind>.jsonl`: each record exactly as stored, one per line, in store order
  (the order `RecordStore.all` returns, which restore keeps);
- `artifacts/<key>/v<n>.html`: the stored HTML of each artifact version.

Restore reads and checks the whole archive before writing anything: only regular files
with expected names, a supported format version, contents that reproduce the manifest,
records that pass their schema, and artifact files matching their version records. It
writes only into a new or empty data directory (never merging into existing state),
stages the copy beside it, verifies the staged copy reproduces the manifest, then moves
it into place.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from llm_wiki_studio.artifacts import ArtifactIntegrityError
from llm_wiki_studio.integrity import KINDS, Records, Rows, reference_defects
from llm_wiki_studio.models import ArtifactVersion, content_hash
from llm_wiki_studio.stock import Stock
from llm_wiki_studio.store import RecordStore

FORMAT: Literal["llm-wiki-studio-backup"] = "llm-wiki-studio-backup"
VERSION: Literal[1] = 1
MANIFEST = "manifest.json"
RECORDS = re.compile(r"^records/([a-z-]{1,40})\.jsonl$")
ARTIFACT = re.compile(r"^artifacts/[a-z0-9](?:[a-z0-9-]{0,78}[a-z0-9])?/v[1-9][0-9]{0,8}\.html$")
# ponytail: the archive is read into memory whole; stream members if stocks outgrow RAM.
MAX_MEMBER_BYTES = 1 << 30
STRICT = ConfigDict(extra="forbid")


class BackupError(ValueError):
    """The backup cannot be written, or the archive cannot be restored safely."""


class KindDigest(BaseModel):
    model_config = STRICT
    count: int
    sha256: str


class FileDigest(BaseModel):
    model_config = STRICT
    path: str
    size: int
    sha256: str


class Manifest(BaseModel):
    model_config = STRICT
    format: Literal["llm-wiki-studio-backup"] = FORMAT
    version: Literal[1] = VERSION
    records: dict[str, KindDigest]
    artifacts: list[FileDigest]
    sha256: str = ""

    def content_digest(self) -> str:
        """One hash over every record kind and artifact file digest."""
        body = self.model_dump(include={"records", "artifacts"})
        return _sha(json.dumps(body, sort_keys=True).encode())


@dataclass(frozen=True)
class _Contents:
    records: dict[str, bytes]  # kind -> JSON lines
    files: dict[str, bytes]  # archive path -> stored artifact HTML


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest(contents: _Contents) -> Manifest:
    manifest = Manifest(
        records={
            kind: KindDigest(count=data.count(b"\n"), sha256=_sha(data))
            for kind, data in sorted(contents.records.items())
        },
        artifacts=[
            FileDigest(path=path, size=len(data), sha256=_sha(data))
            for path, data in sorted(contents.files.items())
        ],
    )
    manifest.sha256 = manifest.content_digest()
    return manifest


def _contents(stock: Stock, rows: Rows | None = None) -> _Contents:
    """The authority as of one rows snapshot: the artifact files read are exactly those
    its version records name (each written before its record was committed)."""
    rows = stock.store.rows() if rows is None else rows
    records = Records(rows)
    if defects := reference_defects(records):
        found = ", ".join(f"{code}: {n}" for code, n in sorted(defects.items()))
        raise BackupError(f"the authority has defects ({found}); see llm-wiki-studio health")
    files: dict[str, bytes] = {}
    for version in records.of(ArtifactVersion):
        try:
            html = stock.artifacts.read(version)
        except ArtifactIntegrityError as exc:
            raise BackupError(f"{exc}; nothing was written") from exc
        if html is None:
            raise BackupError(
                f"stored HTML of {version.artifact_id} version {version.version} is missing"
            )
        files[f"artifacts/{version.artifact_id}/{version.filename}"] = html
    lines: dict[str, list[str]] = {}
    for kind, _, data in rows:
        lines.setdefault(kind, []).append(data)
    records_jsonl = {
        k: "".join(f"{line}\n" for line in found).encode() for k, found in lines.items()
    }
    return _Contents(records_jsonl, files)


def snapshot(stock: Stock, rows: Rows | None = None) -> Manifest:
    """The manifest a backup of the authority (as of `rows`, else now) would carry."""
    return _manifest(_contents(stock, rows))


def export(stock: Stock, dest: Path) -> Manifest:
    """Write the authority to `dest` as a deterministic archive; never overwrites."""
    if dest.exists():
        raise BackupError(f"{dest} exists; a backup is never overwritten")
    contents = _contents(stock)
    manifest = _manifest(contents)
    members = {
        MANIFEST: manifest.model_dump_json(indent=2).encode() + b"\n",
        **{f"records/{kind}.jsonl": data for kind, data in contents.records.items()},
        **contents.files,
    }
    tmp = dest.with_name(f".{dest.name}.partial")
    try:
        with tarfile.open(tmp, "w", format=tarfile.USTAR_FORMAT) as tar:
            for name in sorted(members):
                info = tarfile.TarInfo(name)  # mtime, owner and mode are fixed defaults
                info.size = len(members[name])
                tar.addfile(info, io.BytesIO(members[name]))
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return manifest


def _members(archive: Path) -> dict[str, bytes]:
    try:
        with tarfile.open(archive, "r:") as tar:
            found: dict[str, bytes] = {}
            for member in tar.getmembers():
                name = member.name
                if not member.isreg():
                    raise BackupError(f"archive member {name!r} is not a regular file")
                if name != MANIFEST and not (RECORDS.match(name) or ARTIFACT.match(name)):
                    raise BackupError(f"unexpected archive member {name!r}")
                if name in found:
                    raise BackupError(f"archive member {name!r} appears twice")
                if member.size > MAX_MEMBER_BYTES:
                    raise BackupError(f"archive member {name!r} is too large")
                data = tar.extractfile(member)
                found[name] = data.read() if data else b""
            return found
    except (tarfile.TarError, OSError) as exc:
        raise BackupError(f"{archive} is not a readable backup: {exc}") from exc


def _manifest_of(raw: bytes | None) -> Manifest:
    if raw is None:
        raise BackupError("the archive has no manifest")
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BackupError("the archive manifest is not JSON") from exc
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise BackupError("the archive is not an LLM Wiki Studio backup")
    if data.get("version") != VERSION:
        raise BackupError(
            f"unsupported backup version {data.get('version')!r}; "
            f"this Studio restores version {VERSION}"
        )
    try:
        return Manifest.model_validate(data)
    except ValidationError as exc:
        raise BackupError(f"the archive manifest is malformed: {exc}") from exc


def _rows(contents: _Contents) -> list[tuple[str, str, str]]:
    """Every record, validated against its schema, with artifact files cross-checked."""
    rows: list[tuple[str, str, str]] = []
    expected: dict[str, str] = {}
    for kind, data in sorted(contents.records.items()):
        cls = KINDS.get(kind)
        if cls is None:
            raise BackupError(f"unsupported record kind {kind!r}")
        try:
            lines = data.decode("utf-8").split("\n")[:-1]
            records = [cls.model_validate_json(line) for line in lines]
        except (UnicodeDecodeError, ValidationError) as exc:
            raise BackupError(f"a {kind} record fails its schema: {exc}") from exc
        if len({r.id for r in records}) != len(records):
            raise BackupError(f"two {kind} records share an id")
        rows += [(kind, r.id, line) for r, line in zip(records, lines, strict=True)]
        for r in records:
            if isinstance(r, ArtifactVersion):
                expected[f"artifacts/{r.artifact_id}/{r.filename}"] = r.content_hash
    if defects := reference_defects(Records(rows)):
        raise BackupError(f"the archived authority has defects: {sorted(defects)}")
    if set(expected) != set(contents.files) or any(
        content_hash(contents.files[path]) != digest for path, digest in expected.items()
    ):
        raise BackupError("the artifact files do not match their version records")
    return rows


def read(archive: Path) -> tuple[Manifest, _Contents, list[tuple[str, str, str]]]:
    """Read and fully verify an archive; raises `BackupError` on any problem."""
    members = _members(archive)
    manifest = _manifest_of(members.pop(MANIFEST, None))
    contents = _Contents(
        records={m.group(1): d for n, d in members.items() if (m := RECORDS.match(n))},
        files={n: d for n, d in members.items() if ARTIFACT.match(n)},
    )
    if _manifest(contents) != manifest:
        raise BackupError("the archive contents do not match its manifest (tampered or incomplete)")
    return manifest, contents, _rows(contents)


def restore(archive: Path, target: Path) -> Manifest:
    """Restore a verified archive into `target`, which must be new or empty.

    Only the authority is restored; rebuild the derived vault afterwards
    (`Studio.recover`)."""
    manifest, contents, rows = read(archive)
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise BackupError(f"{target} is not empty; restore only into a clean data directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.restoring-", dir=target.parent))
    try:
        store = RecordStore(stage / "studio.db")
        try:
            store.put_rows(rows)
        finally:
            store.close()
        for path, data in contents.files.items():
            (stage / path).parent.mkdir(parents=True, exist_ok=True)
            (stage / path).write_bytes(data)
        staged = Stock(stage)
        try:
            if snapshot(staged) != manifest:
                raise BackupError("the restored copy does not reproduce the backup")
        finally:
            staged.store.close()
        if target.exists():
            target.rmdir()
        os.replace(stage, target)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return manifest
