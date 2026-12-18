# Agent instructions

- **Scope:** the linked GitHub Issue is the source of truth for scope and acceptance. Do not add work it does not ask for.
- **Language:** public repository prose (README, docs, code comments for users, commit messages, Issue and PR text) is English.
- **Synthetic data only:** fixtures and examples are synthetic. Never commit real agent memory, session transcripts, exports, credentials, or private URLs.
- **Tests first:** use TDD (red, green, refactor). Run `make check` (format, lint, type check, tests), `make audit`, and `make secrets` before committing.
- **External systems stay external:** do not fork, vendor, or patch Hermes Agent or `llmwiki-harness`. Integrate through supported CLI/state interfaces and an adapter layer.
- **Runtime state stays outside the repository:** data lives under the configurable data directory (`LLM_WIKI_STUDIO_DATA_DIR`, git-ignored `runtime/` by default). Never write to Hermes configuration, profiles, memory, or skills.
- **Derived UI:** structured memory is authoritative. HTML, SVG, and the llmwiki vault are projections of it and must never become the only copy of a fact.
