"""Projection of stock records into an llmwiki-harness Markdown vault.

The vault is derived. Authority and history live in the record store: stock notes carry
a `<kind>.<record id>` name back to their record, compiled notes their canonical key.
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

from llmwiki.core.config import DEFAULT_CONFIG
from llmwiki.core.harness import ContextMemoryHarness
from llmwiki.vault.writer import atomic_write_text

NOTES_DIR = "concepts"


def engine_config(vault_path: Path) -> dict[str, Any]:
    """Explicit llmwiki-harness config: never auto-discover a user's llmwiki.yaml."""
    config: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
    config["vault"]["path"] = str(vault_path)
    # The pure-Python engine needs no external binary and matches CJK substrings.
    config["index"]["engine"] = "hybrid"
    config["index"]["engines"] = [{"name": "keyword", "type": "python"}]
    config["cache"]["enabled"] = False
    return config


class WikiProjection:
    def __init__(self, vault_path: Path) -> None:
        self.vault_path = vault_path

    def _config(self) -> dict[str, Any]:
        return engine_config(self.vault_path)

    def init(self) -> None:
        """Create the vault layout (llmwiki-harness writes SCHEMA.md on first open)."""
        ContextMemoryHarness(config=self._config()).close()

    def write_note(
        self, name: str, title: str, body: str, meta: dict[str, Any], folder: str = NOTES_DIR
    ) -> None:
        """Write the note `folder/name.md`, replacing any earlier projection."""
        frontmatter = "\n".join(_field(k, v) for k, v in meta.items())
        self.write_file(f"{folder}/{name}.md", f"---\n{frontmatter}\n---\n# {title}\n\n{body}\n")

    def write_file(self, relative: str, text: str) -> None:
        atomic_write_text(self.vault_path / relative, text)

    def remove_file(self, relative: str) -> None:
        (self.vault_path / relative).unlink(missing_ok=True)

    def reset(self) -> None:
        """Delete the whole derived vault and lay it out again."""
        shutil.rmtree(self.vault_path, ignore_errors=True)
        self.init()

    def search(self, query: str, top_k: int) -> list[str]:
        """Return matching notes as "<folder>/<name>" in llmwiki-harness recall order."""
        # ponytail: a fresh harness + full re-index per query keeps sqlite connections
        # thread-local and the index honest; cache one harness per thread if the vault grows
        # past a few thousand notes.
        with ContextMemoryHarness(config=self._config()) as harness:
            harness.build_index(force=True)
            # The retriever, not `harness.retrieve`: browsing the stock is not agent recall
            # and must not raise memory strength.
            results = harness.retriever.retrieve(query, top_k=top_k, strategies=["keyword"])
        found: list[str] = []
        for result in results:
            path = Path(str(result.get("path", "")))
            if (name := f"{path.parent.name}/{path.stem}") not in found:
                found.append(name)
        return found


def _field(key: str, value: Any) -> str:
    """One frontmatter field. Lists are block lists: llmwiki-harness reads an inline
    `aliases: [...]` by splitting on commas, so "Tokyo, Japan" would become two aliases."""
    if isinstance(value, list) and value:
        return "\n".join([f"{key}:", *(f"  - {_scalar(v)}" for v in value)])
    return f"{key}: {_scalar(value)}"


def _scalar(value: Any) -> str:
    # A JSON escape keeps "[[" in a value from reading as a wikilink to the engine.
    return json.dumps(value, ensure_ascii=False).replace("[[", "[\\u005b")
