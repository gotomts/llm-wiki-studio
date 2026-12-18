# Hermes integration

LLM Wiki Studio integrates with [Hermes Agent](https://github.com/NousResearch/hermes-agent)
through two supported boundaries only. It never edits Hermes configuration, profiles,
memory or skills itself.

| Direction | Boundary | What happens |
| --- | --- | --- |
| Hermes → Studio (knowledge) | `hermes sessions list` / `hermes sessions export --redact` | `llm-wiki-studio sync` reads the configured Discord threads and curates topics. |
| Hermes → Studio (artifacts) | the `llm-wiki-studio-artifacts` skill in this folder | When asked for a visual HTML explanation, Hermes stores it with `llm-wiki-studio artifact add` and replies with the Studio URL. |

Studio's own curation calls (`hermes chat --source tool`) are recorded and excluded from
synchronization, so Studio never ingests its own output.

## Install the skill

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
