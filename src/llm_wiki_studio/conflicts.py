"""Contradictions between newer owner input and a note's current revision.

The agent compares what it recalled with what the owner just said, and names each
contradiction as a claim: the note, the exact revision it recalled and the owner's
statement. Studio checks the claim against the records and, if it really contradicts
the current revision, opens a `Conflict` and holds the owner's turn from curation.
Nothing is superseded until a correction names that conflict and that revision: once
the note has moved on, the authorization is stale and fails. History and provenance
are kept as for any revision.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from llm_wiki_studio.lifecycle import CONTENT_CHARS, Lifecycle, _at, _supersede, note_key, wikilinks
from llm_wiki_studio.models import (
    Capture,
    CompiledNote,
    Conflict,
    NoteRevision,
    stable_id,
    utcnow,
)

MAX_CLAIMS = 5
ClaimStatus = Literal["open", "applied", "stale", "no-conflict", "unknown-note", "stale-recall"]


class CorrectionError(ValueError):
    """A correction that is unknown, names another revision, or has gone stale."""


class Claim(BaseModel):
    """The agent's claim that the owner's turn contradicts a recalled note."""

    model_config = ConfigDict(extra="forbid")

    note: str = Field(min_length=1, max_length=128, description="note key or name, as recalled")
    revision: str = Field(
        min_length=1, max_length=128, description="the provenance revision that was recalled"
    )
    statement: str = Field(
        min_length=1,
        max_length=CONTENT_CHARS,
        pattern=r"\S",
        description="the owner's newer statement, as the note's corrected text",
    )


class ConflictView(BaseModel):
    id: str | None  # only an opened conflict has one
    status: ClaimStatus
    note: str
    revision: str | None  # the contradicted revision; the current one for "stale-recall"
    current: str | None  # the note's current text
    proposed: str
    capture: str | None


class Correction(BaseModel):
    status: Literal["applied", "already-applied"]
    conflict: str
    note: str
    revision: str  # the new current revision
    superseded: str  # the revision it replaced, kept as history


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


def _view(conflict: Conflict, note: CompiledNote | None) -> ConflictView:
    return ConflictView(
        id=conflict.id,
        status=conflict.status,
        note=conflict.note_id,
        revision=conflict.revision_id,
        current=note.current.content if note else None,
        proposed=conflict.proposed,
        capture=conflict.capture_id,
    )


class Conflicts:
    def __init__(self, lifecycle: Lifecycle) -> None:
        self.lifecycle = lifecycle
        self.store = lifecycle.store

    def claim(self, capture_id: str, claims: list[Claim]) -> list[ConflictView]:
        """Check each claim; open (once) a conflict for each real contradiction."""
        views = []
        for claim in claims:
            key = note_key(claim.note)
            note = self.store.get(CompiledNote, key)
            status: ClaimStatus | None = None
            if note is None:
                status = "unknown-note"
            elif claim.revision != note.current.id:
                status = "stale-recall"  # recall again: the note changed since
            elif _same(claim.statement, note.current.content):
                status = "no-conflict"
            if note is None or status is not None:
                views.append(
                    ConflictView(
                        id=None,
                        status=status or "unknown-note",
                        note=key,
                        revision=note.current.id if note else None,
                        current=note.current.content if note else None,
                        proposed=claim.statement,
                        capture=capture_id,
                    )
                )
                continue
            current = note.current
            conflict = Conflict(
                id=stable_id("conflict", capture_id, key, current.id),
                note_id=key,
                revision_id=current.id,
                capture_id=capture_id,
                proposed=claim.statement,
                created_at=utcnow(),
            )
            if not self.store.insert_if_absent(conflict):  # the same claim again
                conflict = self.store.get(Conflict, conflict.id) or conflict
            views.append(_view(conflict, note))
        return views

    def open_for(self, note_ids: set[str]) -> list[ConflictView]:
        return [
            _view(c, self.store.get(CompiledNote, c.note_id))
            for c in self.store.all(Conflict)
            if c.status == "open" and c.note_id in note_ids
        ]

    def counts(self) -> dict[str, int]:
        found = {"open": 0, "applied": 0, "stale": 0}
        for c in self.store.all(Conflict):
            found[c.status] += 1
        return found

    def apply(self, conflict_id: str, revision: str) -> Correction:
        """Supersede the note with the conflict's statement, if `revision` is still current."""
        now = utcnow()
        applied: CompiledNote | None = None
        with self.store.transaction():
            conflict = self.store.get(Conflict, conflict_id)
            if conflict is None:
                raise CorrectionError(f"unknown conflict {conflict_id!r}")
            if conflict.revision_id != revision:
                raise CorrectionError(
                    f"revision {revision!r} is not the revision conflict {conflict_id!r} names"
                )
            if conflict.status == "applied" and conflict.applied_revision_id:
                return Correction(
                    status="already-applied",
                    conflict=conflict.id,
                    note=conflict.note_id,
                    revision=conflict.applied_revision_id,
                    superseded=revision,
                )
            note = self.store.get(CompiledNote, conflict.note_id)
            capture = self.store.get(Capture, conflict.capture_id)
            if note and capture and conflict.status == "open" and note.current.id == revision:
                applied = self._supersede(note, capture, conflict, now)
            elif conflict.status == "open":
                self.store.put(conflict.model_copy(update={"status": "stale", "resolved_at": now}))
        if applied is None:  # raised after the transaction, which keeps the stale mark
            raise CorrectionError(
                f"conflict {conflict_id!r} is stale: the note changed after it was raised; "
                "recall it again and ask the owner about the current text"
            )
        self.lifecycle._project_note(applied)
        return Correction(
            status="applied",
            conflict=conflict_id,
            note=applied.id,
            revision=applied.current.id,
            superseded=revision,
        )

    def _supersede(
        self, note: CompiledNote, capture: Capture, conflict: Conflict, now: datetime
    ) -> CompiledNote:
        """Inside the caller's transaction: file the revision, resolve the conflicts."""
        current = note.current
        revision = NoteRevision(
            id=stable_id("rev", note.id, capture.id),
            type=current.type,
            name=current.name,
            content=conflict.proposed,
            links=wikilinks(conflict.proposed),
            capture_ids=[capture.id],
            valid_from=max(_at(capture), current.valid_from),
            recorded_at=now,
        )
        updated = _supersede(note, revision, now)
        self.store.put(updated)
        self.store.put(
            conflict.model_copy(
                update={"status": "applied", "resolved_at": now, "applied_revision_id": revision.id}
            )
        )
        # Other open conflicts against the superseded revision can no longer apply.
        for other in self.store.all(Conflict):
            if other.id != conflict.id and other.status == "open" and other.note_id == note.id:
                self.store.put(other.model_copy(update={"status": "stale", "resolved_at": now}))
        # The correction is this turn's curation; a turn may correct several notes.
        latest = self.store.get(Capture, capture.id) or capture
        ids = list(dict.fromkeys([*latest.note_ids, note.id]))
        update: dict[str, object] = {"note_ids": ids}
        if latest.curated_at is None:
            update |= {"curated_at": now, "attempted_at": now}
        self.store.put(latest.model_copy(update=update))
        return updated
