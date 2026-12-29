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
- **Shelves Ideas.** Uncommitted proposals for any project, product or theme are saved from a phone
  or on the owner's explicit request to Hermes, and kept apart from the wiki. Saving or adopting
  one starts nothing. See [Ideas](#ideas).
- **Finds all of it.** One search covers conversation topics (including phrases from the source
  conversation), current compiled Wiki notes, visual artifacts and Ideas, and labels each result with
  its type. A note is found by its current revision only: superseded text stays in its history and raw
  captured turns are never results. The home page explains the four kinds, counts each, and shows
  recent updates, recent Wiki notes, the artifact shelf and the topics.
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
- **Measures and protects the baseline.** A synthetic benchmark compares recall disabled and
  enabled; health separates authoritative defects from derived drift; a deterministic backup
  restores the authority into a clean directory; one command rebuilds every derived file. See
  [Evaluation, health and recovery](#evaluation-health-and-recovery).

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
| `llm-wiki-studio idea add --title T [--body B] [--scope S] [...]` | Save one uncommitted Idea, with its known source and related topics or artifacts; prints it as JSON |
| `llm-wiki-studio idea list [--query Q] [--status S] [--scope S]` | List or search Ideas, newest updated first, as JSON |
| `llm-wiki-studio idea show ID` / `idea update ID [...]` | Print one Idea, or change only the given fields of it |
| `llm-wiki-studio capture --session-id S --user U --assistant A [...]` | Capture one agent turn into the chronicle; prints `captured`, `duplicate` or `excluded` as JSON |
| `llm-wiki-studio curate [--limit N]` | One bounded curation run (after any run in progress); prints counts and errors as JSON |
| `llm-wiki-studio curate --catch-up [--limit N] [--max-batches M]` | Work off a backlog: bounded runs one after another (default at most 10), one JSON line each, until nothing is pending; exits 1 when a run curates nothing while turns remain |
| `llm-wiki-studio rebuild-vault` | Delete the derived llmwiki vault and rebuild it from the records |
| `llm-wiki-studio graph update` | Incremental graph update: re-read vault files changed since the last update |
| `llm-wiki-studio graph rebuild` | Rebuild the vault from the records, then the link graph from the whole vault |
| `llm-wiki-studio graph health` | Print compiled notes, links, dead links, orphans and statistics as JSON |
| `llm-wiki-studio retrieve QUERY [--strategy S]... [--top-k N] [--days-back D] [--history]` | Rank current notes and chronicle days for a query; prints results with `via`, score, strength and provenance as JSON |
| `llm-wiki-studio recall QUERY [...] [--budget TOKENS]` | The same results assembled into a context block within the token budget, as JSON |
| `llm-wiki-studio health` | Authority defects and derived drift as JSON; exits 1 unless healthy |
| `llm-wiki-studio recover` | Delete and rebuild the derived vault, index and graph from the authority, resetting memory strength; refused while the authority has defects |
| `llm-wiki-studio backup FILE` | Write a deterministic, verifiable archive of the authority; never overwrites `FILE` |
| `llm-wiki-studio restore FILE --into DIR` | Verify an archive, restore it into a new or empty `DIR`, then recover its derived state |
| `llm-wiki-studio benchmark [--output FILE]` | Run the synthetic benchmark in a throwaway directory; JSON result, exits 1 if a check fails |

The same registration is available over HTTP: `POST /api/artifacts` with a JSON body
`{"key", "title", "description", "html", "topic_ids", "source", "source_type"}`. Capture and
curation are `POST /api/captures` with `{"source", "session_id", "turn_id", "user", "assistant",
"occurred_at", "context", "topic_id", "url"}` and `POST /api/curate` with `{"limit"}`; they are read
back with `GET /api/captures[/{id}]` and `GET /api/notes[/{key}]`. The link graph is
`GET /api/graph` (nodes, explicit links, dead links, orphans and statistics) and
`GET /api/notes/{key}/graph` (explicit links, backlinks and two-hop neighbors); `POST
/api/graph/update` and `POST /api/graph/rebuild` maintain it. Retrieval is `POST /api/retrieve`
with `{"query", "strategies", "top_k", "days_back", "include_history"}`, and recall is `POST
/api/recall` with the same fields plus `"token_budget"`. `GET /api/health` and `GET /api/benchmark`
return the health report and a fresh benchmark result.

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
| `LLM_WIKI_STUDIO_CONSOLE_URL` | unset | `https://` address of a separately served Local Tools Console. When set, Home shows a plain link to it; Studio never contacts or proxies it |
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
- **Automatic curation.** Curation keeps pace with capture without anyone calling it. Each newly
  captured turn from the memory protocol (`memory_capture`, after its record is committed) asks
  for curation, without waiting: it touches `curation.request` in the data directory and, only if
  no curation run is in progress, takes the curation lock and hands it to one detached
  `curate --auto` process, the owner. The owner runs apart from the MCP request and server that
  started it, so neither Hermes's tool timeout nor a server restart cuts it short. Each of its runs
  curates at most `LLM_WIKI_STUDIO_AUTO_CURATE` turns (default 2, so turns at a conversation's pace
  shrink the backlog by one each; `0` turns it off). It clears the request as a run starts and
  runs once more if a request arrived meanwhile, two runs at most; a burst of turns therefore
  leaves its excess for the next turn or a catch-up. There is never more than one owner per data
  directory and never a queue of waiting processes. Excluded and duplicate turns ask for nothing,
  and held turns are never curated. A failed run never touches the captured turn: its error is
  recorded on the turn, which is retried after newer turns. An owner that cannot start leaves the
  turn pending; a crash leaves its output in `curation.log`, and a leftover request only costs the
  next owner one bounded run.
- **One curation run at a time.** Every run (automatic, `curate`, `memory_curate`, `POST
  /api/curate`) holds an exclusive lock on `curation.lock` in the data directory, so no turn is sent
  to the curator twice. The kernel releases it when its process exits, so a crashed run never
  blocks curation. `curate` and catch-up runs wait for the run in progress (at most an owner's two
  bounded runs); `memory_curate` and `POST /api/curate` answer `"busy": true` at once instead.
- **Catch-up.** `curate --catch-up` works off an existing backlog in bounded runs, still one prompt
  per turn, releasing the lock between runs. It stops when nothing is pending, after
  `--max-batches` runs, or when a run curates nothing (only failing turns remain).
- **Curation health.** `memory_stats` and `llm-wiki-studio health` report, besides the totals,
  `never_attempted` turns and `last_captured_at`, `last_attempted_at` and `last_curated_at`.
  Pending turns that were never attempted while `last_attempted_at` lags `last_captured_at` mean
  curation has stalled.
- **Derived vault.** `chronicle/daily/<date>.md` and `<folder>/<key>.md` in the llmwiki vault are
  rendered from the records, like the topic, evidence and artifact notes. `rebuild-vault` deletes
  the vault and writes the same files again. A note's current links are written as
  `[[<canonical key>|<text>]]`, so the engine resolves exactly the note the key names; any other
  `[[` (in history, beyond the link limit) is escaped as `[\[`. Aliases are a block list,
  because the engine splits an inline list on commas.

## Ideas

An Idea is an uncommitted proposal: a title, optional details, an optional free-text scope (blank is
unclassified), related topics and artifacts, source references and a status of `inbox`,
`considering`, `adopted`, `parked` or `rejected`.

- **Nothing follows from an Idea.** No status, `adopted` included, authorizes implementation,
  creates an Issue or writes a note. An Issue reference is stored only when given explicitly.
- **Outside the wiki.** Ideas are records of their own kind and are never projected into the
  llmwiki vault, so recall, curation and conflict detection never read them. Home search reads them
  from the records and lists them after the wiki's own results.
- **History.** Every status change keeps its time and its reason, if one was given. Ideas are
  authority: backup, restore and health cover them. An existing data directory needs no migration.
- **Web.** `/ideas` saves, lists, searches and filters Ideas; `/ideas/{id}` shows one, edits it,
  changes its status and replaces its related topics and artifacts by choosing among stored ones. Forms require the Studio's own origin and a CSRF token, and refused input
  stays in the form.
- **Agents.** `idea_create`, `idea_list`, `idea_read` and `idea_update` are MCP tools, used only when
  the owner explicitly asks. Saving an Idea is not a capture and starts no curation. Provenance,
  including who said it (`speaker`, `speaker_id`), is stored exactly as given and never inferred;
  updates add sources and never remove one.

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
- **Evidence coverage.** Results are ordered by `coverage`, the share of query tokens their best
  single piece of evidence holds, then in fused order. For a note that is its current text; for a
  chronicle day it is its best single captured turn, because a day pools every turn of that day,
  from any project, and must not be credited with words that only different turns hold together.
  A note reached only through links has the coverage of the best matching note linking it. So a
  note that matches the query beats a day of turns that each match part of it, a turn that matches
  beats a note that matches less, and with equal evidence the fused order stands.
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
  search of topics, Wiki notes, artifacts and Ideas.

## Evaluation, health and recovery

### Baseline capability set

The baseline this repository proves is exactly: capture of meaningful agent turns into a
chronicle; curation through llmwiki-harness into compiled notes (entity, concept, comparison,
project, query) with aliases, explicit wikilinks, source turns and revision history; owner-authorized
corrections through conflicts; an Ideas stock apart from the wiki; keyword, graph and temporal retrieval fused with RRF and checked
against the records; token-budget recall with a source marker per entry; the Hermes memory
protocol over MCP; versioned HTML artifacts; health, backup, restore and recovery. It has no
semantic or vector retrieval, no multi-user access control and no model-judged answer quality.

### Authority and projections

| Authoritative (backed up, restored, never rebuilt) | Derived (rebuilt by `recover`, never backed up) |
| --- | --- |
| Every record in `studio.db`: captures, compiled notes with all revisions, conflicts, topics, evidence, artifacts and artifact versions, Ideas with their status history, sync and session bookkeeping | `vault/`: the Markdown projection of the records |
| `artifacts/<key>/v<n>.html`: the stored HTML of every artifact version | `vault/.llmwiki/`: the engine's index state, link graph and memory-strength table |
| | Studio HTML pages and SVG drawings, rendered per request |

### Benchmark

`fixtures/benchmark_corpus.json` (in the package) is a synthetic project: 12 turns that state
decisions, entities, a project, wikilinks, an alias, a date that later changes, an
owner-authorized correction, an open conflict and a chronicle-only turn, plus 8 keyword-style
questions. Each question names the claims its context should hold (with the turn each was stated
in), the superseded statements that must not appear as current, the open conflicts recall should
surface and a token budget. No question contains its own answer.

`llm-wiki-studio benchmark` builds the corpus in a throwaway directory through the production
capture, curation and correction paths, then answers every question twice: with Wiki recall
**disabled** the agent gets no context at all; **enabled** it gets the memory protocol's `recall`
(all strategies, run without recording memory strength, so reruns rank identically). Nothing is
generated or judged. Every metric is measured from the context text against the records:

| Metric | Measured as |
| --- | --- |
| Retrieval coverage | Expected claims found in the current text of an entry whose verified source cites the turn the claim came from |
| Provenance coverage | Context entries whose `Source:` marker names an existing current revision and existing captured turns of it |
| Stale exclusion | Superseded statements absent from every entry's current text (history marked "Superseded, not current" does not count) |
| Conflict detection | Expected open conflicts returned with the recall |
| Conflict precision | Returned open conflicts that were expected; each question also lists the missed and the unexpected ones |
| Token budget compliance | Contexts whose measured tokens do not exceed their budget |

The result passes only when every gate holds exactly, as an absolute standard for this fixed
corpus (an improvement over the disabled run is not enough): enabled retrieval coverage 1.0 and
disabled 0.0; enabled provenance coverage, stale exclusion, conflict detection and token budget
compliance 1.0; no unexpected conflict. Each gate is in the JSON `checks` with its run, metric,
required and measured value; one missed claim or one extra conflict fails it, and the command
exits 1.

Measured on this corpus: retrieval coverage 0% disabled, 100% enabled (8 of 8 claims);
provenance coverage 100% enabled (25 of 25 entries, none disabled); stale exclusion 100% in both;
conflict detection 0% disabled, 100% enabled, with 1 conflict expected, 1 returned and none
unexpected; token budget compliance 100% in both. The JSON result carries the corpus hash, every
context with its hash, and a result hash that is identical across runs. `/benchmark` shows the same result; these numbers describe this synthetic corpus
only, not answer quality or other data.

### Health

`llm-wiki-studio health`, `GET /api/health` and the Health page report the authority and the
derived state apart. Authority defects (unreadable records, references to missing records,
artifact versions out of sequence or without their artifact, Ideas whose history does not end in their
status or whose related records are missing, evidence or captures naming a
missing topic, stored HTML missing or not matching its hash) can only be repaired by restoring a
backup. Derived drift is repaired by `recover`: the vault missing, its files not matching a fresh
projection of the records into a temporary directory, the engine's `SCHEMA.md` missing; the
index state or the link graph database missing, unreadable or of an unknown schema; graph edges
not matching the records' current links. An index or graph that exists but is behind the vault
is `pending`: the engine refreshes it on the next recall or graph view. The engine cache is
reported as disabled, and memory strength as counts. Checking never constructs the engine: it
reads the index state as JSON and the graph through a read-only SQLite connection, so it creates,
changes and repairs nothing. It reports counts, states and hashes only, never stored text, names
or ids.

### Backup and restore

1. `llm-wiki-studio backup /secure/place/studio-YYYYMMDD.tar` writes an uncompressed tar of
   `manifest.json`, `records/<kind>.jsonl` (each record exactly as stored, in store order) and
   `artifacts/<key>/v<n>.html`, with fixed member metadata. The same authority yields the same
   bytes. It refuses an existing file, and refuses to back up stored HTML that no longer matches
   its hash. The archive holds the whole private stock: keep it like the data directory, never
   in this repository.
2. `llm-wiki-studio restore FILE --into NEW_DIR` reads and verifies the whole archive before
   writing anything: regular files with expected names only (no links, absolute paths or `..`),
   format version 1, contents reproducing every manifest count and SHA-256, records passing their
   schema, artifact files matching their version records. `NEW_DIR` must be new or empty; Studio
   never merges into existing state or overwrites it. The copy is staged next to `NEW_DIR`,
   verified again, moved into place, and its derived state rebuilt.
3. Point `LLM_WIKI_STUDIO_DATA_DIR` at `NEW_DIR`. To replace a damaged directory, move it aside
   yourself first; restore never deletes it.

### Recovery of derived state

`llm-wiki-studio recover` checks the authority only, and refuses while it has defects; derived
state may be missing or corrupt. It then deletes the whole `vault/` (projection, `SCHEMA.md`,
index state, link graph and memory strength), projects the records into a fresh vault, rebuilds
the link graph and the index, and prints health before and after with `"reset": ["memory
strength"]`. Records and artifact bytes are untouched. Search and graph results afterwards equal
those before the deletion. Recall content is rebuilt as it was before any recall was recorded:
memory strength is derived recall history and starts again from nothing, so a ranking that
recorded recall had changed may differ from the one before the deletion. `rebuild-vault` and
`graph rebuild` remain as narrower steps.

### Operational limits

- One owner, one machine: SQLite in WAL mode, full scans per record kind, and a full re-index
  per home search. All of it is tested at synthetic scale only.
- Retrieval matches query tokens as substrings with no stop words: keyword-style queries work as
  measured; long natural-language questions match more loosely.
- The temporal strategy counts days from the current clock; the corpus is dated 2025, outside
  every window, so the benchmark does not exercise it.
- Restore reads an archive into memory (at most 1 GiB per member). Backups are full, not
  incremental, and not encrypted.
- Health reads llmwiki-harness 0.6's on-disk layout (`SCHEMA.md`, `.llmwiki/index_state.json`,
  the `files`, `edges` and `note_meta` tables of `.llmwiki/graph.db`) without the engine; another
  engine version may change it, which health then reports as `unknown` drift.

### Private-stock acceptance

Run once against the exact merged runtime, by the stock's owner, on the owner's machine, with
nothing copied into the repository:

1. `llm-wiki-studio health` on the live data directory: expect `ok`, or only derived drift.
2. `llm-wiki-studio backup` to a private location outside the repository, then
   `llm-wiki-studio restore FILE --into <new private directory>`; the printed manifest SHA-256
   must equal the backup's.
3. With `LLM_WIKI_STUDIO_DATA_DIR` set to the restored copy: `health` reports `ok` (restore
   ends with `recover`, so nothing has been recalled in the copy yet). Run `graph health` and
   `recall` once for each of a few owner queries, keeping the output privately; delete the
   copy's `vault/`, run `recover`, run the same commands once more and compare: the outputs
   must be identical, because each recall ran before any strength was recorded.
4. `llm-wiki-studio benchmark` passes every check.
5. Delete the restored copy and the archive if they are not kept as backups. Record only
   pass/fail and hashes, never content.

## Hermes integration

[`integrations/hermes`](integrations/hermes/README.md) ships the `llm-wiki-studio-artifacts` skill:
when the owner asks for a visual HTML explanation, Hermes writes the HTML, registers it with
`llm-wiki-studio artifact add`, and replies with the Studio URL. Claude.ai publication or a Discord
attachment happens only when explicitly requested in addition. Installing the skill is a manual step
for the Hermes profile owner; Studio never modifies Hermes.

It also ships the agent memory protocol, so the wiki changes what Hermes answers:

- **MCP tools.** `llm-wiki-studio mcp` is an MCP stdio server with `memory_search`, `memory_recall`,
  `memory_capture`, `memory_curate`, `memory_stats` and `memory_correct`, plus the
  `idea_*` tools for [Ideas](#ideas): strict input schemas, structured answers. It needs `LLM_WIKI_STUDIO_DATA_DIR` set explicitly.
- **Protocol skill.** `llm-wiki-memory` tells Hermes to recall before answering substantive requests and
  cite the sources and capture only meaningful turns afterwards; Studio curates captured turns by
  itself, so Hermes calls `memory_curate` only when the owner asks.
  Built-in memory keeps only compact facts that apply across every task: project decisions,
  corrections, plans and sourced knowledge captured in Studio are not also written there, and
  recalled wiki content is never copied into it.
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
