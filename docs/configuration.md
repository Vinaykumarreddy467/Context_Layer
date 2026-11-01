# Configuration

Context Layer uses a local `.env` for service settings and a per-project identity file for grouping handoffs. Client configuration points to the installed Context Layer checkout; secrets belong in `.env`, not generated client files.

## Environment variables

Copy `.env.example` to `.env` in the Context Layer checkout. Existing process environment variables take precedence over values loaded from `.env`.

### Database

| Variable | Default | Purpose |
|---|---|---|
| `SURREAL_URL` | `ws://127.0.0.1:8010` | SurrealDB WebSocket endpoint. |
| `SURREAL_NS` | `dev` | SurrealDB namespace. |
| `SURREAL_DB` | `context_layer` | SurrealDB database. |
| `SURREAL_USER` | `root` | Database username. |
| `SURREAL_PASS` | Must be set locally | Database password. Set before the first local database startup. |
| `SURREAL_AUTH_LEVEL` | `root` | Where `SURREAL_USER` is defined: `root`, `namespace`, or `database`. See [Least-privilege database user](operations.md#least-privilege-database-user). |
| `SURREAL_ROOT_USER` / `SURREAL_ROOT_PASS` | `SURREAL_USER` / `SURREAL_PASS` at root level | Root login used only to start the local database and manage users. Set them when `SURREAL_USER` is an app user. |
| `CONTEXT_LAYER_DB_CONNECT_ATTEMPTS` | `3` | Connection attempts, with backoff, for transient network errors. |
| `CONTEXT_LAYER_TENANT_PREFIX` | Empty | Prefix for namespace separation. This is not an authorization boundary. |

### Project and extraction

| Variable | Default | Purpose |
|---|---|---|
| `CONTEXT_LAYER_TASK_SLUG` | Unset | Explicit project identity override. |
| `ANTHROPIC_API_KEY` | Unset | Enables Claude-based extraction in the automatic handoff path; without it, local rule-based extraction is used. Decisions extracted by Claude also go into the decision ledger. |
| `CONTEXT_LAYER_CLAUDE_MODEL` | `claude-opus-5-5` | Model name for the optional Claude extraction path. |
| `CONTEXT_LAYER_CLAUDE_TIMEOUT` | `60` | Seconds per Claude request. On any failure, extraction falls back to local rules. |
| `CONTEXT_LAYER_CLAUDE_MAX_RETRIES` | `2` | Retries for a failed Claude request. |
| `SKILLS_DIRS` | Empty | OS path-separated directories searched for skill files. |
| `FASTEMBED_CACHE_PATH` | `data/models` in the checkout | Where the embedding model is stored. |
| `TIKTOKEN_CACHE_DIR` | `data/models/tiktoken` in the checkout | Where the optional `tiktoken` tokenizer is stored. |

The embedding model is currently `BAAI/bge-small-en-v1.5` via FastEmbed. It is not configured by an environment variable. The model downloads once into `data/models` (FastEmbed's own default is a temp folder that many systems clear at boot). The MCP server loads it in the background after it starts, so the first tool call that needs embeddings may wait for it. Diagnostics do not download it unless explicitly requested.

Token counts use `tiktoken` when it is installed (it is part of the `dev` extra); otherwise they are estimated at four characters per token.

### HTTP API

| Variable | Default | Purpose |
|---|---|---|
| `CONTEXT_LAYER_API_KEY` | Empty | With a key set, every `scripts/api_server.py` request must send it. Without one, the API binds to loopback only. It does not apply to the MCP server, which is a stdio process. |
| `CONTEXT_LAYER_CORS_ORIGINS` | Empty | Comma-separated browser origins allowed to call the API. |

### Logging

| Variable | Default | Purpose |
|---|---|---|
| `CONTEXT_LAYER_LOG_LEVEL` | `INFO` for the MCP server and API, `WARNING` elsewhere | Stderr log level. |
| `CONTEXT_LAYER_LOG_FILE` | `data/logs/context-layer.log` | Log file, which keeps `INFO` and up. `-` disables it. |
| `CONTEXT_LAYER_LOG_FORMAT` | `text` | `json` writes one JSON object per line. |

### Node hooks

These apply to `context-layer-handoff.js` and `context-layer-checkpoint.js`, used by Copilot and OpenCode.

| Variable | Default | Purpose |
|---|---|---|
| `CONTEXT_LAYER_URL` / `SURREAL_HTTP_URL` | `http://127.0.0.1:8010` | SurrealDB HTTP endpoint. |
| `CONTEXT_LAYER_NS`, `_DB`, `_USER`, `_PASS` | `SURREAL_NS`, `_DB`, `_USER`, `_PASS` | Hook-specific database settings. |
| `CONTEXT_LAYER_PYTHON` | Checkout's `venv` | Python used to run the summarizer. |
| `CONTEXT_LAYER_CLI_DIR` | Set when deployed | Context Layer checkout. |
| `CONTEXT_LAYER_CHECKPOINT_TOKENS` | `50000` | Save a checkpoint once the transcript passes this estimate. |
| `CONTEXT_LAYER_MIN_INTERVAL` | `600` | Minimum seconds between checkpoints. |
| `CONTEXT_LAYER_GROWTH_PCT` | `0.3` | Minimum growth since the last checkpoint. |
| `CONTEXT_LAYER_DIR`, `CONTEXT_LAYER_CHECKPOINT_JS` | Set when deployed | Paths used by the OpenCode plugin. |

## Project identity

All sessions that should share handoffs must use the same `task_slug`. Context Layer resolves it in this order:

1. `CONTEXT_LAYER_TASK_SLUG` in the process environment.
2. The nearest `.context-layer.json`, searching from the working directory upward.
3. Otherwise, identity resolution fails with an actionable error; it does not silently derive a slug from the folder name.

`context-layer init` creates `.context-layer.json` when needed. Example:

```json
{
  "task_slug": "my-project"
}
```

Commit this file when project clones and agents should share the same identity. Do not reuse a slug for unrelated work. Slugs are case-sensitive, so `Context_layer` and `context_layer` are two separate projects.

## Client configuration

Run `context-layer init` from the target project's root. With no `--client` options, it enables the project's supported integrations. Repeat `--client` to select specific clients; `--no-db` skips starting the local database. Claude Desktop is opt-in because it writes to a global user configuration location.

The initializer records client selection in `.mcp/config.json` and writes or merges client settings, hooks, and plugin files for enabled clients. Some generated configuration files contain absolute paths to the Context Layer installation and the target project. Review those files before sharing the project or using it on another machine; rerun initialization after moving the checkout.

For Claude Code, the server goes in `.mcp.json` and the hooks in `.claude/settings.json`: `SessionStart`, `PreCompact`, `PostCompact`, and `SessionEnd` run `adapters/codex/hook.py`, and `PreToolUse` on edits runs `adapters/codex/file_context.py`.

Codex MCP server discovery may require separate CLI registration. From a terminal where Codex CLI is available, register the absolute Python and starter paths from the Context Layer checkout, then confirm registration with `codex mcp list`. Codex project hooks also require the project configuration to be trusted. Restart the client after setup.

The OpenCode plugin is deployed per project to `.opencode/plugins/context-layer.ts`. A global entry in `~/.config/opencode/opencode.json` or `.jsonc` makes the MCP tools available in every workspace, which suits OpenWork, but it doesn't install the plugin.

The initializer merges supported JSON configuration where possible and reports malformed files that it cannot safely merge. Keep a backup of client settings if you have custom configuration you cannot recreate.

## Local and generated files

- `.env`: local secrets/settings; ignored by Git. Never commit credentials.
- `.context-layer.json`: project identity; usually share/commit this when collaborators need a common project memory.
- `.mcp/config.json`: enabled integrations and server command configuration; generated for the project and ignored by Git.
- `.mcp.json` and other client settings and hooks: generated or merged for enabled platforms; may include absolute paths.
- `CONTEXT.md`: written to the session's working directory whenever a hook saves a handoff; ignored by Git in this repository. Add it to your project's `.gitignore` if you don't want it tracked.
- `data/handoffs.db/`: local SurrealDB data for the default startup configuration.
- `data/models/`: downloaded embedding model and tokenizer.
- `data/logs/`, `data/backups/`: log files and database backups.

See [Repository map](../FOLDER_STRUCTURE.md#generated-and-local-data) for generated paths.
