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


def profile(argv: list[str]) -> None:
    """`hermes mcp add|remove` and `hermes config get|set|unset` on $HERMES_HOME/config.json.

    Prompts and exit codes follow the real CLI: `mcp add` asks to enable the probed tools
    (or, with FAKE_HERMES_MODE=probe-fail, whether to save a disabled entry anyway) and
    `mcp remove` asks to confirm; an unset key makes `config get` exit 1. The modes
    fail-mcp-add, fail-auto-load and fail-readback inject one failing enablement stage.
    """
    path = Path(os.environ["HERMES_HOME"]) / "config.json"
    config = json.loads(path.read_text()) if path.exists() else {}

    def walk(key: str, create: bool = False) -> tuple[dict, str]:  # type: ignore[type-arg]
        *parents, leaf = key.split(".")
        node = config
        for part in parents:
            if create:
                node = node.setdefault(part, {})
            elif not isinstance(node.get(part), dict):
                return {}, leaf
            else:
                node = node[part]
        return node, leaf

    action = argv[:2]
    if action == ["config", "get"]:
        node, leaf = walk(argv[2])
        if leaf not in node:
            print(f"Config key not set: {argv[2]}")
            sys.exit(1)
        print(json.dumps(node[leaf]))
        return
    if action == ["config", "set"] and argv[2] == "skills.auto_load" and mode == "fail-auto-load":
        print("error: synthetic config failure", file=sys.stderr)
        sys.exit(1)
    if action == ["config", "set"] and argv[2] == "skills.auto_load" and mode == "fail-readback":
        print(f"✓ Set {argv[2]}")  # claims success, writes nothing: only a read-back shows it
        return
    if action == ["config", "set"]:
        node, leaf = walk(argv[2], create=True)
        node[leaf] = json.loads(argv[3])
    elif action == ["config", "unset"]:  # like the real CLI, drops sections left empty
        node, leaf = walk(argv[2])
        node.pop(leaf, None)
        parent = argv[2].split(".")[0]
        if "." in argv[2] and config.get(parent) == {}:
            del config[parent]
    elif action == ["mcp", "add"] and mode == "fail-mcp-add":
        print("error: synthetic failure while adding the server", file=sys.stderr)
        sys.exit(1)
    elif action == ["mcp", "add"]:
        name = argv[2]
        servers = config.setdefault("mcp_servers", {})
        if name in servers:
            print(f"Server '{name}' already exists. Overwrite? [y/N]: Cancelled.")
            return
        env_start, args_start = argv.index("--env"), argv.index("--args")
        entry = {
            "command": argv[argv.index("--command") + 1],
            "args": argv[args_start + 1 :],
            "env": dict(kv.split("=", 1) for kv in argv[env_start + 1 : args_start]),
        }
        answer = sys.stdin.readline().strip().lower()
        if mode == "probe-fail":
            if answer in ("y", "yes"):
                servers[name] = {**entry, "enabled": False}
        elif answer in ("", "y", "yes"):
            servers[name] = {**entry, "enabled": True}
        else:
            print("Cancelled.")
    elif action == ["mcp", "remove"]:
        servers = config.get("mcp_servers", {})
        if argv[2] not in servers:
            print(f"Server '{argv[2]}' not found in config.")
            sys.exit(1)
        if sys.stdin.readline().strip().lower() not in ("", "y", "yes"):
            return
        del servers[argv[2]]
        if not servers:
            del config["mcp_servers"]
    else:
        print(f"unexpected arguments: {argv}", file=sys.stderr)
        sys.exit(64)
    path.write_text(json.dumps(config))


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
    time.sleep(float(os.environ.get("FAKE_HERMES_CHAT_SECONDS", "0")))  # a slow model
    prompt = sys.stdin.read()
    if path := os.environ.get("FAKE_HERMES_PROMPT"):
        Path(path).write_text(prompt)
    session_id = state.get("curation_session_id", "local-curation-1")
    if mode == "echo-crash":  # a failure whose error text repeats the prompt
        print(f"fatal: could not answer: {prompt}", file=sys.stderr)
        sys.exit(3)
    if mode == "curation-error":
        result = {"type": "result", "session_id": session_id, "exit_code": 2, "text": "",
                  "error": "synthetic provider failure"}  # fmt: skip
    else:
        reply = state.get("curation_reply", "{}")
        result = {"type": "result", "session_id": session_id, "exit_code": 0, "text": reply,
                  "error": None}  # fmt: skip
    print(json.dumps({"type": "system", "subtype": "init", "session_id": ""}))
    if mode != "no-result":  # a malformed stream: no result event at all
        print(json.dumps(result))
    print(f"\nsession_id: {session_id}")
elif args[:1] in (["mcp"], ["config"]):
    profile(args)
else:
    print(f"unexpected arguments: {args}", file=sys.stderr)
    sys.exit(64)
