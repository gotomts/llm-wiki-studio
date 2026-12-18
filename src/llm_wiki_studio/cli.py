"""Command line entry point: init, sync, serve, artifact add/list."""

from __future__ import annotations

import argparse
import ipaddress
import json
import sys
import threading
from pathlib import Path

from pydantic import ValidationError

from llm_wiki_studio.artifacts import ArtifactError, ArtifactInput
from llm_wiki_studio.config import Settings
from llm_wiki_studio.models import SourceRef, SyncRun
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
    return parser


def main(argv: list[str] | None = None) -> int:
    settings = Settings.from_env()
    args = _parser(settings).parse_args(argv)
    studio = Studio(settings)
    try:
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
    except (SyncError, ArtifactError, ValidationError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
