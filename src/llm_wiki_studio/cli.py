"""Command line entry point: init, sync, serve, artifact, idea, capture, curate, rebuild-vault,
graph, retrieve, recall, health, recover, backup, restore, benchmark, the agent memory MCP server
and its Hermes enablement."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, get_args

from pydantic import BaseModel, ValidationError

from llm_wiki_studio import backup
from llm_wiki_studio.artifacts import ArtifactError, ArtifactInput
from llm_wiki_studio.config import PREFIX, Settings
from llm_wiki_studio.hermes import HermesClient, HermesError
from llm_wiki_studio.hermes_integration import HermesIntegration, IntegrationError
from llm_wiki_studio.ideas import (
    IdeaCreate,
    IdeaError,
    IdeaQuery,
    IdeaRead,
    IdeaSource,
    IdeaUpdate,
)
from llm_wiki_studio.lifecycle import MAX_BATCH, CurationLimitError, TurnInput
from llm_wiki_studio.models import IdeaStatus, SourceRef, SyncRun
from llm_wiki_studio.recall import STRATEGIES, ContextQuery, RecallQuery
from llm_wiki_studio.studio import Studio
from llm_wiki_studio.sync import SyncError


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _report(run: SyncRun) -> None:
    print(
        f"Synchronized: {run.listed} listed, {run.matched} matched, {run.changed} changed, "
        f"{run.curated} summarized, {run.excluded} excluded"
    )
    for error in run.errors:
        print(f"warning: {error}", file=sys.stderr)


def _read_html(path: Path, max_bytes: int) -> bytes:
    if not path.is_file():
        raise ArtifactError(f"{path} is not a readable file")
    if path.stat().st_size > max_bytes:
        raise ArtifactError(f"{path} is larger than {max_bytes} bytes")
    return path.read_bytes()


def _add_artifact(studio: Studio, args: argparse.Namespace) -> None:
    source = None
    if args.session_id or args.chat_id or args.message_id or args.source_url:
        if args.source_url and not args.source_url.startswith("https://"):
            raise ArtifactError("--source-url must be an https:// URL")
        source = SourceRef(
            session_id=args.session_id,
            chat_id=args.chat_id,
            platform_message_id=args.message_id,
            url=args.source_url,
        )
    result = studio.stock.artifacts.register(
        ArtifactInput(
            key=args.key,
            title=args.title,
            description=args.description,
            html=_read_html(args.file, studio.settings.max_artifact_bytes),
            topic_ids=args.topic,
            source=source,
            source_type=args.source_type,
        )
    )
    print(
        json.dumps(
            {
                "status": result.status,
                "key": result.artifact.id,
                "version": result.version.version,
                "current_version": result.artifact.current_version,
                "url": studio.artifact_url(result.artifact.id),
            }
        )
    )


def _idea(studio: Studio, args: argparse.Namespace) -> None:
    """One Ideas operation; prints the resulting record (or the list) as JSON."""
    ideas = studio.stock.ideas
    result: BaseModel
    if args.action == "list":
        given = {"query": args.query, "status": args.status, "scope": args.scope}
        result = ideas.list(IdeaQuery(**given, limit=args.limit))
    elif args.action == "show":
        result = ideas.read(IdeaRead(id=args.id))
    else:
        fields: dict[str, Any] = {"title": args.title, "body": args.body, "scope": args.scope}
        for name, ids in (("topic_ids", args.topic), ("artifact_ids", args.artifact)):
            fields[name] = None if ids is None else [i for i in ids if i]  # --topic '' clears
        source = {name: getattr(args, name) for name in IdeaSource.model_fields}
        sources = [source] if any(v is not None for v in source.values()) else []
        fields = {name: value for name, value in fields.items() if value is not None}
        if args.action == "add":
            result = ideas.create(IdeaCreate.model_validate({**fields, "sources": sources}))
        else:
            fields |= {"id": args.id, "status": args.status, "reason": args.reason}
            fields |= {"adopted_issue": args.issue, "add_sources": sources}
            result = ideas.update(IdeaUpdate.model_validate(fields))
    print(result.model_dump_json())


def _capture(studio: Studio, args: argparse.Namespace) -> None:
    turn = TurnInput(
        source=args.source,
        session_id=args.session_id,
        turn_id=args.turn_id,
        user=args.user,
        assistant=args.assistant,
        occurred_at=args.at,
        context=args.context,
        topic_id=args.topic,
        url=args.source_url,
    )
    print(studio.lifecycle.capture(turn).model_dump_json())


def _curate(studio: Studio, args: argparse.Namespace) -> int:
    """One run (waiting for a run in progress), or `--catch-up` runs, one JSON line each.

    Fails when a catch-up run curates nothing while turns are still pending."""
    if args.auto:  # the owner of automatic curation, holding the lock it was handed
        for run in studio.serve_requests(os.fdopen(args.lock_fd, "a")):
            print(run.model_dump_json())
        return 0
    if not args.catch_up:
        print(studio.curate(args.limit, wait=True).model_dump_json())
        return 0
    if args.max_batches < 1:
        raise CurationLimitError("--max-batches must be at least 1")
    stuck = False
    for run in studio.catch_up(args.limit, args.max_batches):
        pending = studio.lifecycle.pending()
        print(json.dumps({**run.model_dump(mode="json"), "pending": pending}))
        stuck = run.curated == 0 and pending > 0
    return 1 if stuck else 0


def _idea_parser(idea: argparse.ArgumentParser) -> None:
    actions = idea.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="save one Idea; prints it as JSON")
    update = actions.add_parser("update", help="change only the given fields of one Idea")
    update.add_argument("id")
    for command in (add, update):
        command.add_argument("--title", required=command is add)
        command.add_argument("--body")
        command.add_argument("--scope", help="project, product or theme; blank: unclassified")
        command.add_argument("--topic", action="append", help="related topic id (repeatable)")
        command.add_argument("--artifact", action="append", help="related artifact (repeatable)")
        source = command.add_argument_group("source", "where the Idea was said, as far as known")
        source.add_argument("--session-id")
        source.add_argument("--message-uid")
        source.add_argument("--platform", help="for example discord")
        source.add_argument("--speaker", help="name of who said it; stored only when given")
        source.add_argument("--speaker-id", help="their user id on the platform")
        source.add_argument("--chat-id", help="Discord thread or channel id")
        source.add_argument("--message-id", dest="platform_message_id", help="Discord message id")
        source.add_argument("--source-url", dest="url", help="https:// link to the message")
        source.add_argument("--source-at", dest="timestamp", help="ISO 8601 with a UTC offset")
    statuses = get_args(IdeaStatus)
    update.add_argument("--status", choices=statuses, help="records a decision; starts no work")
    update.add_argument("--reason", default="", help="why the status changes")
    update.add_argument("--issue", help="an existing Issue URL or reference; blank removes it")
    update.epilog = "--topic and --artifact replace the related ids; pass '' to remove them all."
    found = actions.add_parser("list", help="list or search Ideas, newest updated first")
    found.add_argument("--query", default="", help="words in the title, body or scope")
    found.add_argument("--status", choices=statuses)
    found.add_argument("--scope", default="", help="text the scope contains")
    found.add_argument("--limit", type=int, default=20)
    actions.add_parser("show", help="print one Idea").add_argument("id")


def _parser(settings: Settings) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="llm-wiki-studio", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create the local runtime data directory")

    sync = sub.add_parser("sync", help="synchronize configured Hermes Discord threads once")
    sync.add_argument("--watch", action="store_true", help="keep synchronizing until stopped")
    sync.add_argument("--interval", type=float, default=settings.sync_interval)

    serve = sub.add_parser("serve", help="run the Studio web app")
    serve.add_argument("--host", default=settings.host)
    serve.add_argument("--port", type=int, default=settings.port)
    serve.add_argument(
        "--sync-interval",
        type=float,
        default=0,
        help="also synchronize every N seconds in the background (0 disables)",
    )

    artifact = sub.add_parser("artifact", help="store or list visual HTML artifacts")
    actions = artifact.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="register a self-contained HTML file as a version")
    add.add_argument("--key", required=True, help="stable artifact key, e.g. atlas-architecture")
    add.add_argument("--file", required=True, type=Path)
    add.add_argument("--title", required=True)
    add.add_argument("--description", default="")
    add.add_argument("--topic", action="append", default=[], help="topic id (repeatable)")
    add.add_argument("--session-id", help="Hermes session that produced the artifact")
    add.add_argument("--chat-id", help="Discord thread or channel id of the request")
    add.add_argument("--message-id", help="Discord message id of the request")
    add.add_argument("--source-url", help="Discord jump URL of the request")
    add.add_argument("--source-type", choices=["hermes", "import", "manual"], default="manual")
    actions.add_parser("list", help="list stored artifacts")

    _idea_parser(sub.add_parser("idea", help="save, find, read or change uncommitted Ideas"))

    capture = sub.add_parser("capture", help="capture one agent turn into the chronicle")
    capture.add_argument("--source", default="hermes", help="system the turn came from")
    capture.add_argument("--session-id", required=True)
    capture.add_argument("--turn-id", help="stable id of the turn (default: its content hash)")
    capture.add_argument("--user", required=True, help="the user's message")
    capture.add_argument("--assistant", required=True, help="the assistant's reply")
    capture.add_argument("--at", help="when the turn happened (ISO 8601; default: now)")
    capture.add_argument("--context", default="primary", help="only primary turns are kept")
    capture.add_argument("--topic", help="Studio topic id the turn belongs to")
    capture.add_argument("--source-url", help="https:// link to the turn")
    curate = sub.add_parser("curate", help="compile pending captured turns into wiki notes")
    curate.add_argument("--limit", type=int, default=MAX_BATCH, help="turns per run")
    mode = curate.add_mutually_exclusive_group()
    mode.add_argument(
        "--catch-up",
        action="store_true",
        help="repeat bounded runs until nothing is pending or a run makes no progress",
    )
    mode.add_argument("--auto", action="store_true", help=argparse.SUPPRESS)  # after capture
    curate.add_argument("--lock-fd", type=int, help=argparse.SUPPRESS)  # handed by capture
    curate.add_argument(
        "--max-batches", type=int, default=10, help="most runs of one --catch-up (default 10)"
    )
    sub.add_parser("rebuild-vault", help="delete and rebuild the derived llmwiki vault")
    graph = sub.add_parser("graph", help="maintain or inspect the compiled-note link graph")
    graph_actions = graph.add_subparsers(dest="action", required=True)
    graph_actions.add_parser("update", help="re-read vault files changed since the last update")
    graph_actions.add_parser(
        "rebuild", help="rebuild the vault from the records, then the link graph from it"
    )
    graph_actions.add_parser("health", help="print nodes, links, dead links and orphans as JSON")
    for name, text in (
        ("retrieve", "rank compiled notes and chronicle days for a query, as JSON"),
        ("recall", "assemble recalled knowledge into a token-budget context block, as JSON"),
    ):
        command = sub.add_parser(name, help=text)
        command.add_argument("query")
        command.add_argument(
            "--strategy",
            action="append",
            choices=STRATEGIES,
            help="retrieval strategy (repeatable; default: all)",
        )
        command.add_argument("--top-k", type=int, default=5)
        command.add_argument("--days-back", type=int, default=7, help="temporal window in days")
        command.add_argument(
            "--history", action="store_true", help="also return superseded revisions, marked"
        )
        if name == "recall":
            command.add_argument("--budget", type=int, default=1000, help="token budget")
    backup = sub.add_parser(
        "backup",
        help="write a deterministic archive of the authoritative records and artifact versions",
    )
    backup.add_argument("output", type=Path, help="the archive to write (never overwritten)")
    restore = sub.add_parser(
        "restore",
        help="verify a backup, restore it into a new or empty data directory, then rebuild "
        "its derived vault, index and graph",
    )
    restore.add_argument("archive", type=Path)
    restore.add_argument(
        "--into", required=True, type=Path, help="a new or empty data directory; never merged"
    )
    sub.add_parser(
        "health",
        help="report authority defects and derived drift as JSON (exit 1 unless healthy)",
    )
    sub.add_parser(
        "recover",
        help="delete and rebuild the derived vault, index and graph from the authority, then "
        "report health as JSON (refused while the authority has defects)",
    )
    bench = sub.add_parser(
        "benchmark",
        help="compare recall disabled vs enabled on the synthetic corpus, in a throwaway "
        "directory, as JSON (exit 1 if a check fails)",
    )
    bench.add_argument("--output", type=Path, help="also write the JSON result to this file")
    sub.add_parser(
        "mcp",
        help="serve the agent memory tools over MCP stdio (needs LLM_WIKI_STUDIO_DATA_DIR)",
    )
    hermes = sub.add_parser("hermes", help="enable the memory protocol in one Hermes home")
    hermes.add_argument(
        "action",
        choices=["enable", "disable", "status"],
        help="enable or disable the Studio MCP server and protocol skill, or show their status",
    )
    hermes.add_argument(
        "--hermes-home",
        required=True,
        type=Path,
        help="the Hermes home (profile directory) to change; never assumed",
    )
    return parser


def _recall(studio: Studio, args: argparse.Namespace) -> None:
    query = {
        "query": args.query,
        "strategies": args.strategy or list(STRATEGIES),
        "top_k": args.top_k,
        "days_back": args.days_back,
        "include_history": args.history,
    }
    if args.command == "recall":
        found = studio.recall.context(ContextQuery(**query, token_budget=args.budget))
        print(found.model_dump_json())
    else:
        print(studio.recall.retrieve(RecallQuery(**query)).model_dump_json())


def _benchmark(output: Path | None) -> int:
    from llm_wiki_studio import benchmark

    result = benchmark.run()
    text = result.model_dump_json(indent=2)
    if output is not None:
        output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if result.passed else 1


def _recover(studio: Studio) -> int:
    from llm_wiki_studio import health

    authority = health.authority(studio)  # derived state may be corrupt: only this decides
    if authority.status != "ok":
        print(health.check(studio).model_dump_json(indent=2))
        print(
            "error: the authority has defects; restore it from a backup (restore) first",
            file=sys.stderr,
        )
        return 1
    before = health.check(studio).status
    studio.recover()
    after = health.check(studio)
    report = {
        "before": before,
        "after": after.model_dump(mode="json"),
        # Rebuilt from the records: vault, index and link graph, so search, graph and
        # recall content match a stock never recalled. Memory strength is derived recall
        # history and starts again from nothing, so rankings it changed may differ.
        "reset": ["memory strength"],
    }
    print(json.dumps(report, indent=2))
    return 0 if after.status == "ok" else 1


def _hermes(settings: Settings, args: argparse.Namespace) -> None:
    """Changes only the named Hermes home; never opens or creates the Studio data."""
    integration = HermesIntegration(
        HermesClient(
            settings.hermes_command,
            home=Path(args.hermes_home).expanduser().absolute(),
            timeout=settings.hermes_timeout,
        ),
        data_dir=settings.data_dir,
        curator=settings.curator,
    )
    status = getattr(integration, args.action)()
    print(status.model_dump_json())


def main(argv: list[str] | None = None) -> int:
    settings = Settings.from_env()
    args = _parser(settings).parse_args(argv)
    explicit = args.command == "mcp" or (args.command == "hermes" and args.action == "enable")
    if explicit and not os.environ.get(PREFIX + "DATA_DIR"):
        # An agent starts the server from any directory: never guess where the data lives.
        what = "the mcp server" if args.command == "mcp" else "hermes enable"
        print(f"error: {what} needs {PREFIX}DATA_DIR set explicitly", file=sys.stderr)
        return 2
    try:
        if args.command == "hermes":
            _hermes(settings, args)
            return 0
        if args.command == "benchmark":  # never opens the configured data directory
            return _benchmark(args.output)
        if args.command == "restore":  # writes only into the named directory
            target = args.into.expanduser().absolute()
            manifest = backup.restore(args.archive, target)
            Studio(replace(settings, data_dir=target)).recover()
            print(manifest.model_dump_json(indent=2))
            return 0
        studio = Studio(settings)
        if args.command == "init":
            studio.stock.wiki.init()
            print(f"Studio data directory: {settings.data_dir}")
        elif args.command == "sync" and args.watch:
            studio.sync()  # fail fast on configuration errors before looping
            studio.syncer.watch(args.interval, threading.Event())
        elif args.command == "sync":
            _report(studio.sync())
        elif args.command == "artifact" and args.action == "add":
            _add_artifact(studio, args)
        elif args.command == "idea":
            _idea(studio, args)
        elif args.command == "capture":
            _capture(studio, args)
        elif args.command == "curate":
            return _curate(studio, args)
        elif args.command == "backup":
            print(backup.export(studio.stock, args.output).model_dump_json(indent=2))
        elif args.command == "health":
            from llm_wiki_studio import health

            report = health.check(studio)
            print(report.model_dump_json(indent=2))
            return 0 if report.status == "ok" else 1
        elif args.command == "recover":
            return _recover(studio)
        elif args.command == "rebuild-vault":
            studio.rebuild_vault()
            print(f"Rebuilt {studio.stock.wiki.vault_path}")
        elif args.command == "graph" and args.action == "update":
            print(json.dumps({"processed": studio.graph.update()}))
        elif args.command == "graph" and args.action == "rebuild":
            print(json.dumps(studio.graph.rebuild()))
        elif args.command == "graph":
            print(studio.graph.wiki().model_dump_json())
        elif args.command in ("retrieve", "recall"):
            _recall(studio, args)
        elif args.command == "mcp":
            from llm_wiki_studio.mcp_server import create_server
            from llm_wiki_studio.memory import MemoryService

            create_server(MemoryService(studio)).run("stdio")
        elif args.command == "artifact":
            for a in studio.stock.artifacts.all():
                print(f"{a.id}\t{a.current_version}\t{a.title}\t{studio.artifact_url(a.id)}")
        else:
            import uvicorn

            from llm_wiki_studio.web import create_app

            if not _is_loopback(args.host):
                print(f"warning: listening on non-loopback host {args.host}", file=sys.stderr)
            uvicorn.run(
                create_app(studio, sync_interval=args.sync_interval), host=args.host, port=args.port
            )
    except (
        SyncError,
        ArtifactError,
        IdeaError,
        backup.BackupError,
        CurationLimitError,
        HermesError,
        IntegrationError,
        ValidationError,
        OSError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
