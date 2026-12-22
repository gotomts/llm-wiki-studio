# Hermes integration

LLM Wiki Studio integrates with [Hermes Agent](https://github.com/NousResearch/hermes-agent)
through supported boundaries only: the Hermes CLI, its native MCP client and skills. It never
edits Hermes configuration, profiles, memory or skills on its own; the memory protocol is
enabled only by an explicit command naming one Hermes home.

| Direction | Boundary | What happens |
| --- | --- | --- |
| Hermes → Studio (knowledge) | `hermes sessions list` / `hermes sessions export --redact` | `llm-wiki-studio sync` reads the configured Discord threads and curates topics. |
| Hermes → Studio (artifacts) | the `llm-wiki-studio-artifacts` skill in this folder | When asked for a visual HTML explanation, Hermes stores it with `llm-wiki-studio artifact add` and replies with the Studio URL. |
| Hermes ↔ Studio (memory) | the `llm_wiki_studio` MCP stdio server and the `llm-wiki-memory` skill | Hermes recalls wiki knowledge before answering, captures meaningful turns afterwards; each captured turn starts a bounded curation run in Studio. |

Studio's own curation calls (`hermes chat --source tool`) are recorded and excluded from
synchronization, so Studio never ingests its own output.

## Enable the memory protocol

The profile owner runs these; each names the Hermes home it changes and nothing else.

```sh
llm-wiki-studio hermes status  --hermes-home "$HOME/.hermes/profiles/<name>"
llm-wiki-studio hermes enable  --hermes-home "$HOME/.hermes/profiles/<name>"
llm-wiki-studio hermes disable --hermes-home "$HOME/.hermes/profiles/<name>"
```

`enable` runs in the Studio environment (its Python and `LLM_WIKI_STUDIO_DATA_DIR`, which must be
set explicitly) and adds:

1. the `llm_wiki_studio` MCP server with `hermes mcp add`, which also checks that it starts. Its
   entry runs `<python> -m llm_wiki_studio.cli mcp` and pins `LLM_WIKI_STUDIO_DATA_DIR`,
   `LLM_WIKI_STUDIO_CURATOR`, `LLM_WIKI_STUDIO_HERMES_BIN` and `HERMES_HOME` (the supplied home)
   in its `env`, because Hermes hands MCP servers a filtered environment: curation then runs
   in this profile, never the default one. `LLM_WIKI_STUDIO_MANAGED_BY` marks the entry as
   Studio's. Hermes registers the tools as `mcp__llm_wiki_studio__memory_recall` and so on;
2. the `llm-wiki-memory` skill (`src/llm_wiki_studio/hermes_skills/`) as a local skill under
   `skills/llm-wiki-studio/`;
3. `llm-wiki-memory` in `skills.auto_load` with `hermes config set`, so every new session
   starts with the protocol.

New sessions load the skill at once. A gateway that is already running picks up the MCP
server change at its next housekeeping reconcile (about two minutes at the default 60 s
interval); restart it to apply the change at once. Hermes may list the tools as deferred
behind `tool_search`; calling them by their full name still works.

Running it again changes nothing. An MCP server or skill of the same name without Studio's
marker, or an `auto_load` name with no Studio skill behind it, is reported as `foreign` and
left alone. `enable` is all or nothing: if any step fails (adding or probing the server,
writing the skill, setting `auto_load`, or the final read-back), it restores exactly what it
changed, including an older Studio entry it was replacing. `disable` removes exactly these
three entries (the skill file only, so other files in its folder stay), keeps every other
server, skill and `auto_load` name, and reads the state back. Studio does not replace Hermes
built-in memory in either state.

After `disable`, the configuration, the tools, the skill and the protocol are off: new
sessions no longer list the `mcp__llm_wiki_studio__*` tools or load the skill. A gateway that
was already running may keep the Studio stdio MCP child process it started until its
housekeeping reconcile, a restart or a stop; restart or stop that gateway to end the process
at once. Judge a disabled profile by what sessions see, not by processes: no Studio tool is
listed or called, and a session adds no new record to the Studio data directory.

The skill passes the real session id (`${HERMES_SESSION_ID}`) to `memory_capture`. Curation by
`LLM_WIKI_STUDIO_CURATOR=hermes` runs as hidden `tool` sessions, which are never captured.

## Install the artifacts skill

These steps change the Hermes profile, so the profile owner runs them; Studio never does.

1. Make the `llm-wiki-studio` command available to Hermes with the same data directory and
   public URL as the running Studio. A small wrapper on the Hermes `PATH` is enough:

   ```sh
   #!/bin/sh
   export LLM_WIKI_STUDIO_DATA_DIR=/path/to/studio/runtime
   export LLM_WIKI_STUDIO_PUBLIC_URL=http://127.0.0.1:8765
   exec uv run --project /path/to/llm-wiki-studio llm-wiki-studio "$@"
   ```

2. Copy the skill folder into the active profile's skills directory, for example:

   ```sh
   cp -R integrations/hermes/skills/llm-wiki-studio-artifacts \
     "${HERMES_HOME:-$HOME/.hermes}/skills/productivity/"
   ```

   Alternatively, install it from the published repository with
   `hermes skills install <SKILL.md URL> --category productivity`.

3. Ask Hermes in Discord for a visual HTML explanation. The reply should be a Studio URL
   such as `http://127.0.0.1:8765/artifacts/<key>`, and the artifact appears in the Studio
   library and on the topic of that thread.

## Contract

The skill has one canonical path, `llm-wiki-studio artifact add`, and the repository tests
run the exact command it documents against the CLI (`tests/test_hermes_skill.py`).
Registering the current HTML again under the same key changes nothing. Any other HTML, even
the bytes of an earlier version, becomes the next immutable version and the current one.
Claude.ai publication or a Discord attachment happens only when the owner explicitly asks
for it in addition.
