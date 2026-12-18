# LLM Wiki Studio

> A durable stock for what your AI agent conversations established, and the visual HTML made from them.

Chat platforms such as Discord are a flow: requests, research, corrections and links scroll past in
chronological order. LLM Wiki Studio is the stock next to that flow. It keeps what was discussed and
decided, links back to the source conversation, and stores the visual HTML artifacts created along the
way so they can be found and opened later.

## Status

**Experience PoC, rebuilt** ([Issue #1](https://github.com/gotomts/llm-wiki-studio/issues/1)).
A single-user companion process for [Hermes Agent](https://github.com/NousResearch/hermes-agent) that
runs on the same computer as Hermes, without authentication, listening on loopback by default.

## What it does

- **Synchronizes automatically.** `sync --watch` (or `serve --sync-interval`) discovers new and changed
  Hermes sessions of the configured Discord threads or channels. Nobody types a session id.
- **Keeps topics, not transcripts.** Each Discord thread becomes a topic with a concise title, summary,
  current decisions and knowledge, earlier statements as history, and links back to Discord. The raw
  messages stay stored for provenance on a secondary page.
- **Stores HTML artifacts as first-class records.** A visual HTML explanation is registered under a
  stable key. Registering the current HTML again changes nothing. Any other HTML, even the bytes of
  an earlier version, becomes the next immutable version and the current one, and every earlier
  version stays viewable.
- **Finds both.** One search covers topics (including phrases from the source conversation) and
  artifacts. The home page shows recent updates, the artifact shelf and the topics.
- **Compiles a wiki.** Meaningful agent turns are captured into a chronological layer and curated
  through llmwiki-harness into atomic compiled notes (entities, concepts, comparisons, projects and
  queries) with aliases, wikilinks, source turns and revision history. See
  [Compiled wiki lifecycle](#compiled-wiki-lifecycle).
- **Links the wiki.** Explicit `[[wikilinks]]` between compiled notes become forward links,
  backlinks and two-hop neighborhoods, with dead links, orphan notes and graph statistics on a
  Japanese/English graph page and in JSON. See [Linked graph](#linked-graph).
- **Recalls within a budget.** The engine's keyword, graph-neighborhood and temporal strategies,
  fused deterministically, rank current compiled notes and chronicle days with their strategies,
  scores, memory strength and Studio provenance, and assemble them into a context block that
  never exceeds a requested token budget. See [Retrieval and recall](#retrieval-and-recall).

## Quickstart

Requirements: Python 3.12+, [`uv`](https://docs.astral.sh/uv/), and the `hermes` CLI on `PATH`.

```sh
make sync                                         # uv sync --locked
make init                                         # create ./runtime (git-ignored)
export LLM_WIKI_STUDIO_SYNC_CHAT_IDS=<discord thread or channel ids>
make probe                                        # one synchronization pass
make serve SYNC_INTERVAL=300                      # http://127.0.0.1:8765, syncing every 5 minutes
make check                                        # format, lint, type check, tests
make audit                                        # dependency vulnerability and license audit
make secrets                                      # gitleaks secret scan of the git history
```

The CLI behind those targets:

| Command | Purpose |
| --- | --- |
| `llm-wiki-studio sync` | One synchronization pass; prints what was listed, matched, changed and summarized |
| `llm-wiki-studio sync --watch [--interval S]` | Keep synchronizing until stopped |
| `llm-wiki-studio serve [--sync-interval S]` | Web app; with an interval it also synchronizes in the background |
| `llm-wiki-studio artifact add --key K --file F --title T [...]` | Store a self-contained HTML file as a version and print its Studio URL as JSON |
| `llm-wiki-studio artifact list` | List stored artifacts with their current version |
| `llm-wiki-studio capture --session-id S --user U --assistant A [...]` | Capture one agent turn into the chronicle; prints `captured`, `duplicate` or `excluded` as JSON |
| `llm-wiki-studio curate [--limit N]` | Compile pending captured turns into notes; prints counts and errors as JSON |
| `llm-wiki-studio rebuild-vault` | Delete the derived llmwiki vault and rebuild it from the records |
| `llm-wiki-studio graph update` | Incremental graph update: re-read vault files changed since the last update |
| `llm-wiki-studio graph rebuild` | Rebuild the vault from the records, then the link graph from the whole vault |
| `llm-wiki-studio graph health` | Print compiled notes, links, dead links, orphans and statistics as JSON |
| `llm-wiki-studio retrieve QUERY [--strategy S]... [--top-k N] [--days-back D] [--history]` | Rank current notes and chronicle days for a query; prints results with `via`, score, strength and provenance as JSON |
| `llm-wiki-studio recall QUERY [...] [--budget TOKENS]` | The same results assembled into a context block within the token budget, as JSON |

The same registration is available over HTTP: `POST /api/artifacts` with a JSON body
`{"key", "title", "description", "html", "topic_ids", "source", "source_type"}`. Capture and
curation are `POST /api/captures` with `{"source", "session_id", "turn_id", "user", "assistant",
"occurred_at", "context", "topic_id", "url"}` and `POST /api/curate` with `{"limit"}`; they are read
back with `GET /api/captures[/{id}]` and `GET /api/notes[/{key}]`. The link graph is
`GET /api/graph` (nodes, explicit links, dead links, orphans and statistics) and
`GET /api/notes/{key}/graph` (explicit links, backlinks and two-hop neighbors); `POST
/api/graph/update` and `POST /api/graph/rebuild` maintain it. Retrieval is `POST /api/retrieve`
with `{"query", "strategies", "top_k", "days_back", "include_history"}`, and recall is `POST
/api/recall` with the same fields plus `"token_budget"`.

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_WIKI_STUDIO_DATA_DIR` | `runtime` | Runtime data: `studio.db`, stored artifact files, the llmwiki vault |
| `LLM_WIKI_STUDIO_SYNC_CHAT_IDS` | unset | Comma-separated Discord thread or parent channel ids to synchronize. Required: nothing else is stored |
| `LLM_WIKI_STUDIO_SYNC_SOURCE` | `discord` | Hermes session source to list |
| `LLM_WIKI_STUDIO_SYNC_LIMIT` | `50` | Most recently active sessions examined per pass |
| `LLM_WIKI_STUDIO_SYNC_INTERVAL` | `300` | Seconds between passes for `sync --watch` |
| `LLM_WIKI_STUDIO_CURATOR` | `hermes` | `hermes` writes summaries with one tool-less Hermes turn; `deterministic` never calls a model |
| `LLM_WIKI_STUDIO_PUBLIC_URL` | `http://HOST:PORT` | Base of the Studio URLs printed for artifacts |
| `LLM_WIKI_STUDIO_MAX_ARTIFACT_BYTES` | `10485760` | Largest accepted artifact HTML |
| `LLM_WIKI_STUDIO_HOST` / `LLM_WIKI_STUDIO_PORT` | `127.0.0.1` / `8765` | Listener; loopback only by default |
| `LLM_WIKI_STUDIO_ALLOWED_HOSTS` | `127.0.0.1,localhost,*.ts.net` | Host names accepted in the `Host` header (blocks DNS rebinding). Writes also require the exact same origin |
| `LLM_WIKI_STUDIO_HERMES_BIN` | `hermes` | Hermes CLI command |
| `LLM_WIKI_STUDIO_HERMES_TIMEOUT` | `180` | Seconds before a Hermes call is killed |
| `LLM_WIKI_STUDIO_DISCORD_GUILD_ID` | unset | Guild id for jump links when an export does not include one |
| `HERMES_HOME` | `~/.hermes` | Active Hermes home, passed through to every Hermes call |

### Private Tailnet access

Studio listens on loopback. To reach it from another approved Tailnet device, publish the listener with
Tailscale Serve (never Funnel), or bind it to the machine's Tailnet address and add that host name to
`LLM_WIKI_STUDIO_ALLOWED_HOSTS`. Set `LLM_WIKI_STUDIO_PUBLIC_URL` to the address other devices use.

## How it works

```text
hermes sessions list --source discord ──► new or changed session ids
hermes sessions export --redact ────────► configured threads only ──► evidence (SQLite)
                                                                        │
                       hermes chat --source tool (one bounded turn) ◄───┤ curation
                                                                        ▼
                                              topics: summary, current knowledge, history
llm-wiki-studio artifact add / POST /api/artifacts ──► artifacts + immutable versions
                                                                        │
                          llmwiki-harness vault + index (search) ◄──────┤
                                 FastAPI Studio (server-rendered HTML) ◄┘
```

- **Discovery.** `hermes sessions list` is the supported interface that includes open sessions;
  filtered `sessions export` only matches ended sessions, and Discord threads stay open. Each listed
  session is exported once, redacted, into a temporary directory to learn its thread and parent
  channel. Sessions outside `SYNC_CHAT_IDS` leave only a cursor with those ids and are not read again.
- **Changes only.** A cursor per session stores a hash of its conversational messages. Unchanged
  sessions are skipped, and a topic is summarized again only when its evidence changed.
- **No recursion.** Studio's curation runs as Hermes `tool` sessions. Their ids are recorded and
  excluded, and any session whose source is not the configured one is never ingested.
- **Curation is data.** The transcript goes to Hermes on stdin as quoted JSON lines within a bounded
  prompt, with rules, memory and tools other than `todo` disabled. The reply must be one JSON object;
  every field is clipped and source ids must name real messages. If Hermes fails, a bounded
  deterministic summary is used and the failure shows on the sync status page.
- **Provenance.** Evidence keeps the Hermes session id, message id, timestamp, content hash and the
  Discord jump URL. Ids derive from Hermes ids, so repeated passes add nothing.
- **Artifact isolation.** Stored HTML is served from its own route with
  `Content-Security-Policy: sandbox allow-scripts allow-popups ...` and `connect-src 'none'`, and is
  embedded in an iframe without `allow-same-origin`. It renders in an opaque origin: it cannot read
  Studio pages, call the Studio API with the owner's origin, or reach the network.

## Compiled wiki lifecycle

Studio exposes the llmwiki-harness 0.6.0 lifecycle (chronicle → curation → compiled notes) while
its own records stay authoritative.

- **Capture.** A turn is a user message and the assistant reply, with its source system, session id,
  turn id and time. It is identified by (source, session, turn), so capturing it again is a no-op. A
  turn whose session belongs to a synchronized topic is linked to that topic.
- **Capture policy.** A turn is excluded, and nothing is stored, when its context is not `primary`
  (as the engine's `capture_turn` does), when the user or assistant text is empty, or when both
  together are shorter than 80 characters (the engine's default `curate.min_note_chars`).
- **Bounded curation.** `curate` takes 1 to 20 pending turns (default 20): never-attempted turns
  first, oldest first, then failed turns, least recently attempted first. Each turn is captured
  with the engine's `capture_turn` into a throwaway vault and curated with its
  `curate(llm_generate=...)`, so every item is attributable to one turn. The model call is one
  tool-less Hermes turn (`LLM_WIKI_STUDIO_CURATOR=hermes`); with `deterministic`, no model is called
  and only the engine's explicit `### Entity: Name` style markers are compiled. The reply is
  untrusted: every form the engine accepts (a bare, fenced or `{"items": [...]}` array) is turned
  into one bare array of at most 12 items, names clipped to 120 characters (200 bytes), content to
  1500, and only typed items the model selected are filed. A valid empty array files nothing, not
  even the engine's regex fallback; an unparseable reply or a failed model call files nothing and
  leaves the turn pending with its error.
- **Note types.** Engine types map to its vault folders: `entity` and `finding` are entities,
  `concept` and `decision` are concepts, plus comparisons and projects. The engine has no extraction
  type for queries: an item named as a question (ending in `?`) is a query note.
- **Reconciliation.** A note's canonical key is its name, NFKC-normalized and case-folded, with
  punctuation runs as `-`. Other names it was curated under are its aliases; `[[wikilinks]]` in its
  content are its outbound links. The same statement again only adds source turns. A changed
  statement is placed by when it was stated, whatever order curation ran in: each revision is valid
  until the next one starts, so the newest statement is current and earlier ones stay as history
  with their own source turns. A turn is reconciled once, even if two callers curate it.
- **Derived vault.** `chronicle/daily/<date>.md` and `<folder>/<key>.md` in the llmwiki vault are
  rendered from the records, like the topic, evidence and artifact notes. `rebuild-vault` deletes
  the vault and writes the same files again. A note's current links are written as
  `[[<canonical key>|<text>]]`, so the engine resolves exactly the note the key names; any other
  `[[` (in history, beyond the link limit) is escaped as `[\[`. Aliases are a block list,
  because the engine splits an inline list on commas.

## Linked graph

The graph is llmwiki-harness's own `LinkGraph` over the derived vault, so it is derived and
rebuildable like the vault itself.

- **Explicit links only.** An edge is a `[[wikilink]]` in the current revision of a compiled note,
  resolved by canonical key, so every alias spelling (any case, width or punctuation) reaches the
  same note. Nothing is inferred from similar wording, and superseded revisions link nothing:
  the engine's resolution is intersected with each note's current links, so a vault written by
  an older projection cannot show a stale link. A target resolves to the compiled note with its
  key even when the engine picked a chronicle, topic or artifact file of the same name. A link
  to the note itself is explicit and resolved, but never an edge, backlink or dead link.
- **Explicit vs derived.** A note's own links are authoritative. Backlinks and two-hop neighbors
  are derived navigation. Two-hop neighbors follow the engine: the links of a note's links, never
  backlinks of backlinks.
- **Scope.** Nodes are compiled notes (`entities`, `concepts`, `comparisons`, `projects`,
  `queries`). The chronicle, raw captures, topic, evidence and artifact notes share the vault but
  are unlinked by design: they are never nodes, backlinks or orphans.
- **Health.** A dead link names a canonical key with no compiled note; an orphan is a compiled
  note no other compiled note links to. Statistics include the engine's own graph, index and
  vault counts.
- **Maintenance.** Reading the graph applies the engine's incremental update first: changed
  files are re-read, a removed note leaves dead links and no node, and a new note or alias
  resolves earlier dead links. The engine keeps a link to a removed file as a dead edge to its
  path, even after the note returns in another folder (a type correction), so Studio has the
  engine re-read those sources. `graph rebuild` first rebuilds the vault from the records (as
  `rebuild-vault` does), then the engine's graph from the whole vault, and yields the same graph.
- **Views.** `/graph` draws the whole graph and lists the same notes, links, dead links and
  orphans; each note page draws and lists its links, backlinks and two-hop neighbors. The
  Topic–Artifact map and the topic's current-knowledge map stay separate owner-specific views.

## Retrieval and recall

Retrieval runs llmwiki-harness's own `Retriever`: `keyword` (the vault index; CJK runs match as
bigrams), `graph` (forward links, backlinks and links of links around keyword seeds) and
`temporal` (chronicle days inside a `days_back` window), fused with Reciprocal Rank Fusion when
more than one strategy finds something. No semantic or vector strategy exists in this baseline.

- **Explainability.** Each result has its engine path, title, snippet, score, `via` (the
  strategies that found it), memory strength (`null` if never recalled) and provenance: the
  canonical note, the captured turns behind it, their topics and source links, and the Studio
  pages for each.
- **Current authority.** Engine results are checked against the records. A path must name a
  current compiled note in its current folder, or a chronicle day with captured turns; title,
  text and provenance come from the current revision. A note found only through superseded
  text, or reached only from such a note or a stale vault file, is left out, as is a chronicle
  turn whose every compiled revision has been superseded. `include_history` adds superseded
  revisions to each note, marked "Superseded, not current" in the context; it is off by default.
- **Token budget.** The context block is measured as a whole with the engine's own
  `estimate_tokens` and never exceeds `token_budget`. Results go in ranked order; the first that
  does not fit whole is cut at its text, never at its `Source:` marker, and assembly stops. No
  result means an empty context, never a made-up memory.
- **Memory strength.** `retrieve` records recall in the engine's memory-strength table for the
  results it returns, `recall` for the results the context holds. A recalled note then outranks
  an equally relevant one that was never used. Strength is derived engine metadata: note records
  and their history never change.
- **Diagnostics.** `/recall` shows the query tokens, strategies, fused results, provenance and
  the exact context block in Japanese or English. It never records recall, and neither does the home
  search of topics and artifacts, which is otherwise unchanged.

## Hermes integration

[`integrations/hermes`](integrations/hermes/README.md) ships the `llm-wiki-studio-artifacts` skill:
when the owner asks for a visual HTML explanation, Hermes writes the HTML, registers it with
`llm-wiki-studio artifact add`, and replies with the Studio URL. Claude.ai publication or a Discord
attachment happens only when explicitly requested in addition. Installing the skill is a manual step
for the Hermes profile owner; Studio never modifies Hermes.

It also ships the agent memory protocol, so the wiki changes what Hermes answers:

- **MCP tools.** `llm-wiki-studio mcp` is an MCP stdio server with `memory_search`, `memory_recall`,
  `memory_capture`, `memory_curate`, `memory_stats` and `memory_correct`: strict input schemas,
  structured answers. It needs `LLM_WIKI_STUDIO_DATA_DIR` set explicitly.
- **Protocol skill.** `llm-wiki-memory` tells Hermes to recall before answering substantive requests and
  cite the sources, capture only meaningful turns afterwards, and curate in small batches now and then.
- **No recursion, no duplicates.** Trivial and delegated turns, Hermes `tool` sessions, Studio's own
  curation sessions and Studio-generated text (recall blocks, curation prompts) are never captured; a
  turn is keyed by source, session and turn id.
- **Corrections need the owner.** When the owner contradicts a recalled note, the captured turn opens a
  conflict and is held from curation. The note changes only when `memory_correct` names that conflict
  and the exact revision it contradicts, after the owner approved; a stale approval fails. The old
  revision stays as history, the new one points at the owner's turn.
- **Explicit enablement.** `llm-wiki-studio hermes enable --hermes-home <home>` adds exactly the MCP
  server, the skill and its `skills.auto_load` entry to that one Hermes home through `hermes mcp` and
  `hermes config`; `disable` removes exactly those and `status` reads them back. Disabled, new sessions
  get no Studio tool, skill or protocol and Hermes built-in memory works as before; a gateway already
  running may keep the Studio MCP child process until it reconciles, restarts or stops.

## Principles

- **Discord is flow, Studio is stock.** The browsing surface is topics and artifacts, not transcripts.
- **Structured memory is authoritative.** The SQLite records are the source of truth; HTML pages and
  the llmwiki vault are projections of them.
- **Evidence remains traceable.** Every topic and artifact links back to its session, message and
  Discord location when known.
- **History is kept.** Statements that stop being current and earlier artifact versions stay available.
- **Diagrams are made on request.** Knowledge capture is automatic; polished visual HTML is created when
  asked for and then stored consistently.
- **Local-first and private by default.** No public hosted service, no data in this repository: tests
  and examples use synthetic data only.

[`llmwiki-harness`](https://github.com/chancelu/llmwiki-harness), available under the MIT License,
provides the vault and keyword index behind search. It is a pinned external dependency (`0.6.0`) used
through an adapter rather than a fork.

## Security

Do not commit real agent memory, session transcripts, credentials, personal information, or private
artifact URLs to this repository. See [`SECURITY.md`](SECURITY.md) for vulnerability reporting guidance.

CI scans the git history for secrets (gitleaks), audits locked dependencies for known vulnerabilities
(pip-audit), and fails if a runtime dependency uses a GPL, LGPL, or AGPL-family license (pip-licenses).

## License

MIT License. See [`LICENSE`](LICENSE) for details. Third-party attributions, including the MIT notice of
`llmwiki-harness`, are in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

## Project independence

LLM Wiki Studio is an independent open-source project. It is not an official project of any existing
LLM Wiki implementation or Hermes Agent.
