# Repository structure

This document describes the current source tree. Generated configuration, local databases, virtual environments, caches, and reports may be present in a developer checkout but are not application source.

```text
context_layer/
├── context_layer/                    # Installable Python package
│   ├── __init__.py                   # Public core API
│   ├── core.py                       # SurrealDB access, handoffs, decision ledger, search, context assembly
│   ├── server.py                     # FastMCP server, tools, resources, startup
│   ├── auto_handoff.py               # Transcript extraction and handoff persistence
│   ├── compact_summary.py            # Turns a client's compaction summary into handoff fields
│   ├── export_capsule.py             # Portable Markdown context export
│   ├── migrations.py                 # Migration runner shared by the server and scripts
│   ├── project_identity.py           # Stable task_slug resolution
│   ├── paths.py                      # File-path matching (standard library only)
│   ├── env.py                        # .env loader (standard library only)
│   ├── log.py                        # Logging to stderr and a rotating file
│   └── trigger.py                    # Token-budget checkpoint trigger
├── adapters/                         # Agent and framework integrations
│   ├── codex/hook.py                 # Codex + Claude Code lifecycle hooks, including PostCompact
│   ├── codex/file_context.py         # Claude Code PreToolUse hook: ledger notes before an edit
│   ├── copilot/                      # VS Code Copilot adapter
│   ├── opencode/                     # OpenCode plugin and pre-compaction helper
│   ├── generic_loop.py               # Framework integration examples
│   └── PROACTIVE_INSTRUCTIONS.md     # Guidance for MCP-only clients
├── hooks/                            # Standalone Claude Code hook and shared JS client hooks
│   ├── pre_compact.py
│   ├── context-layer-checkpoint.js
│   └── context-layer-handoff.js
├── scripts/                          # Setup, launch, migration, and CLI utilities
│   ├── start_db.py                   # Start SurrealDB; --foreground for service managers
│   ├── run_migrations.py
│   ├── diagnostics.py                # Database, schema, embedding, and MCP readiness checks
│   ├── backup_db.py                  # Full database backup and restore
│   ├── create_app_user.py            # Least-privilege database user
│   ├── evaluate_retrieval.py         # Read-only search evaluation against labeled queries
│   ├── eval_fixture.py               # Deterministic retrieval-eval fixture + generated gold set
│   ├── run_mcp.py
│   ├── run_mcp.ps1
│   ├── api_server.py                 # REST API for any agent/script (stdlib, no deps)
│   ├── handoff_cli.py
│   ├── new_project.py
│   └── backfill_refs.py
├── sql/
│   ├── migrations/                   # Versioned migrations applied by the server
│   └── 001_schema.surql              # Human-readable schema/query reference
├── deploy/                           # systemd user units for the database and backups
├── tests/                            # Pytest suite (unit and integration)
├── docs/                             # User, operator, architecture, and contributor guides
├── .github/workflows/ci.yml          # Lint and tests on Linux and Windows
├── Dockerfile                        # HTTP API image
├── docker-compose.yml                # SurrealDB + HTTP API
├── mcp_server.py                     # Compatibility launcher
├── start_mcp.py                      # Friendly MCP starter with DB readiness messages
├── setup_mcp.py                      # Generate supported client configurations
├── bootstrap.py                      # First-time local setup
├── pyproject.toml                    # Package metadata and dependencies
├── requirements.txt                  # Runtime dependency list
├── constraints.txt                   # Dependency versions the tests ran against
├── context-layer-api.postman_collection.json  # Postman collection for the HTTP API
├── CHANGELOG.md                      # What changed
├── README.md                         # Product, setup, and operating guide
├── readme_bref.mmd                   # One-page architecture diagram and quick reference
└── FOLDER_STRUCTURE.md               # This file
```

The generated `graphify-out/` directory contains `graph.json` (graph data), `graph.html` (interactive viewer), `GRAPH_REPORT.md` (text analysis), `manifest.json`, `cost.json`, and reviewed community labels. These portable outputs are tracked for contributor reference. Graphify's cache, dated backups, signatures, and machine-specific metadata are local-only and ignored. See the [README](README.md) for viewing the graph and [Architecture](docs/architecture.md) for architecture details.

## Entry points

Run commands from the project root unless noted otherwise.

