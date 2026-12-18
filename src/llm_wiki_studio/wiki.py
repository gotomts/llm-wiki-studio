"""Projection of stock records into an llmwiki-harness Markdown vault.

The vault is a derived search index. Authority and history live in the record store;
each note only carries a `<kind>.<record id>` name back to it.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from llmwiki.core.config import DEFAULT_CONFIG
from llmwiki.core.harness import ContextMemoryHarness
from llmwiki.vault.writer import atomic_write_text

NOTES_DIR = "concepts"


class WikiProjection:
    def __init__(self, vault_path: Path) -> None:
        self.vault_path = vault_path

    def _config(self) -> dict[str, Any]:
        # Explicit config: never auto-discover a user's llmwiki.yaml from the home directory.
        config: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        config["vault"]["path"] = str(self.vault_path)
        # The pure-Python engine needs no external binary and matches CJK substrings.
        config["index"]["engine"] = "hybrid"
        config["index"]["engines"] = [{"name": "keyword", "type": "python"}]
        config["cache"]["enabled"] = False
        return config

    def init(self) -> None:
        """Create the vault layout (llmwiki-harness writes SCHEMA.md on first open)."""
        ContextMemoryHarness(config=self._config()).close()

    def write_note(self, name: str, title: str, body: str, meta: dict[str, Any]) -> None:
        """Write the note `name` (`<kind>.<record id>`), replacing any earlier projection."""
        frontmatter = "\n".join(
            f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in meta.items()
        )
        text = f"---\n{frontmatter}\n---\n# {title}\n\n{body}\n"
        atomic_write_text(self.vault_path / NOTES_DIR / f"{name}.md", text)

    def search(self, query: str, top_k: int) -> list[str]:
        """Return matching note names in llmwiki-harness recall order."""
        # ponytail: a fresh harness + full re-index per query keeps sqlite connections
        # thread-local and the index honest; cache one harness per thread if the vault grows
        # past a few thousand notes.
        with ContextMemoryHarness(config=self._config()) as harness:
            harness.build_index(force=True)
            results = harness.retrieve(query, top_k=top_k, strategies=["keyword"])
        names: list[str] = []
        for result in results:
            path = Path(str(result.get("path", "")))
            if path.parent.name == NOTES_DIR and path.stem not in names:
                names.append(path.stem)
        return names
