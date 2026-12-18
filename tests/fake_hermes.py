"""Synthetic stand-in for the `hermes` CLI used by adapter and sync tests.

State comes from the JSON file in $FAKE_HERMES_STATE (see tests/synthetic.py); every
invocation is appended to $FAKE_HERMES_LOG. $FAKE_HERMES_MODE selects failure modes.
"""

import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["FAKE_HERMES_LOG"], "a") as log:
    log.write(json.dumps({"argv": args, "hermes_home": os.environ.get("HERMES_HOME")}) + "\n")
mode = os.environ.get("FAKE_HERMES_MODE", "ok")
state = json.loads(Path(os.environ["FAKE_HERMES_STATE"]).read_text())
sessions = state["sessions"]


def option(name: str) -> str | None:
    return args[args.index(name) + 1] if name in args else None


if mode == "slow":
    time.sleep(30)
if mode == "crash":
    print("fatal: synthetic failure", file=sys.stderr)
    sys.exit(3)

if args[:2] == ["sessions", "list"]:
    source = option("--source")
    rows = [s for s in sessions if mode == "list-all" or s["source"] == source]
    rows.sort(key=lambda s: s["last_activity_at"], reverse=True)
    rows = rows[: int(option("--limit") or 20)]
    if not rows:
        print("No sessions found.")
        sys.exit(0)
    print(f"{'Title':<33}{'Preview':<41}{'Last Active':<14}ID")
    print("─" * 110)
    for s in rows:
        title = s["title"][:32]
        print(f"{title:<33}{'—':<41}{'just now':<14}{s['id']}")
elif args[:2] == ["sessions", "export"]:
    if "--redact" not in args:
        print("refusing unredacted export in tests", file=sys.stderr)
        sys.exit(65)
    wanted = option("--session-id")
    match = [s for s in sessions if s["id"] == wanted]
    if not match:
        print(f"No session '{wanted}'.")
        sys.exit(1)
    Path(args[-1]).write_text(json.dumps(match[0]) + "\n")
    print(f"Exported 1 session to {args[-1]}")
elif args[:1] == ["chat"]:
    prompt = sys.stdin.read()
    if path := os.environ.get("FAKE_HERMES_PROMPT"):
        Path(path).write_text(prompt)
    session_id = state.get("curation_session_id", "local-curation-1")
    if mode == "curation-error":
        result = {"type": "result", "session_id": session_id, "exit_code": 2, "text": "",
                  "error": "synthetic provider failure"}  # fmt: skip
    else:
        reply = state.get("curation_reply", "{}")
        result = {"type": "result", "session_id": session_id, "exit_code": 0, "text": reply,
                  "error": None}  # fmt: skip
    print(json.dumps({"type": "system", "subtype": "init", "session_id": ""}))
    print(json.dumps(result))
    print(f"\nsession_id: {session_id}")
else:
    print(f"unexpected arguments: {args}", file=sys.stderr)
    sys.exit(64)
