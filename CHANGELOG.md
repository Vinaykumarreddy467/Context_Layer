# Changelog

## Unreleased

### Added
- Pytest suite and GitHub Actions CI on Linux and Windows.
- Optional least-privilege database user (`scripts/create_app_user.py`, `SURREAL_AUTH_LEVEL`).
- Transactional, shared migration runner (`context_layer/migrations.py`).
- Structured logging to stderr and a rotating file (`context_layer/log.py`); every MCP tool call is logged.
- Docker/compose files, systemd units, `scripts/backup_db.py` and `docs/operations.md`.
- Claude Code setup: `.mcp.json` plus SessionStart / PreCompact / SessionEnd hooks.

### Changed
- HTTP API: CORS off by default, localhost-only without an API key, JSON-only POST, no error details in 500s.
- One shared database connection per event loop with retry and reconnect.
- Claude extraction uses the async client, structured output, a timeout and retries; default model is `claude-opus-5-5`.
- Hooks and bootstrap work on Linux and macOS as well as Windows.

### Fixed
- Migrations 0001/0002 no longer force `dev/context_layer`.
- Codex/Claude Code PreCompact and SessionEnd handoff saves.
