"""Runtime settings, read from environment variables with safe local defaults."""

from __future__ import annotations

import os
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from llm_wiki_studio.artifacts import DEFAULT_MAX_BYTES
from llm_wiki_studio.hermes import resolve_hermes_home

PREFIX = "LLM_WIKI_STUDIO_"
# Loopback plus Tailscale MagicDNS names; anything else is refused (DNS rebinding, CSRF).
DEFAULT_ALLOWED_HOSTS = ("127.0.0.1", "localhost", "*.ts.net")


def _csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    hermes_command: tuple[str, ...] = ("hermes",)
    hermes_home: Path | None = None
    hermes_timeout: float = 180.0
    discord_guild_id: str | None = None
    host: str = "127.0.0.1"
    port: int = 8765
    public_url: str = "http://127.0.0.1:8765"
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    # Synchronization: only sessions of `sync_source` whose Discord thread or parent
    # channel id is listed in `sync_chat_ids` are ever stored.
    sync_source: str = "discord"
    sync_chat_ids: tuple[str, ...] = ()
    sync_limit: int = 50
    sync_interval: float = 300.0
    curator: Literal["hermes", "deterministic"] = "hermes"
    max_artifact_bytes: int = DEFAULT_MAX_BYTES

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Settings:
        def get(name: str, default: str) -> str:
            return env.get(PREFIX + name) or default

        host, port = get("HOST", "127.0.0.1"), int(get("PORT", "8765"))
        curator = get("CURATOR", "hermes")
        if curator not in ("hermes", "deterministic"):
            raise ValueError(f"{PREFIX}CURATOR must be 'hermes' or 'deterministic'")
        return cls(
            data_dir=Path(get("DATA_DIR", "runtime")).expanduser().resolve(),
            hermes_command=tuple(shlex.split(get("HERMES_BIN", "hermes"))),
            hermes_home=resolve_hermes_home(env),
            hermes_timeout=float(get("HERMES_TIMEOUT", "180")),
            discord_guild_id=env.get(PREFIX + "DISCORD_GUILD_ID") or None,
            host=host,
            port=port,
            public_url=get("PUBLIC_URL", f"http://{host}:{port}").rstrip("/"),
            allowed_hosts=_csv(get("ALLOWED_HOSTS", ",".join(DEFAULT_ALLOWED_HOSTS))),
            sync_source=get("SYNC_SOURCE", "discord"),
            sync_chat_ids=_csv(get("SYNC_CHAT_IDS", "")),
            sync_limit=int(get("SYNC_LIMIT", "50")),
            sync_interval=float(get("SYNC_INTERVAL", "300")),
            curator="hermes" if curator == "hermes" else "deterministic",
            max_artifact_bytes=int(get("MAX_ARTIFACT_BYTES", str(DEFAULT_MAX_BYTES))),
        )
