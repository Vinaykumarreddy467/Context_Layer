# Getting started

This guide separates installing the Context Layer service from enabling it in an agent project. Install once from the Context Layer checkout; initialize each project that should share context.

## Requirements

- Python 3.12 or newer.
- SurrealDB 3.x, with the `surreal` executable available on `PATH`. If it is missing, the installer prints the install command for your platform.
- Network access to install Python dependencies and to download the embedding model once.
- Node.js, for the Copilot and OpenCode hooks.

## Install the service

From the Context Layer repository root, create a local environment file and set a local database password.

On Windows:

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
# Edit .env before the first database startup.
python bootstrap.py
```

On macOS/Linux:

```bash
test -f .env || cp .env.example .env
# Edit .env before the first database startup.
python3 bootstrap.py
```

The installer creates `venv`, installs the package, registers the `context-layer` command, configures the checkout, starts SurrealDB, applies migrations, and runs readiness diagnostics.

- **Windows:** it creates a user-level command shim and adds its directory to the current user's PATH. Reopen terminals for the updated PATH to take effect. The command is registered for the current Windows user, not for every account on the machine.
- **macOS/Linux:** it links the command into `~/.local/bin`. If that folder isn't on your `PATH`, the installer prints the line to add to your shell profile.

## Initialize a project

Change to the root of the project that should use Context Layer, then run:

```text
context-layer init
```

By default this enables project-scoped integrations for VS Code, Cursor, OpenCode, Claude Code, Copilot, and Codex, creates `.context-layer.json` if needed, records the platform selection in `.mcp/config.json`, and ensures the local database is running. The Context Layer checkout must remain at its installed location because generated MCP commands refer to it by absolute path.

Select clients explicitly when useful:

```text
context-layer init --client codex --client opencode
context-layer init --no-db
context-layer init --client claude_desktop
```

`--client` can be repeated. Claude Desktop is opt-in because it modifies a user-wide configuration. `--no-db` writes project/client configuration without starting SurrealDB.

Run it from the project's root, not a parent folder or a temporary directory: each folder that runs `init` gets its own identity, so a second `init` elsewhere splits the project's history under a different `task_slug`. See [Project identity](configuration.md#project-identity).

## Connect and verify

Restart or reload the target editor/client after configuration. Some clients require explicit MCP server approval or project trust: Claude Code asks you to approve the server in `.mcp.json` the first time, and Codex MCP registration and Codex project hook trust are distinct (see [Configuration](configuration.md#client-configuration)).

From the Context Layer checkout, run the readiness check:

```text
python scripts/diagnostics.py
```

It reports database connectivity/authentication, migration state, local embedding model readiness, and an MCP stdio handshake. Use `--download-model` to allow an uncached embedding model to download, `--timeout 180` for slower initial loading, or `--json` for machine-readable output. A successful diagnostic does not replace restarting the client after configuration changes.

## Using it day to day

With hooks in place, saving and loading happen on their own (see the [client table](../README.md#how-memory-flows) for what each client does). The most useful thing an agent can do by hand is record what shouldn't be lost:

```text
record_decision(task_slug="my-project", text="Use JWT, not sessions", rationale="services are stateless")
record_decision(task_slug="my-project", text="Retrying the upload without a timeout hangs", kind="dead_end")
```

The Claude Code and Codex session-start hooks remind the agent to do this. For other clients, add the [MCP-only guidance](../adapters/PROACTIVE_INSTRUCTIONS.md) to the project's rules.

## Run the MCP server directly

Normally, an MCP client starts the configured server as a child process; do not run a second copy for that same client. For development or diagnosis, start it manually from the Context Layer checkout:

```text
python start_mcp.py
```

Keep that terminal open, connect a client configured for a separate server process as appropriate, or press Ctrl+C to stop. A message that the process is waiting for an MCP client is expected. Do not type into the terminal: MCP uses stdin/stdout, and startup messages go to stderr.

## Upgrade

After pulling new code:

1. Install any new dependencies: `venv/bin/python -m pip install -e .` (on Windows, `venv\Scripts\python.exe`).
2. Restart your clients. The MCP server applies new migrations when it starts.
3. Run `context-layer init` in each project to pick up new hooks and plugins. Generated files are merged, not replaced, and hooks you added yourself are kept.

## Manual installation

If you do not want bootstrap to run the complete setup, create `.env`, create and activate a virtual environment, and install the package:

```text
python -m venv venv
python -m pip install -e .
python setup_mcp.py --no-db
```

Install and start SurrealDB separately. The standalone `setup_mcp.py` command writes configuration for the current working project; `--no-db` skips database startup.

## Common setup issues

- **`context-layer` is not recognized:** On Windows, reopen the terminal after bootstrap and check that `%LOCALAPPDATA%\ContextLayer\bin` is in the user PATH. On macOS/Linux, add `~/.local/bin` to your `PATH`, or call `venv/bin/context-layer` directly.
- **Database is not ready:** Check that SurrealDB is installed and on PATH, `.env` has a password, and `SURREAL_URL`, namespace, and database match the running server. Run `python scripts/diagnostics.py` from the checkout.
- **Client cannot find the MCP server:** Re-run `context-layer init` from the target project's root, review the generated client settings, and restart/reload the client.
- **Project identity missing:** Run `context-layer init` in the project or set `CONTEXT_LAYER_TASK_SLUG` explicitly.

More symptoms are covered in [Troubleshooting](operations.md#troubleshooting).
