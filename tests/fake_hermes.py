"""Synthetic stand-in for the `hermes` CLI used by adapter tests.

Records its argv to $FAKE_HERMES_ARGV and answers according to $FAKE_HERMES_MODE.
"""

import json
import os
import shutil
import sys
import time
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
args = sys.argv[1:]
Path(os.environ["FAKE_HERMES_ARGV"]).write_text(
    json.dumps({"argv": args, "hermes_home": os.environ.get("HERMES_HOME")})
)
mode = os.environ.get("FAKE_HERMES_MODE", "ok")

if mode == "slow":
    time.sleep(30)
if mode == "crash":
    print("fatal: synthetic failure", file=sys.stderr)
    sys.exit(3)

if args[:2] == ["sessions", "export"]:
    shutil.copy(FIXTURES / "hermes_export.jsonl", args[-1])
    print(f"Exported 1 session to {args[-1]}")
elif args[:2] == ["sessions", "list"]:
    print((FIXTURES / "sessions_list.txt").read_text(), end="")
elif args[:2] == ["kanban", "list"]:
    print("[]" if mode == "empty" else (FIXTURES / "kanban.json").read_text())
elif args[:1] == ["chat"]:
    events: list[dict[str, object]] = [{"type": "system", "subtype": "init", "session_id": ""}]
    if mode == "error":
        events.append(
            {
                "type": "result",
                "session_id": "",
                "exit_code": 2,
                "text": "",
                "error": "Unsupported gateway CLI options",
            }
        )
    else:
        events.append({"type": "text", "text": "Synthetic answer."})
        events.append(
            {
                "type": "result",
                "session_id": "local-synthetic-1",
                "exit_code": 0,
                "text": "Synthetic answer.",
                "error": None,
            }
        )
    for event in events:
        print(json.dumps(event))
    print("\nsession_id: local-synthetic-1")
    sys.exit(0 if mode != "error" else 2)
else:
    print(f"unexpected arguments: {args}", file=sys.stderr)
    sys.exit(64)
