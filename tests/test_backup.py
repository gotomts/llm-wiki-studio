"""Deterministic backup and verified restore of the authoritative records and artifacts."""

import io
import json
import tarfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from llm_wiki_studio import cli
from llm_wiki_studio.artifacts import ArtifactInput
from llm_wiki_studio.backup import BackupError, KindDigest, Manifest, export, restore, snapshot
from llm_wiki_studio.benchmark import build, load_corpus
from llm_wiki_studio.config import Settings
from llm_wiki_studio.models import Conflict
from llm_wiki_studio.studio import Studio

HTML = "<!DOCTYPE html><html><body><svg>{}</svg></body></html>"


def populate(studio: Studio) -> None:
    """The benchmark corpus plus an artifact with two versions, all synthetic."""
    build(studio, load_corpus()[0])
    for n in (1, 2):
        studio.stock.artifacts.register(
            ArtifactInput(
                key="harbor-ledger-map",
                title="Harbor Ledger map",
                html=HTML.format(n).encode(),
                topic_ids=["bench-topic"],
                source_type="hermes",
            )
        )


@pytest.fixture
def populated(studio: Studio) -> Studio:
    populate(studio)
    return studio


def members(archive: Path) -> dict[str, bytes]:
    with tarfile.open(archive) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers()}  # type: ignore[union-attr]


def rewrite(archive: Path, files: dict[str, bytes], extra: list[tarfile.TarInfo]) -> None:
    with tarfile.open(archive, "w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for info in extra:
            tar.addfile(info)


def test_backup_is_deterministic_and_covers_every_record(populated: Studio, tmp_path: Path) -> None:
    first = export(populated.stock, tmp_path / "a.tar")
    second = export(populated.stock, tmp_path / "b.tar")
    assert (tmp_path / "a.tar").read_bytes() == (tmp_path / "b.tar").read_bytes()
    assert first == second == snapshot(populated.stock)
    assert first.format == "llm-wiki-studio-backup" and first.version == 1
    counts = {kind: d.count for kind, d in first.records.items()}
    assert counts["capture"] == 12 and counts["conflict"] == 2
    assert counts["artifact"] == 1 and counts["artifact-version"] == 2
    assert [f.path for f in first.artifacts] == [
        "artifacts/harbor-ledger-map/v1.html",
        "artifacts/harbor-ledger-map/v2.html",
    ]
    with pytest.raises(BackupError, match="exists"):
        export(populated.stock, tmp_path / "a.tar")  # never overwritten


def test_restore_reproduces_the_authority_in_a_clean_target(
    populated: Studio, tmp_path: Path
) -> None:
    manifest = export(populated.stock, tmp_path / "backup.tar")
    target = tmp_path / "restored"
    assert restore(tmp_path / "backup.tar", target) == manifest
    copy = Studio(replace(populated.settings, data_dir=target))
    copy.rebuild_vault()
    assert snapshot(copy.stock) == manifest
    assert [n.model_dump() for n in copy.lifecycle.notes()] == [
        n.model_dump() for n in populated.lifecycle.notes()
    ]
    assert copy.stock.store.all(Conflict) == populated.stock.store.all(Conflict)
    assert copy.graph.wiki().edges == populated.graph.wiki().edges
    for v in populated.stock.artifacts.versions("harbor-ledger-map"):
        assert copy.stock.artifacts.content(v.artifact_id, v.version) == (
            populated.stock.artifacts.content(v.artifact_id, v.version)
        )
    assert copy.stock.artifacts.versions("harbor-ledger-map") == (
        populated.stock.artifacts.versions("harbor-ledger-map")
    )


def test_restore_never_merges_into_existing_state(populated: Studio, tmp_path: Path) -> None:
    export(populated.stock, tmp_path / "backup.tar")
    with pytest.raises(BackupError, match="not empty"):
        restore(tmp_path / "backup.tar", populated.settings.data_dir)
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "notes.txt").write_text("unrelated", encoding="utf-8")
    with pytest.raises(BackupError, match="not empty"):
        restore(tmp_path / "backup.tar", busy)
    assert sorted(p.name for p in busy.iterdir()) == ["notes.txt"]
    empty = tmp_path / "empty"
    empty.mkdir()
    restore(tmp_path / "backup.tar", empty)
    assert (empty / "studio.db").is_file()


def _tamper_artifact(files: dict[str, bytes]) -> list[tarfile.TarInfo]:
    files["artifacts/harbor-ledger-map/v1.html"] = HTML.format("forged").encode()
    return []


def _traversal(files: dict[str, bytes]) -> list[tarfile.TarInfo]:
    files["artifacts/../../escape.html"] = b"<html></html>"
    return []


def _absolute(files: dict[str, bytes]) -> list[tarfile.TarInfo]:
    files["/srv/escape.html"] = b"<html></html>"
    return []


