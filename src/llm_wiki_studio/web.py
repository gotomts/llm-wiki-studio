"""FastAPI app: a server-rendered knowledge and artifact library plus a JSON API."""

from __future__ import annotations

import json
import logging
import secrets
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from pydantic import BaseModel, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from llm_wiki_studio import benchmark, health, i18n
from llm_wiki_studio.artifacts import (
    ArtifactError,
    ArtifactInput,
    ArtifactIntegrityError,
    RegisterResult,
)
from llm_wiki_studio.graph import NoteNeighborhood
from llm_wiki_studio.graph_map import draw_neighborhood, draw_wiki
from llm_wiki_studio.hermes import HermesError
from llm_wiki_studio.lifecycle import FOLDERS, MAX_BATCH, TurnInput
from llm_wiki_studio.models import (
    Artifact,
    ArtifactSourceType,
    ArtifactVersion,
    Capture,
    CompiledNote,
    SourceRef,
    SyncRun,
    Topic,
)
from llm_wiki_studio.questions import (
    CSRF_COOKIE,
    MAX_AREA,
    MAX_FORM_BYTES,
    MAX_QUESTION,
    MAX_SNAPSHOT,
    SNAPSHOT_MESSAGE_MAX,
    bridge,
    clean,
    compose,
    project,
    question_key,
    screen_text,
)
from llm_wiki_studio.recall import STRATEGIES, ContextQuery, RecallQuery
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.topic_map import build_map, build_topic_map, source_anchor

HERE = Path(__file__).parent
log = logging.getLogger(__name__)
templates = Jinja2Templates(directory=HERE / "templates")
# Shell text and dates follow the locale of the request being rendered (`locale` in the
# template context), so templates never share a mutable current locale.
templates.env.globals["_"] = pass_context(
    lambda ctx, text, **values: i18n.translate(ctx["locale"], text, **values)
)
templates.env.globals["_n"] = pass_context(
    lambda ctx, singular, plural, n, **values: i18n.translate_plural(
        ctx["locale"], singular, plural, n, **values
    )
)
templates.env.filters["when"] = pass_context(lambda ctx, dt: i18n.format_when(ctx["locale"], dt))
templates.env.filters["day"] = pass_context(lambda ctx, dt: i18n.format_day(ctx["locale"], dt))
templates.env.filters["kb"] = lambda n: f"{max(1, round(n / 1024))} KB"
templates.env.filters["anchor"] = source_anchor

STUDIO_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'none'; "
    "frame-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)
# Stored HTML runs in an opaque origin: it can draw and run its own inline code, but
# cannot read Studio pages, call the Studio API with credentials, reach the network, or
# navigate the Studio window. Artifacts are self-contained by contract.
ARTIFACT_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; "
    "form-action 'none'; base-uri 'none'; frame-ancestors 'self'; "
    "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox"
)
FRAME_SANDBOX = "allow-scripts allow-popups allow-popups-to-escape-sandbox"
# Only the review page runs a script: Studio's own /static/review.js, which asks the
# review frame for what it shows. Every other page keeps script-src 'none'.
REVIEW_CSP = STUDIO_CSP.replace("script-src 'none'", "script-src 'self'")
JSON_OVERHEAD = 256 * 1024
FUNNEL_HEADER = "tailscale-funnel-request"
FUNNEL_FALSE = {"0", "?0", "false", "no", "off"}
MAX_RETURN_PATH = 2048
MAX_FORM_FIELDS = 20


class SourceIn(BaseModel):
    session_id: str | None = Field(default=None, max_length=128)
    chat_id: str | None = Field(default=None, max_length=32)
    platform_message_id: str | None = Field(default=None, max_length=32)
    url: str | None = Field(default=None, max_length=500, pattern=r"^https://")


class ArtifactIn(BaseModel):
    key: str = Field(max_length=80)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    html: str
    topic_ids: list[str] = Field(default=[], max_length=20)
    source: SourceIn | None = None
    source_type: ArtifactSourceType = "hermes"


class CurateIn(BaseModel):
    limit: int = Field(default=MAX_BATCH, ge=1, le=MAX_BATCH)


def _same_origin(source: str, request: Request) -> bool:
    """True when Origin/Referer names the address this request was sent to."""
    netloc = urlsplit(source).netloc
    served_as = {request.headers.get("host"), request.headers.get("x-forwarded-host")}
    return bool(netloc) and netloc in served_as


