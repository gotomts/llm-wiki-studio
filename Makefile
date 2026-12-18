.PHONY: sync init ingest serve check

PORT ?= 8765
SESSION_ID ?= $(LLM_WIKI_STUDIO_SESSION_ID)

sync:
	uv sync --locked

init:
	uv run llm-wiki-studio init

ingest:
	@test -n "$(SESSION_ID)" || (echo "usage: make ingest SESSION_ID=<hermes session id>" >&2; exit 2)
	uv run llm-wiki-studio ingest --session-id "$(SESSION_ID)"

serve:
	uv run llm-wiki-studio serve --host 127.0.0.1 --port $(PORT)

check:
	uv run ruff format --check .
	uv run ruff check .
	uv run mypy
	uv run pytest -q
