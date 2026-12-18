# LLM Wiki Studio

> A visual workspace for living LLM wikis.

LLM Wiki Studio is an open-source project for understanding, exploring, and reviewing LLM wikis that continuously evolve through AI agent activity.

## Status

**Planning / PoC preparation**

This repository is in its initial setup phase. It does not contain a working product yet.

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

## Initial direction

The PoC will validate one observable vertical slice:

1. ingest a synthetic agent session
2. retain provenance and authority metadata
3. persist durable knowledge in an LLM wiki
4. retrieve it through search and recall
5. supersede an outdated fact through a correction
6. generate one diagram-first HTML topic page
7. verify the result in desktop and mobile browsers

[`llmwiki-harness`](https://github.com/chancelu/llmwiki-harness), which is available under the MIT License, is being evaluated as the memory and retrieval foundation. The initial approach is to use it as an external dependency through adapters rather than maintaining a fork.

## Planned stages

- **PoC:** memory capture, provenance, correction, recall, and one visual topic page
- **MVP:** read-only Web UI, search, timelines, graphs, and private network access
- **Operationalization:** recovery, backup, migrations, observability, and incremental rebuilds

## Security

Do not commit real agent memory, session transcripts, credentials, personal information, or private artifact URLs to this repository. See [`SECURITY.md`](SECURITY.md) for vulnerability reporting guidance.

## License

MIT License. See [`LICENSE`](LICENSE) for details.

## Project independence

LLM Wiki Studio is an independent open-source project. It is not an official project of any existing LLM Wiki implementation or Hermes Agent.