def _local_path(target: str) -> str:
    """`target` if it is a path on this site, else "/": the switch never redirects off-site."""
    parts = urlsplit(target)
    if (
        len(target) > MAX_RETURN_PATH
        or parts.scheme
        or parts.netloc
        or not target.startswith("/")
        or target.startswith("//")
        or any(ch == "\\" or ord(ch) < 0x20 for ch in target)
    ):
        return "/"
    return target


def _shell(request: Request) -> dict[str, str]:
    """Per-request shell context: the locale and the address to return to after switching."""
    here = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return {"locale": i18n.resolve_locale(request.cookies.get(i18n.LOCALE_COOKIE)), "here": here}


def _dump(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [_dump(v) for v in value]
    if isinstance(value, dict):
        return {k: _dump(v) for k, v in value.items()}
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def create_app(studio: Studio, *, sync_interval: float = 0) -> FastAPI:
    """The Studio app; `sync_interval > 0` runs synchronization in a background thread."""
    stock = studio.stock
    artifacts = stock.artifacts
    lifecycle = studio.lifecycle

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        stop = threading.Event()
        worker = None
        if sync_interval > 0:
            worker = threading.Thread(
                target=studio.syncer.watch, args=(sync_interval, stop), daemon=True
            )
            worker.start()
        yield
        stop.set()
        if worker:
            worker.join(timeout=5)

    app = FastAPI(title="LLM Wiki Studio", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Any page open in the owner's browser could otherwise POST to the local Studio.
        # Browsers send Origin (or Referer) on cross-site posts; only the Studio's own
        # exact origin may write. Sandboxed artifacts send "Origin: null" and are refused.
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            source = request.headers.get("origin") or request.headers.get("referer")
            if source and not _same_origin(source, request):
                return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("content-security-policy", STUDIO_CSP)
        response.headers.setdefault("x-content-type-options", "nosniff")
        response.headers.setdefault("referrer-policy", "no-referrer")
        return response

    # Added last so it runs first: refuses DNS-rebinding requests for unknown host names.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(studio.settings.allowed_hosts))

    # Registered last so it runs before everything else. Tailscale Funnel marks proxied
    # public-Internet requests with this header; Studio is tailnet-only and refuses them.
    @app.middleware("http")
    async def refuse_funnel(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        flag = request.headers.get(FUNNEL_HEADER)
        if flag is not None and flag.strip().lower() not in FUNNEL_FALSE:
            return JSONResponse(
                {"detail": "Tailscale Funnel requests are refused"}, status_code=403
            )
        return await call_next(request)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        shell = _shell(request)
        return templates.TemplateResponse(
            request,
            "error.html",
            {
                **shell,
                "status": exc.status_code,
                "detail": i18n.lookup(shell["locale"], str(exc.detail)),
                "last_sync": last_sync(),
                "query": "",
            },
            status_code=exc.status_code,
        )

    def last_sync() -> SyncRun | None:
        return stock.store.get(SyncRun, "last")

    def render(request: Request, name: str, **context: Any) -> HTMLResponse:
        return templates.TemplateResponse(
            request, name, {**_shell(request), "last_sync": last_sync(), "query": "", **context}
        )

    def require_topic(topic_id: str) -> Topic:
        topic = stock.topic(topic_id)
        if topic is None:
            raise HTTPException(404, "No topic with this address.")
        return topic

    def require_artifact(key: str) -> Artifact:
        artifact = artifacts.get(key)
        if artifact is None:
            raise HTTPException(404, "No artifact with this address.")
        return artifact

    def require_note(key: str) -> CompiledNote:
        note = lifecycle.note(key)
        if note is None:
            raise HTTPException(404, "No compiled note with this address.")
        return note

    def require_neighborhood(key: str) -> NoteNeighborhood:
        neighborhood = studio.graph.note(key)
        if neighborhood is None:
            raise HTTPException(404, "No compiled note with this address.")
        return neighborhood

    def require_capture(capture_id: str) -> Capture:
        capture = lifecycle.capture_record(capture_id)
        if capture is None:
            raise HTTPException(404, "No captured turn with this address.")
        return capture

    def note_summary(note: CompiledNote) -> dict[str, Any]:
        current = note.current
        return {
            "id": note.id,
            "type": current.type,
            "name": current.name,
            "aliases": note.aliases,
            "links": current.links,
            "created_at": note.created_at,
            "updated_at": note.updated_at,
            "curated_at": note.curated_at,
        }

    def note_view(note: CompiledNote) -> dict[str, Any]:
        captures = lifecycle.captures_of(note)
        return {
            "note": note,
            "links": lifecycle.links(note),
            "captures": captures,
            "topics": [t for t in stock.topics() if t.id in {c.topic_id for c in captures}],
        }

    def topic_view(topic: Topic) -> dict[str, Any]:
        return {"topic": topic, "artifacts": stock.artifacts_for(topic)}

    # -- pages ---------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request) -> HTMLResponse:
        notes = sorted(lifecycle.notes(), key=lambda n: n.updated_at, reverse=True)
        return render(
            request,
            "home.html",
            recent=stock.recent(),
            topics=[topic_view(t) for t in stock.topics()],
            notes=notes,
            artifacts=artifacts.all(),
        )

    @app.get("/search", response_class=HTMLResponse)
    def search(request: Request, q: str = "") -> HTMLResponse:
        hits = stock.search(q) if q.strip() else []
        views = [
            {"hit": h, "artifacts": stock.artifacts_for(h.topic) if h.topic else []} for h in hits
        ]
        return render(request, "search.html", query=q, results=views)

    @app.get("/topics", response_class=HTMLResponse)
    def topics(request: Request) -> HTMLResponse:
        views = [topic_view(t) for t in stock.topics()]
        knowledge_map = build_map([(v["topic"], v["artifacts"]) for v in views], artifacts.all())
        return render(request, "topics.html", topics=views, knowledge_map=knowledge_map)

    @app.get("/topics/{topic_id}", response_class=HTMLResponse)
    def topic_page(request: Request, topic_id: str) -> HTMLResponse:
        topic = require_topic(topic_id)
        evidence = stock.evidence(topic_id)
        return render(
            request,
            "topic.html",
            **topic_view(topic),
            related=stock.related_topics(topic),
            notes=lifecycle.notes_for_topics({topic.id}),
            source_count=len(evidence),
            topic_map=build_topic_map(topic, evidence),
        )

    @app.get("/topics/{topic_id}/sources", response_class=HTMLResponse)
    def topic_sources(request: Request, topic_id: str) -> HTMLResponse:
        topic = require_topic(topic_id)
        return render(request, "sources.html", topic=topic, messages=stock.evidence(topic_id))

    @app.get("/artifacts", response_class=HTMLResponse)
    def artifact_library(request: Request) -> HTMLResponse:
        views = [{"artifact": a, "topics": stock.topics_for(a)} for a in artifacts.all()]
        return render(request, "artifacts.html", artifacts=views)

    @app.get("/artifacts/{key}", response_class=HTMLResponse)
    def artifact_page(request: Request, key: str, version: int | None = None) -> HTMLResponse:
        artifact = require_artifact(key)
        shown = artifacts.version(key, version or artifact.current_version)
        if shown is None:
            raise HTTPException(404, "This artifact has no such version.")
        topics = stock.topics_for(artifact)
        return render(
            request,
            "artifact.html",
            artifact=artifact,
            shown=shown,
            versions=list(reversed(artifacts.versions(key))),
            topics=topics,
            notes=lifecycle.notes_for_topics({t.id for t in topics}),
            sandbox=FRAME_SANDBOX,
        )

    def stored_html(key: str, number: int) -> bytes:
        """The verified stored bytes of one version; missing or modified ones fail closed."""
        try:
            html = artifacts.content(key, number)
        except ArtifactIntegrityError as exc:
            raise HTTPException(500, "The stored HTML failed its integrity check.") from exc
        if html is None:
            raise HTTPException(404, "No stored HTML for this version.")
        return html

    @app.get("/artifacts/{key}/versions/{number}/content")
    def artifact_content(key: str, number: int) -> Response:
        return Response(
            stored_html(key, number),
            media_type="text/html; charset=utf-8",
            headers={
                "content-security-policy": ARTIFACT_CSP,
                "cache-control": "private, max-age=31536000, immutable",
            },
        )

    # -- Artifact review: the stored HTML framed in Studio chrome, plus owner questions --

    @app.get("/artifacts/{key}/versions/{number}/review-frame")
    def artifact_review_frame(key: str, number: int, nonce: str = "") -> Response:
        """The stored bytes unchanged, then the bridge, in the same opaque sandbox."""
        try:
            script = bridge(nonce)
        except ValueError as exc:
            raise HTTPException(400, "This review frame address is not valid.") from exc
        return Response(
            stored_html(key, number) + script.encode(),
            media_type="text/html; charset=utf-8",
            headers={"content-security-policy": ARTIFACT_CSP, "cache-control": "no-store"},
        )

    def require_version(key: str, number: int) -> tuple[Artifact, ArtifactVersion]:
        artifact = require_artifact(key)
        version = artifacts.version(key, number)
        if version is None:
            raise HTTPException(404, "This artifact has no such version.")
        return artifact, version

    def review(
        request: Request,
        artifact: Artifact,
        version: ArtifactVersion,
        *,
        status: int = 200,
        form: dict[str, str] | None = None,
        error: str | None = None,
        answered: dict[str, str] | None = None,
        fresh: bool = False,
    ) -> HTMLResponse:
        token = (not fresh and request.cookies.get(CSRF_COOKIE)) or secrets.token_urlsafe(32)
        response = render(
            request,
            "review.html",
            artifact=artifact,
            shown=version,
            sandbox=FRAME_SANDBOX,
            nonce=secrets.token_hex(16),  # binds the review script to this page's frame
            snapshot={"message": SNAPSHOT_MESSAGE_MAX, "context": MAX_SNAPSHOT},
            csrf=token,
            form=form or {"area": "", "question": ""},
            error=error,
            answered=answered,
            limits={"area": MAX_AREA, "question": MAX_QUESTION},
        )
        response.status_code = status
        # The form must post its Origin; same-origin keeps it off every other request.
        response.headers["referrer-policy"] = "same-origin"
        response.headers["content-security-policy"] = REVIEW_CSP
        response.set_cookie(CSRF_COOKIE, token, httponly=True, samesite="lax", path="/artifacts")
        return response

    @app.get("/artifacts/{key}/versions/{number}/review", response_class=HTMLResponse)
    def artifact_review(request: Request, key: str, number: int) -> HTMLResponse:
        return review(request, *require_version(key, number))

    @app.post("/artifacts/{key}/versions/{number}/questions", response_class=HTMLResponse)
    async def artifact_question(request: Request, key: str, number: int) -> HTMLResponse:
        artifact, version = require_version(key, number)
        # The guard refuses foreign origins; a question also requires the page's own.
        source = request.headers.get("origin") or request.headers.get("referer")
        if not (source and _same_origin(source, request)):
            raise HTTPException(403, "This question did not come from a Studio page.")
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_FORM_BYTES:
                raise HTTPException(413, "This question is too large.")
        try:
            fields = parse_qs(body.decode("utf-8", "replace"), max_num_fields=MAX_FORM_FIELDS)
        except ValueError as exc:
            raise HTTPException(400, "This question has too many fields.") from exc
        names = ("csrf", "area", "question", "rendered")
        given = {name: (fields.get(name) or [""])[0] for name in names}
        cookie = request.cookies.get(CSRF_COOKIE) or ""
        if not (cookie and secrets.compare_digest(cookie.encode(), given["csrf"].encode())):
            # Same origin, stale token (another tab or an expired cookie): keep the text.
            typed = {"area": given["area"], "question": given["question"]}
            return review(
                request, artifact, version, status=403, form=typed, error="expired", fresh=True
            )
        area, question, problem = clean(given["area"], given["question"])
        form = {"area": area, "question": question}
        if problem is None and len(given["rendered"]) > MAX_SNAPSHOT:
            problem = "snapshot"
        if problem:
            return review(request, artifact, version, status=422, form=form, error=problem)
        locale = i18n.resolve_locale(request.cookies.get(i18n.LOCALE_COOKIE))

        def answer_it() -> str:
            # Reading and hashing the stored HTML, building the context and Hermes all stay
            # off the event loop. Missing or modified HTML fails closed even with a snapshot.
            html = stored_html(key, number)
            # The browser's snapshot of the rendered screen is preferred: script-drawn
            # Artifacts show little in their stored HTML. It is context, never identity.
            screen = screen_text(given["rendered"])
            context = screen or project(html)
            return studio.ask(
                compose(
                    version.title,
                    key,
                    number,
                    area,
                    question,
                    context,
                    locale,
                    rendered=bool(screen),
                )
            )

        with studio.questions_in_flight.hold(question_key(key, number, area, question)) as free:
            # A double-click or a second tab asking the same thing waits for the first answer.
            if not free or not studio.question_limit.allow():
                return review(request, artifact, version, status=429, form=form, error="busy")
            try:
                answer = await run_in_threadpool(answer_it)
            except HermesError as exc:
                # Only the category: Hermes output can echo the prompt and the owner's words.
                log.warning(
                    "Hermes did not answer a question on %s version %d (%s)",
                    key,
                    number,
                    type(exc).__name__,
                )
                return review(request, artifact, version, status=502, form=form, error="answer")
        return review(request, artifact, version, answered={**form, "answer": answer})

    @app.get("/notes", response_class=HTMLResponse)
    def note_library(request: Request) -> HTMLResponse:
        notes = lifecycle.notes()
        groups = [(t, [n for n in notes if n.current.type == t]) for t in FOLDERS]
        return render(request, "notes.html", groups=[(t, ns) for t, ns in groups if ns])

    @app.get("/notes/{key}", response_class=HTMLResponse)
    def note_page(request: Request, key: str) -> HTMLResponse:
        note = require_note(key)
        hood = studio.graph.note(key)  # None while the derived vault lacks the note
        drawing = draw_neighborhood(note.id, note.current.name, hood) if hood else None
        return render(request, "note.html", **note_view(note), graph=hood, drawing=drawing)

    @app.get("/graph", response_class=HTMLResponse)
    def wiki_graph(request: Request) -> HTMLResponse:
        graph = studio.graph.wiki()
        names = {n.key: n.name for n in graph.nodes}
        return render(request, "graph.html", graph=graph, drawing=draw_wiki(graph), names=names)

    @app.get("/recall", response_class=HTMLResponse)
    def recall_page(
        request: Request,
        q: str = "",
        strategy: Annotated[list[str], Query()] = [],  # noqa: B006 - FastAPI copies defaults
        top_k: str = "5",
        days_back: str = "7",
        budget: str = "1000",
        history: str = "",
    ) -> HTMLResponse:
        form = {
            "q": q,
            "strategies": strategy or list(STRATEGIES),
            "top_k": top_k,
            "days_back": days_back,
            "budget": budget,
            "history": bool(history),
        }
        found = None
        if q.strip():
            try:
                query = ContextQuery.model_validate(
                    {
                        "query": q,
                        "strategies": form["strategies"],
                        "top_k": top_k,
                        "days_back": days_back,
                        "token_budget": budget,
                        "include_history": bool(history),
                    }
                )
            except ValidationError as exc:
                raise HTTPException(422, "This recall request is not valid.") from exc
            found = studio.recall.context(query, record=False)  # diagnostics never record
        return render(
            request, "recall.html", form=form, strategies=STRATEGIES, recall=found, query=q
        )

    @app.get("/captures", response_class=HTMLResponse)
    def chronicle(request: Request) -> HTMLResponse:
        return render(
            request,
            "captures.html",
            captures=lifecycle.captures(),
            notes={n.id: n for n in lifecycle.notes()},
            topics={t.id: t for t in stock.topics()},
        )

    @app.get("/locale/{code}")
    def switch_locale(code: str, next: str = "/") -> RedirectResponse:
        if code not in i18n.LOCALES:
            raise HTTPException(404, "No such language.")
        response = RedirectResponse(_local_path(next), status_code=303)
        response.set_cookie(
            i18n.LOCALE_COOKIE,
            code,
            max_age=i18n.LOCALE_MAX_AGE,
            httponly=True,
            samesite="lax",
        )
        return response

    @app.get("/health", response_class=HTMLResponse)
    def health_page(request: Request) -> HTMLResponse:
        return render(request, "health.html", health=health.check(studio))

    @app.get("/benchmark", response_class=HTMLResponse)
    def benchmark_page(request: Request) -> HTMLResponse:
        return render(request, "benchmark.html", result=benchmark.run())

    @app.get("/status", response_class=HTMLResponse)
    def status(request: Request) -> HTMLResponse:
        return render(request, "status.html", settings=studio.settings)

    # -- JSON API ------------------------------------------------------------

    def registration(result: RegisterResult) -> dict[str, Any]:
        return {
            "status": result.status,
            "artifact": _dump(result.artifact),
            "version": _dump(result.version),
            "url": studio.artifact_url(result.artifact.id),
        }

    @app.post("/api/artifacts")
    async def api_register(request: Request) -> JSONResponse:
        limit = artifacts.max_bytes * 2 + JSON_OVERHEAD  # JSON escaping may double the size
        if int(request.headers.get("content-length") or 0) > limit:
            raise HTTPException(413, "artifact registration is too large")
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > limit:
                raise HTTPException(413, "artifact registration is too large")
        try:
            data = ArtifactIn.model_validate(json.loads(body))
        except (json.JSONDecodeError, UnicodeDecodeError, ValidationError) as exc:
            raise HTTPException(422, f"invalid artifact registration: {exc}") from exc
        html = data.html.encode("utf-8")
        if len(html) > artifacts.max_bytes:
            raise HTTPException(413, f"artifact HTML exceeds {artifacts.max_bytes} bytes")
        try:
            result = artifacts.register(
                ArtifactInput(
                    key=data.key,
                    title=data.title,
                    description=data.description,
                    html=html,
                    topic_ids=data.topic_ids,
                    source=SourceRef(**data.source.model_dump()) if data.source else None,
                    source_type=data.source_type,
                )
            )
        except ArtifactError as exc:
            raise HTTPException(422, str(exc)) from exc
        return JSONResponse(
            registration(result), status_code=201 if result.status != "unchanged" else 200
        )

    @app.get("/api/artifacts")
    def api_artifacts() -> Any:
        return _dump(artifacts.all())

    @app.get("/api/artifacts/{key}")
    def api_artifact(key: str) -> Any:
        artifact = require_artifact(key)
        versions: list[ArtifactVersion] = artifacts.versions(key)
        return _dump(
            {
                "artifact": artifact,
                "versions": versions,
                "topics": [t.id for t in stock.topics_for(artifact)],
                "url": studio.artifact_url(key),
            }
        )

    @app.get("/api/topics")
    def api_topics() -> Any:
        return _dump(stock.topics())

    @app.get("/api/topics/{topic_id}")
    def api_topic(topic_id: str) -> Any:
        topic = require_topic(topic_id)
        notes = lifecycle.notes_for_topics({topic.id})
        return _dump({**topic_view(topic), "notes": [note_summary(n) for n in notes]})

    @app.post("/api/captures")
    def api_capture(turn: TurnInput) -> JSONResponse:
        result = lifecycle.capture(turn)
        return JSONResponse(_dump(result), status_code=201 if result.status == "captured" else 200)

    @app.post("/api/curate")
    def api_curate(body: CurateIn) -> Any:
        return _dump(studio.curate(body.limit))

    @app.get("/api/captures")
    def api_captures() -> Any:
        return _dump(lifecycle.captures())

    @app.get("/api/captures/{capture_id}")
    def api_capture_record(capture_id: str) -> Any:
        capture = require_capture(capture_id)
        notes = [n for key in capture.note_ids if (n := lifecycle.note(key))]
        return _dump({"capture": capture, "notes": [note_summary(n) for n in notes]})

    @app.get("/api/notes")
    def api_notes() -> Any:
        return _dump([note_summary(n) for n in lifecycle.notes()])

    @app.get("/api/notes/{key}")
    def api_note(key: str) -> Any:
        view = note_view(require_note(key))
        return _dump({**view, "topics": [t.id for t in view["topics"]]})

    @app.get("/api/notes/{key}/graph")
    def api_note_graph(key: str) -> Any:
        return _dump(require_neighborhood(key))

    @app.get("/api/graph")
    def api_graph() -> Any:
        return _dump(studio.graph.wiki())

    @app.post("/api/graph/update")
    def api_graph_update() -> Any:
        return {"processed": studio.graph.update()}

    @app.post("/api/graph/rebuild")
    def api_graph_rebuild() -> Any:
        return studio.graph.rebuild()

    @app.get("/api/search")
    def api_search(q: str) -> Any:
        return _dump(stock.search(q))

    @app.post("/api/retrieve")
    def api_retrieve(body: RecallQuery) -> Any:
        return _dump(studio.recall.retrieve(body))

    @app.post("/api/recall")
    def api_recall(body: ContextQuery) -> Any:
        return _dump(studio.recall.context(body))

    @app.get("/api/health")
    def api_health() -> Any:
        return _dump(health.check(studio))

    @app.get("/api/benchmark")
    def api_benchmark() -> Any:
        return _dump(benchmark.run())

    @app.get("/api/status")
    def api_status() -> Any:
        return _dump(last_sync())

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app
