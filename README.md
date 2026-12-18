# LLM Wiki Studio

> A visual workspace for living LLM wikis.

LLM Wiki Studio is an open-source project for understanding, exploring, and reviewing LLM wikis that continuously evolve through AI agent activity.

## Status

**Experience PoC** ([Issue #1](https://github.com/gotomts/llm-wiki-studio/issues/1))

The PoC connects to the active Hermes Agent profile, ingests one real Hermes session into a local LLM wiki, and serves a diagram-first Web Studio on a local listener. It is a single-user, local-only prototype without authentication.

## Quickstart

Requirements: Python 3.12+, [`uv`](https://docs.astral.sh/uv/), and the `hermes` CLI on `PATH` for live features.

```sh
make sync                                   # uv sync --locked
make init                                   # create ./runtime (git-ignored)
make ingest SESSION_ID=<hermes-session-id>  # export with --redact and ingest; safe to repeat
make serve PORT=8765                        # http://127.0.0.1:8765
make check                                  # format, lint, type check, tests
make audit                                  # dependency vulnerability and license audit
make secrets                                # gitleaks secret scan of the git history
```

The same commands are available directly as `uv run llm-wiki-studio init | ingest --session-id <id> | ingest --export-file <path> | serve --port <port>`.

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_WIKI_STUDIO_DATA_DIR` | `runtime` | Runtime data: `studio.db`, the llmwiki vault, and redacted exports |
| `LLM_WIKI_STUDIO_PROJECT` | `llm-wiki-studio` | Project name stamped on every record |
| `LLM_WIKI_STUDIO_HOST` / `LLM_WIKI_STUDIO_PORT` | `127.0.0.1` / `8765` | Listener; loopback only by default |
| `LLM_WIKI_STUDIO_ALLOWED_HOSTS` | `127.0.0.1,localhost,*.ts.net` | Host names accepted in the `Host` header (blocks DNS rebinding). Writes additionally require the exact same origin, so cross-site posts are refused |
| `LLM_WIKI_STUDIO_HERMES_BIN` | `hermes` | Hermes CLI command |
| `LLM_WIKI_STUDIO_HERMES_TIMEOUT` | `180` | Seconds before a Hermes export or question is killed |
| `LLM_WIKI_STUDIO_DISCORD_GUILD_ID` | unset | Guild id for jump links when an export does not include one |
| `HERMES_HOME` | `~/.hermes` | Active Hermes home, passed through to every Hermes call |

### Private Tailnet access

The Studio only listens on loopback. To reach it from another approved Tailnet device, the runtime supervisor publishes the local listener with Tailscale Serve (never Funnel) on a port that no existing route uses:

```sh
tailscale serve status                                  # check existing routes first
tailscale serve --bg --https=<free-port> http://127.0.0.1:8765
```

## How the PoC works

```text
hermes sessions export --redact ──► parser ──► evidence + facts (SQLite, authoritative)
                                                  │
                                                  ├─► llmwiki-harness vault + index (search / recall)
                                                  └─► FastAPI Studio (HTML + inline SVG, derived)
hermes chat -q ◄── question + current facts ◄─────┘
hermes sessions list / hermes kanban list --json ──► status panels (read only, never copied)
```

- **Evidence** is every conversational message of the export (owner messages with a Discord message id, and final Hermes replies). Tool calls, system prompts, and gateway notices are not ingested.
- **Facts** are derived deterministically: one fact per substantive owner statement, linked to its evidence.
- Every record carries `authority`, `valid_from`, `valid_to`, `superseded_by`, `confidence`, `project`, `source_refs`, `content_hash`, and `ingested_at`. Ids derive from the Hermes session and message ids, so re-ingesting is idempotent.
- A **correction** keeps the original fact, marks it `superseded`, and links it to a new `current` fact. Search ranks current replacements first and still returns the history.
- Discord jump links are built only from exported guild, channel, and message ids; otherwise the source is shown without a link.
- Hermes is called with argument arrays (no shell) and a hard timeout. A failing Hermes call degrades one panel, not the page.

## Vision

LLM Wiki Studio presents agent memory not only as a collection of Markdown files, but also through visual representations suited to each type of knowledge.

- architecture diagrams
- decision flows
- timelines
- comparison matrices
- knowledge graphs
- project maps
- task and session status

In the future, the same workspace may also allow users to ask connected agents questions and inspect ongoing tasks without leaving the wiki.

## Planned architecture

```text
Agent sessions / conversations / repositories / issues / artifacts
                              ↓
                       capture adapter
                              ↓
              LLM Wiki memory and provenance
                              ↓
             visual renderer and web companion
                              ↓
                 Browser / private network access
```

The initial integration target is Hermes Agent, while the architecture is intended to support additional agents through adapters.

## Principles

- **LLM Wiki is the memory layer.** This project is not primarily a chat log viewer.
- **Source and presentation are separate.** Generated HTML and diagrams are not the sole source of truth.
- **Evidence remains traceable.** Every durable memory should link back to its originating session, message, issue, pull request, commit, or artifact.
- **Corrections do not erase history.** Superseded knowledge remains traceable through correction and replacement relationships.
- **The agent remains authoritative for tasks.** Studio does not maintain a competing copy of task or session state.
- **Local-first and private by default.** Personal memory and conversations should not require a public hosted service.
- **No private memory belongs in this repository.** Tests and examples must use synthetic data only.

## PoC scope

The Experience PoC validates one observable vertical slice:

1. ingest one explicitly selected real Hermes session, exported with `--redact` into local runtime data outside the repository (automated tests and fixtures use synthetic sessions only)
2. retain provenance and authority metadata
3. persist durable knowledge in an LLM wiki
4. retrieve it through search and recall
5. supersede an outdated fact through a correction
6. generate one diagram-first HTML topic page
7. ask Hermes a question and show current Hermes session and task state
8. verify the result in desktop and mobile browsers

[`llmwiki-harness`](https://github.com/chancelu/llmwiki-harness), which is available under the MIT License, provides the vault, index, and recall used by the PoC. It is a pinned external dependency (`0.6.0`) used through an adapter rather than a fork.

## Planned stages

- **PoC:** memory capture, provenance, correction, recall, and one visual topic page
- **MVP:** read-only Web UI, search, timelines, graphs, and private network access
- **Operationalization:** recovery, backup, migrations, observability, and incremental rebuilds

## Security

Do not commit real agent memory, session transcripts, credentials, personal information, or private artifact URLs to this repository. See [`SECURITY.md`](SECURITY.md) for vulnerability reporting guidance.

CI scans the git history for secrets (gitleaks), audits locked dependencies for known vulnerabilities (pip-audit), and fails if a runtime dependency uses a GPL, LGPL, or AGPL-family license (pip-licenses).

## License

MIT License. See [`LICENSE`](LICENSE) for details. Third-party attributions, including the MIT notice of `llmwiki-harness`, are in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

## Project independence

LLM Wiki Studio is an independent open-source project. It is not an official project of any existing LLM Wiki implementation or Hermes Agent.
