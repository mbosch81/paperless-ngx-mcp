# Contributing

1. Install [uv](https://docs.astral.sh/uv/) and run `uv sync`.
2. Optional: `uvx pre-commit install` to run the checks on every commit.
3. Make your change with tests. The CI gate requires:
   - `uv run ruff check .` and `uv run ruff format --check .`
   - `uv run mypy` (strict)
   - `uv run pytest` (coverage ≥ 85 %)
4. Use [Conventional Commits](https://www.conventionalcommits.org) (`feat:`, `fix:`, `docs:` …).
5. Update `CHANGELOG.md` under *Unreleased*.

## Design rules

- New tools go into `tools_read.py` or `tools_write.py`, are wrapped with `@tool_errors`,
  carry `ToolAnnotations`, and use `Annotated[..., Field(description=...)]` for every argument.
- Write tools must call `require_write()` and `audit()`, validate input, and must never delete data.
- Never log or return secrets; keep tool output compact (no raw API dumps).
- Tests use the in-memory `FakePaperless` transport – no network access in unit tests.
- Live tests (`-m integration`) must stay strictly read-only.
