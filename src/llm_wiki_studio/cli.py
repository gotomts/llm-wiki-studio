"""Command line entry point: init, ingest, serve."""

from __future__ import annotations

import argparse
import ipaddress
import sys
from pathlib import Path

from llm_wiki_studio.config import Settings
from llm_wiki_studio.hermes import HermesError
from llm_wiki_studio.hermes_export import ExportError, parse_export
from llm_wiki_studio.memory import IngestResult
from llm_wiki_studio.studio import Studio


def _report(result: IngestResult) -> None:
    print(
        f"Ingested topic {result.topic_id}: "
        f"{result.evidence_total} evidence (+{result.evidence_added} new), "
        f"{result.facts_total} facts (+{result.facts_added} new)"
    )


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def main(argv: list[str] | None = None) -> int:
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(prog="llm-wiki-studio", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create the local runtime data directory")
    ingest = sub.add_parser("ingest", help="ingest one Hermes session")
    source = ingest.add_mutually_exclusive_group(required=True)
    source.add_argument("--session-id", help="Hermes session id to export (with --redact)")
    source.add_argument("--export-file", type=Path, help="an existing single-session JSONL export")
    serve = sub.add_parser("serve", help="run the Studio web app")
    serve.add_argument("--host", default=settings.host)
    serve.add_argument("--port", type=int, default=settings.port)
    args = parser.parse_args(argv)

    studio = Studio(settings)
    try:
        if args.command == "init":
            studio.memory.wiki.init()
            print(f"Studio data directory: {settings.data_dir}")
        elif args.command == "ingest":
            if args.export_file:
                session = parse_export(args.export_file, discord_guild_id=settings.discord_guild_id)
                _report(studio.memory.ingest(session))
            else:
                _report(studio.ingest_session(args.session_id))
        else:
            import uvicorn

            from llm_wiki_studio.web import create_app

            if not _is_loopback(args.host):
                print(f"warning: listening on non-loopback host {args.host}", file=sys.stderr)
            uvicorn.run(create_app(studio), host=args.host, port=args.port)
    except (HermesError, ExportError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
