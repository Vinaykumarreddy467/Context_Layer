# Changelog

## Unreleased

### Added
- Pytest suite and GitHub Actions CI on Linux and Windows.
- Optional least-privilege database user (`scripts/create_app_user.py`, `SURREAL_AUTH_LEVEL`).
- Transactional, shared migration runner (`context_layer/migrations.py`).
- Structured logging to stderr and a rotating file (`context_layer/log.py`); every MCP tool call is logged.
- Docker/compose files, systemd units, `scripts/backup_db.py` and `docs/operations.md`.
- Claude Code setup: `.mcp.json` plus SessionStart / PreCompact / SessionEnd hooks.
- Decision ledger (migration 0005): settled decisions and dead ends per project, kept across handoffs, with `record_decision` / `list_decisions` MCP tools and supersession. Session-start context includes them, and the session-start hook reminds the agent to record them.
- Claude Code PostCompact hook: Claude's own compaction summary is stored as a distilled handoff (`compacted: true`); its "Errors and fixes" become dead ends in the ledger (`context_layer/compact_summary.py`).
- Claude Code PreToolUse hook on edits (`adapters/codex/file_context.py`): ledger entries that name the file are added to the agent's context right before it edits that file.

### Changed
- Documentation brought up to date with the code: README, all guides, the repository map, the diagram and quick reference, and the schema reference. Added an HTTP API reference, a data handling section, upgrade steps, troubleshooting, and known limitations.
- HTTP API: CORS off by default, localhost-only without an API key, JSON-only POST, no error details in 500s.
- One shared database connection per event loop with retry and reconnect.
- Claude extraction uses the async client, structured output, a timeout and retries; default model is `claude-opus-5-5`.
- Hooks and bootstrap work on Linux and macOS as well as Windows.

### Fixed
- Migrations 0001/0002 no longer force `dev/context_layer`.
- Codex/Claude Code PreCompact and SessionEnd handoff saves.
- MCP connect timeouts after a reboot: the embedding model is kept in `data/models` instead of a temp folder, and loads in the background after the server answers the client.
- Session-start context kept only the end of the transcript and dropped the summary, decisions and next steps; now those come first and only the transcript is trimmed.
- OpenCode plugin never saved anything: it listens on the `event` hook for `session.idle`, reads messages with the SDK's real call shape, and passes the transcript in a temp file instead of an environment variable. The superseded `adapters/opencode/compaction-plugin.ts` is removed.
- File extraction cut `.json`/`.tsx`/`.jsonc` to `.js`/`.ts`, counted library names like `Next.js` as files and `SHA-256`/`UTF-8` as issue refs; `find_handoffs_by_file("auth.py")` no longer matches `oauth.py`.
