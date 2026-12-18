"""Runtime settings, read from environment variables with safe local defaults."""

from __future__ import annotations

import os
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from llm_wiki_studio.hermes import resolve_hermes_home

PREFIX = "LLM_WIKI_STUDIO_"
# Loopback plus Tailscale MagicDNS names; anything else is refused (DNS rebinding, CSRF).
DEFAULT_ALLOWED_HOSTS = ("127.0.0.1", "localhost", "*.ts.net")


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    project: str = "llm-wiki-studio"
    hermes_command: tuple[str, ...] = ("hermes",)
    hermes_home: Path | None = None
    hermes_timeout: float = 180.0
    discord_guild_id: str | None = None
    host: str = "127.0.0.1"
    port: int = 8765
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Settings:
        def get(name: str, default: str) -> str:
            return env.get(PREFIX + name) or default

        return cls(
            data_dir=Path(get("DATA_DIR", "runtime")).expanduser().resolve(),
            project=get("PROJECT", "llm-wiki-studio"),
            hermes_command=tuple(shlex.split(get("HERMES_BIN", "hermes"))),
            hermes_home=resolve_hermes_home(env),
            hermes_timeout=float(get("HERMES_TIMEOUT", "180")),
            discord_guild_id=env.get(PREFIX + "DISCORD_GUILD_ID") or None,
            host=get("HOST", "127.0.0.1"),
            port=int(get("PORT", "8765")),
            allowed_hosts=tuple(
                h.strip()
                for h in get("ALLOWED_HOSTS", ",".join(DEFAULT_ALLOWED_HOSTS)).split(",")
                if h.strip()
            ),
        )
