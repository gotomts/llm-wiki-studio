"""Owner questions about one Artifact version, delivered to its recorded Discord thread.

The destination is never taken from the browser: it is the Discord thread recorded in
the version's own provenance, or there is none and questions are unavailable.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Collection
from dataclasses import dataclass

from llm_wiki_studio.hermes_export import discord_jump_url
from llm_wiki_studio.models import ArtifactVersion

MAX_AREA = 120
MAX_QUESTION = 1500
MAX_FORM_BYTES = 16 * 1024
DISCORD_LIMIT = 2000  # characters in one Discord message
DEFAULT_API = "https://discord.com/api/v10"
USER_AGENT = "DiscordBot (https://github.com/gotomts/llm-wiki-studio, 0.1.0)"
CSRF_COOKIE = "studio_csrf"
NO_ACCESS = {401, 403, 404}  # bad token, missing permission, unknown channel
SNOWFLAKE = re.compile(r"[0-9]{15,20}")
JUMP = re.compile(
    r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/channels/([0-9]{15,20})/([0-9]{15,20})"
    r"(?:/[0-9]{15,20})?"
)
# Discord markdown and mention syntax; a backslash shows the character literally.
MARKUP = re.compile(r"([\\*_~`|<>#\[\]()@-])")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

Transport = Callable[[urllib.request.Request, float], tuple[int, bytes]]


class DeliveryError(Exception):
    """Discord did not confirm the question; it was not delivered.

    `permanent` marks a refusal that retrying will not fix (the bot lacks access).
    """

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


@dataclass(frozen=True)
class Destination:
    chat_id: str
    guild_id: str | None

    def jump_url(self, message_id: str) -> str | None:
        return discord_jump_url(self.guild_id, self.chat_id, message_id)


def destination(
    version: ArtifactVersion, *, allowed: Collection[str], guild_id: str | None = None
) -> Destination | None:
    """The one Discord thread recorded for this version, or None when there is not exactly one.

    Provenance is written by whoever registered the artifact, so the thread must also be one
    Studio reads (`allowed`). A non-Discord platform, a chat id that is not a Discord
    snowflake, a stored link that names another channel, or a link into another guild than
    `guild_id` all fail closed.
    """
    source = version.source
    if source is None or source.platform not in (None, "discord"):
        return None
    if not (source.chat_id and SNOWFLAKE.fullmatch(source.chat_id)):
        return None
    if source.chat_id not in allowed:
        return None
    if source.url:
        match = JUMP.fullmatch(source.url)
        if match is None or match.group(2) != source.chat_id:
            return None
        if guild_id and match.group(1) != guild_id:
            return None
        guild_id = match.group(1)
    return Destination(source.chat_id, guild_id)


def clean(area: str, question: str) -> tuple[str, str, str | None]:
    """Normalized area and question, plus the first problem with them (an error code)."""
    area = " ".join(area.split())
    question = question.replace("\r\n", "\n").strip()
    if not area or len(area) > MAX_AREA or CONTROL.search(area):
        return area, question, "area"
    if not question or len(question) > MAX_QUESTION or CONTROL.search(question):
        return area, question, "question"
    return area, question, None


def _escape(text: str) -> str:
    return MARKUP.sub(r"\\\1", text)


def compose(title: str, key: str, number: int, area: str, question: str, review_url: str) -> str:
    """The Discord message; markup in owner text and the title is shown, not interpreted."""
    quoted = "\n".join(f"> {_escape(line)}" for line in question.split("\n"))
    return (
        f"**Artifact question** — {_escape(title)}\n"
        f"Artifact: `{key}` version {number}\n"
        f"Area: {_escape(area)}\n"
        f"{quoted}\n"
        f"Review: <{review_url}>"
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is a failed delivery; following it would resend the token elsewhere."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)
LOOPBACK = re.compile(r"http://(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?(?:/.*)?")


def urllib_transport(request: urllib.request.Request, timeout: float) -> tuple[int, bytes]:
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return int(response.status), response.read(64 * 1024)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(64 * 1024)


def nonce(chat_id: str, content: str) -> str:
    """Deterministic per destination and message; Discord accepts at most 25 characters."""
    return hashlib.sha256(f"{chat_id}\n{content}".encode()).hexdigest()[:25]


class DiscordClient:
    """Posts one message to a Discord channel with a server-only bot token."""

    def __init__(
        self,
        token: str,
        *,
        api_base: str = DEFAULT_API,
        timeout: float = 10.0,
        transport: Transport = urllib_transport,
    ) -> None:
        if not (api_base.startswith("https://") or LOOPBACK.fullmatch(api_base)):
            raise ValueError("the Discord API base must be https:// (plain http only on loopback)")
        self._token = token
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout
        self.transport = transport

    def __repr__(self) -> str:
        return f"DiscordClient(api_base={self.api_base!r})"

    def post(self, chat_id: str, content: str) -> str:
        """The id of the posted message; DeliveryError unless Discord confirms it."""
        request = urllib.request.Request(  # noqa: S310 - fixed API base
            f"{self.api_base}/channels/{chat_id}/messages",
            data=json.dumps(
                {
                    "content": content,
                    "allowed_mentions": {"parse": []},
                    # A retry of the same question returns the first message, not a second one.
                    "nonce": nonce(chat_id, content),
                    "enforce_nonce": True,
                }
            ).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        )
        request.add_unredirected_header("Authorization", f"Bot {self._token}")
        try:
            status, raw = self.transport(request, self.timeout)
        except (OSError, http.client.HTTPException):
            raise DeliveryError("Discord could not be reached") from None
        if not 200 <= status < 300:
            raise DeliveryError(
                f"Discord refused the message (HTTP {status})", permanent=status in NO_ACCESS
            )
        try:
            data = json.loads(raw)
        except ValueError:
            raise DeliveryError("Discord returned an unreadable reply") from None
        message_id = data.get("id") if isinstance(data, dict) else None
        if not (isinstance(message_id, str) and SNOWFLAKE.fullmatch(message_id)):
            raise DeliveryError("Discord did not return the posted message")
        if data.get("channel_id", chat_id) != chat_id:
            raise DeliveryError("Discord posted the message somewhere else")
        return message_id


class RateLimit:
    """At most `limit` attempts in any `window` seconds."""

    # ponytail: per-process memory, resets on restart; fine for one private owner.
    def __init__(
        self, limit: int, window: float, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.window = window
        self.clock = clock
        self._seen: deque[float] = deque()
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            now = self.clock()
            while self._seen and now - self._seen[0] >= self.window:
                self._seen.popleft()
            if len(self._seen) >= self.limit:
                return False
            self._seen.append(now)
            return True
