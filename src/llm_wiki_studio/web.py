"""FastAPI app: server-rendered diagram-first pages plus a JSON API."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from llm_wiki_studio import diagrams
from llm_wiki_studio.memory import CorrectionError
from llm_wiki_studio.models import Correction, Fact
from llm_wiki_studio.studio import MAX_QUESTION_CHARS, QuestionError, Studio

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["when"] = lambda dt: dt.strftime("%Y-%m-%d %H:%M UTC") if dt else "—"


class QuestionIn(BaseModel):
    question: str = Field(max_length=MAX_QUESTION_CHARS)


class CorrectionIn(BaseModel):
    statement: str = Field(min_length=1, max_length=2000)
    reason: str = Field(default="", max_length=500)


def _same_origin(source: str, request: Request) -> bool:
    """True when Origin/Referer names the address this request was sent to.

    Tailscale Serve may forward with Host rewritten and the public name in
    X-Forwarded-Host; a cross-site browser form cannot set either header.
    """
    netloc = urlsplit(source).netloc
    served_as = {request.headers.get("host"), request.headers.get("x-forwarded-host")}
    return bool(netloc) and netloc in served_as


def _dump(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [_dump(v) for v in value]
    if hasattr(value, "__dataclass_fields__"):
        return {k: _dump(getattr(value, k)) for k in value.__dataclass_fields__}
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def create_app(studio: Studio) -> FastAPI:
    app = FastAPI(title="LLM Wiki Studio", docs_url=None, redoc_url=None)
    memory = studio.memory
    allowed = studio.settings.allowed_hosts

    @app.middleware("http")
    async def reject_cross_origin_writes(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Any page open in the owner's browser could otherwise POST to the local Studio and
        # make Hermes act. Browsers send Origin (or Referer) on cross-site form posts; only
        # the Studio's own exact origin may write. Wildcards are for Host names only.
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            source = request.headers.get("origin") or request.headers.get("referer")
            if source and not _same_origin(source, request):
                return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        return await call_next(request)

    # Added last so it runs first: refuses DNS-rebinding requests for unknown host names.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return templates.TemplateResponse(
            request,
            "error.html",
            {"status": exc.status_code, "detail": exc.detail},
            status_code=exc.status_code,
        )

    def overview_data() -> dict[str, Any]:
        facts = memory.facts()
        return {
            "project": studio.settings.project,
            "hermes_home": str(studio.hermes.home),
            "counts": {
                "topics": len(memory.topics()),
                "evidence": len(memory.evidence()),
                "current_facts": sum(f.status == "current" for f in facts),
                "superseded_facts": sum(f.status == "superseded" for f in facts),
                "questions": len(memory.questions()),
            },
            "topics": memory.topic_summaries(),
        }

    def require_fact(fact_id: str) -> Fact:
        fact = memory.get_fact(fact_id)
        if fact is None:
            raise HTTPException(404, "unknown fact")
        return fact

    def apply_correction(fact_id: str, statement: str, reason: str) -> Correction:
        require_fact(fact_id)
        try:
            return memory.correct(fact_id, statement, reason=reason)
        except CorrectionError as exc:
            raise HTTPException(409, str(exc)) from exc

    # -- pages ---------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request, q: str = "") -> HTMLResponse:
        data = overview_data()
        return templates.TemplateResponse(
            request,
            "overview.html",
            {
                **data,
                "map": diagrams.topic_map(data["project"], data["topics"], memory.facts()),
                "query": q,
                "hits": memory.search(q) if q.strip() else [],
                "questions": memory.questions()[:10],
                "sessions": studio.sessions(),
                "tasks": studio.tasks(),
                "max_question": MAX_QUESTION_CHARS,
            },
        )

    @app.get("/topics/{topic_id}", response_class=HTMLResponse)
    def topic_page(request: Request, topic_id: str) -> HTMLResponse:
        topic = memory.topic(topic_id)
        if topic is None:
            raise HTTPException(404, "unknown topic")
        return templates.TemplateResponse(
            request,
            "topic.html",
            {
                "project": studio.settings.project,
                "topic": topic,
                "chains": diagrams.decision_chains(memory, topic_id),
                "timeline": diagrams.timeline(memory, topic_id),
                "transitions": diagrams.transitions(memory, topic_id),
                "evidence": memory.evidence(topic_id),
            },
        )

    @app.post("/ask")
    def ask_form(question: str = Form(...)) -> RedirectResponse:
        try:
            studio.ask(question)
        except QuestionError as exc:
            raise HTTPException(422, str(exc)) from exc
        return RedirectResponse("/#answers", status_code=303)

    @app.post("/facts/{fact_id}/correct")
    def correct_form(
        fact_id: str, statement: str = Form(...), reason: str = Form("")
    ) -> RedirectResponse:
        correction = apply_correction(fact_id, statement, reason)
        fact = require_fact(correction.replacement_id)
        return RedirectResponse(f"/topics/{fact.topic_id}#transitions", status_code=303)

    # -- JSON API ------------------------------------------------------------

    @app.get("/api/overview")
    def api_overview() -> Any:
        return _dump(overview_data())

    @app.get("/api/topics/{topic_id}")
    def api_topic(topic_id: str) -> Any:
        topic = memory.topic(topic_id)
        if topic is None:
            raise HTTPException(404, "unknown topic")
        return _dump(
            {
                "topic": topic,
                "facts": memory.facts(topic_id),
                "evidence": memory.evidence(topic_id),
                "chains": [
                    [f.id for f in chain] for chain in diagrams.decision_chains(memory, topic_id)
                ],
            }
        )

    @app.get("/api/facts/{fact_id}")
    def api_fact(fact_id: str) -> Any:
        return _dump({"fact": require_fact(fact_id), "history": memory.history(fact_id)})

    @app.post("/api/facts/{fact_id}/corrections", status_code=201)
    def api_correct(fact_id: str, body: CorrectionIn) -> Any:
        return _dump(apply_correction(fact_id, body.statement, body.reason))

    @app.get("/api/search")
    def api_search(q: str) -> Any:
        return _dump(memory.search(q))

    @app.get("/api/sessions")
    def api_sessions() -> Any:
        return _dump(studio.sessions())

    @app.get("/api/tasks")
    def api_tasks() -> Any:
        return _dump(studio.tasks())

    @app.get("/api/questions")
    def api_questions() -> Any:
        return _dump(memory.questions())

    @app.post("/api/questions")
    def api_ask(body: QuestionIn) -> JSONResponse:
        try:
            record = studio.ask(body.question)
        except QuestionError as exc:
            raise HTTPException(422, str(exc)) from exc
        return JSONResponse(_dump(record), status_code=502 if record.error else 201)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app