def _symlink(files: dict[str, bytes]) -> list[tarfile.TarInfo]:
    link = tarfile.TarInfo("records/link.jsonl")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
    return [link]


def _future_version(files: dict[str, bytes]) -> list[tarfile.TarInfo]:
    manifest = json.loads(files["manifest.json"])
    files["manifest.json"] = json.dumps({**manifest, "version": 2}).encode()
    return []


def _edited_record(files: dict[str, bytes]) -> list[tarfile.TarInfo]:
    files["records/capture.jsonl"] = files["records/capture.jsonl"].replace(b"Kelp", b"Kelq")
    return []


def _unlisted(files: dict[str, bytes]) -> list[tarfile.TarInfo]:
    files["artifacts/harbor-ledger-map/v3.html"] = HTML.format(3).encode()
    return []


def _invalid_record(files: dict[str, bytes]) -> list[tarfile.TarInfo]:
    """A record that fails its schema, with every hash recomputed to match."""
    import hashlib

    data = b'{"id": "conflict_x", "status": "invented"}\n'
    files["records/conflict.jsonl"] = data
    manifest = Manifest.model_validate_json(files["manifest.json"])
    manifest.records["conflict"] = KindDigest(count=1, sha256=hashlib.sha256(data).hexdigest())
    manifest.sha256 = manifest.content_digest()
    files["manifest.json"] = manifest.model_dump_json().encode()
    return []


@pytest.mark.parametrize(
    "damage",
    [
        _tamper_artifact,
        _traversal,
        _absolute,
        _symlink,
        _future_version,
        _edited_record,
        _unlisted,
        _invalid_record,
    ],
)
def test_damaged_archives_are_refused_before_anything_is_written(
    populated: Studio, tmp_path: Path, damage: Callable[[dict[str, bytes]], list[tarfile.TarInfo]]
) -> None:
    archive = tmp_path / "backup.tar"
    export(populated.stock, archive)
    files = members(archive)
    rewrite(archive, files, damage(files))
    with pytest.raises(BackupError):
        restore(archive, tmp_path / "restored")
    assert not (tmp_path / "restored").exists()
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


def test_a_corrupt_file_is_refused(tmp_path: Path) -> None:
    archive = tmp_path / "backup.tar"
    archive.write_bytes(b"\x00not a tar archive" * 64)
    with pytest.raises(BackupError, match="not a readable backup"):
        restore(archive, tmp_path / "restored")


def test_cli_backup_restore_round_trip(
    populated: Studio,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = populated.settings
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, env=None: settings))
    archive = tmp_path / "backup.tar"
    assert cli.main(["backup", str(archive)]) == 0
    made = json.loads(capsys.readouterr().out)
    assert made["sha256"] == snapshot(populated.stock).sha256
    assert cli.main(["backup", str(archive)]) == 1  # never overwritten
    assert "exists" in capsys.readouterr().err

    target = tmp_path / "restored"
    assert cli.main(["restore", str(archive), "--into", str(target)]) == 0
    restored = json.loads(capsys.readouterr().out)
    assert restored["sha256"] == made["sha256"]
    copy = Studio(replace(settings, data_dir=target))
    assert copy.graph.wiki().edges == populated.graph.wiki().edges  # derived state rebuilt
    assert cli.main(["restore", str(archive), "--into", str(target)]) == 1
    assert "not empty" in capsys.readouterr().err


def test_a_backup_of_tampered_artifact_html_is_refused(populated: Studio, tmp_path: Path) -> None:
    stored = populated.settings.data_dir / "artifacts" / "harbor-ledger-map" / "v1.html"
    stored.write_bytes(HTML.format("edited on disk").encode())
    with pytest.raises(BackupError, match="was modified"):
        export(populated.stock, tmp_path / "backup.tar")
    assert list(tmp_path.glob("*backup.tar*")) == []


def test_an_artifact_published_after_the_row_snapshot_cannot_break_the_archive(
    populated: Studio, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interleaving: a new version is published right after the backup read the rows."""
    store = populated.stock.store
    read_rows = store.rows

    def rows_then_publish() -> list[tuple[str, str, str]]:
        found = read_rows()
        monkeypatch.setattr(store, "rows", read_rows)  # publish once
        populated.stock.artifacts.register(
            ArtifactInput(
                key="harbor-ledger-map", title="Harbor Ledger map", html=HTML.format(3).encode()
            )
        )
        return found

    monkeypatch.setattr(store, "rows", rows_then_publish)
    manifest = export(populated.stock, tmp_path / "backup.tar")
    assert manifest.records["artifact-version"].count == 2
    assert [f.path for f in manifest.artifacts][-1] == "artifacts/harbor-ledger-map/v2.html"
    assert restore(tmp_path / "backup.tar", tmp_path / "restored") == manifest
    assert len(populated.stock.artifacts.versions("harbor-ledger-map")) == 3  # live: published
