"""Projection of durable facts into an llmwiki-harness Markdown vault.

The vault is a derived index used for llmwiki-harness search/recall. Authority and
history live in the structured record store; notes only carry the record id back.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from llmwiki.core.config import DEFAULT_CONFIG
from llmwiki.core.harness import ContextMemoryHarness
from llmwiki.vault.writer import atomic_write_text

from llm_wiki_studio.models import Fact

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

    def write_facts(self, facts: list[Fact], topic_titles: dict[str, str]) -> None:
        for fact in facts:
            front = {
                "id": fact.id,
                "status": fact.status,
                "project": fact.project,
                "topic": topic_titles.get(fact.topic_id, fact.topic_id),
                "authority": fact.authority,
                "superseded_by": fact.superseded_by,
            }
            frontmatter = "\n".join(
                f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in front.items()
            )
            body = f"---\n{frontmatter}\n---\n# {fact.statement[:80]}\n\n{fact.statement}\n"
            atomic_write_text(self.vault_path / NOTES_DIR / f"{fact.id}.md", body)

    def search(self, query: str, top_k: int) -> list[str]:
        """Return matching fact ids in llmwiki-harness recall order."""
        # ponytail: a fresh harness + full re-index per query keeps sqlite connections
        # thread-local and the in-memory index honest; cache one harness per thread if the
        # vault grows past a few thousand notes.
        with ContextMemoryHarness(config=self._config()) as harness:
            harness.build_index(force=True)
            results = harness.retrieve(query, top_k=top_k, strategies=["keyword"])
        ids = []
        for result in results:
            path = Path(str(result.get("path", "")))
            if path.parent.name == NOTES_DIR and path.stem not in ids:
                ids.append(path.stem)
        return ids