| Command | Purpose |
|---|---|
| `python bootstrap.py` | Check prerequisites, install the package, register the `context-layer` command, generate client configs and identity, start the local database, apply migrations, and run diagnostics. |
| `python start_mcp.py` | Start the MCP server, attempt local SurrealDB startup, and print actionable readiness errors. |
| `python mcp_server.py` | Compatibility entry point for existing MCP client configurations. |
| `python -m context_layer.server` | Start the package server directly. |
| `python setup_mcp.py --no-db` | Generate configured client files without starting SurrealDB. |
| `context-layer init` | Configure all project-scoped clients in the current project and ensure SurrealDB is running. |
| `context-layer init --no-db` | Configure all project-scoped clients without starting SurrealDB. |
| `python scripts/run_migrations.py` | Apply pending migrations; SurrealDB must already be running. |
| `python scripts/run_migrations.py --status` | Show migration status; SurrealDB must already be running. |
| `python scripts/diagnostics.py` | Check database, migrations, local embedding model, and MCP stdio readiness. |
| `python scripts/backup_db.py` | Back up the whole database; `--restore <file> --into <db>` restores into a new one. |
| `python scripts/create_app_user.py --write-env` | Create a least-privilege database user and switch `.env` to it. |
| `python scripts/handoff_cli.py summarize ...` | Summarize a transcript and store a handoff. |
| `python scripts/handoff_cli.py resume <task_slug>` | Fetch and mark the latest handoff as resumed. |
| `python scripts/handoff_cli.py sync [--cwd <dir>]` | Write the latest handoff as `CONTEXT.md` in the project dir. |
| `python scripts/handoff_cli.py export <task_slug> [--output <file>]` | Dump all handoffs for a task as JSON (portable backup). Doesn't include the decision ledger. |
| `python scripts/handoff_cli.py import <file> [--task-slug <slug>]` | Restore handoffs from an export file. |
| `python scripts/handoff_cli.py consolidate <task_slug> [--git-branch <branch>]` | Merge all handoffs for a task into a canonical current-state handoff (dedup decisions, supersede old, sync CONTEXT.md). Uses Claude if `ANTHROPIC_API_KEY` set, else local heuristic. |
| `python scripts/handoff_cli.py check` | Per-client lifecycle check: DB reachable, embedder loads, all 4 adapter files present. |
| `python scripts/handoff_cli.py forget <task_slug> --yes` | Delete all handoffs for a task (correction/forget; requires `--yes`). Decision ledger entries stay. |
| `python scripts/handoff_cli.py backup [--dir <dir>]` | Export every task's handoffs to `<dir>/<date>/<task_slug>.json` (scheduled-backup primitive). Doesn't include the decision ledger. |
| `python scripts/eval_fixture.py` | Create the deterministic retrieval-eval fixture and gold set (`output/eval/gold_set.json`); `--cleanup` deletes the fixture handoffs. |
| `python scripts/api_server.py [--host 127.0.0.1] [--port 8123]` | Serve the REST API (`/health`, `/context/{slug}`, `/capsule/{slug}`, `/search`, `POST /handoffs`, `/summarize`, `/sync`). `CONTEXT_LAYER_API_KEY` is required to bind beyond loopback. |
| `pytest -m "not integration"` | Run the unit tests. See [Development](docs/development.md). |

## Generated and local data

The following paths are local runtime or generated data, not source modules:

- `venv/` — local Python environment created by bootstrap.
- `data/handoffs.db/` — default SurrealDB RocksDB store.
- `data/models/` — downloaded embedding model and tokenizer.
- `data/logs/`, `data/backups/` — log files and database backups.
- `.mcp/`, `.mcp.json`, `.vscode/`, `.cursor/`, `.claude/`, `.codex/`, and `opencode.json` — client configuration; some files contain local absolute paths.
- `.context-layer.json` — project identity. Commit this file when clones should share one `task_slug`.
- `.opencode/` and `copilot-hooks.json` — generated plugin or hook output where present.
- `output/` — generated artifacts such as retrieval-eval gold sets (`output/eval/gold_set.json`).
- `CONTEXT.md` — generated by `sync` and by hooks in the working directory; not source.
- `graphify-out/cache/`, dated backup directories, and `.graphify_*` runtime metadata — local Graphify state. Portable graph reports and viewer files are checked in.

Review generated configuration before sharing it. Keep credentials and machine-specific paths out of public source control.

## Schema files

`sql/migrations/` is the versioned migration source used by the MCP server at startup. `sql/001_schema.surql` is a reference file for manual inspection and query examples; the server does not apply it as a migration. See [sql/migrations/README.md](sql/migrations/README.md). Start with the [documentation index](README.md#documentation) for user and contributor guides.
