.PHONY: sync init probe watch serve check audit secrets

PORT ?= 8765
SYNC_INTERVAL ?= 0
GITLEAKS ?= gitleaks
# Partial matches: "GPL" also covers LGPL and AGPL identifiers; the long form covers classifiers.
LICENSE_DENYLIST := GPL;General Public License

sync:
	uv sync --locked

init:
	uv run llm-wiki-studio init

# One synchronization pass of the configured Discord threads (LLM_WIKI_STUDIO_SYNC_CHAT_IDS).
probe:
	uv run llm-wiki-studio sync

watch:
	uv run llm-wiki-studio sync --watch

serve:
	uv run llm-wiki-studio serve --host 127.0.0.1 --port $(PORT) --sync-interval $(SYNC_INTERVAL)

check:
	uv run ruff format --check .
	uv run ruff check .
	uv run mypy
	uv run pytest -q

# Vulnerability audit of every locked dependency, then a license audit of runtime-only
# dependencies installed into a throwaway environment.
audit:
	@set -eu; tmp="$$(mktemp -d)"; trap 'rm -rf "$$tmp"' EXIT; \
	uv export --frozen --all-groups --no-emit-project --format requirements-txt \
		-o "$$tmp/requirements.txt" >/dev/null; \
	uv run --frozen --group audit pip-audit --strict --disable-pip -r "$$tmp/requirements.txt"; \
	UV_PROJECT_ENVIRONMENT="$$tmp/runtime" uv sync --frozen --no-dev --no-install-project --quiet; \
	uv run --frozen --group audit pip-licenses --python "$$tmp/runtime/bin/python" \
		--from=mixed --partial-match --fail-on "$(LICENSE_DENYLIST)" --format=markdown

secrets:
	$(GITLEAKS) git --redact --no-banner .
