# Operating Context Layer

The default setup is one developer, one machine, and a local SurrealDB. This guide covers running it reliably, and what to check before going further.

## Run the database as a service (Linux, systemd user units)

```bash
mkdir -p ~/.config/systemd/user
for f in context-layer-db.service context-layer-backup.service context-layer-backup.timer; do
  sed "s|@CHECKOUT@|$PWD|g" deploy/$f > ~/.config/systemd/user/$f
done
systemctl --user daemon-reload
systemctl --user enable --now context-layer-db context-layer-backup.timer
```

`scripts/start_db.py --foreground` runs SurrealDB under the service manager, so it restarts after a crash. Don't run it alongside an already-running database on port 8010. On macOS use a launchd agent that runs the same command; on Windows a Task Scheduler "At log on" task.

Without a service, the MCP server starts SurrealDB on demand and leaves it running. Hooks don't start it, so a hook that fires first after a reboot can fail until the MCP server is up.

## Docker

`cp .env.example .env`, set `SURREAL_PASS` and `CONTEXT_LAYER_API_KEY`, then `docker compose up -d`. This runs SurrealDB and the HTTP API only; MCP servers stay stdio processes started by your editor.

The API doesn't apply migrations, so apply them once on a fresh database, and again after an upgrade, before using it. With the containers running, from the checkout on the host:

```bash
python scripts/run_migrations.py
```

The compose file publishes SurrealDB on `127.0.0.1:8010`, the same port as the local default, so stop any local SurrealDB first. Do this before the first write: creating a handoff on an unmigrated database makes a table without the schema.

## Migrations

The MCP server applies pending migrations when it starts. Check them or apply them by hand with `python scripts/run_migrations.py --status` and `python scripts/run_migrations.py`. See the [migration workflow](../sql/migrations/README.md).

## Backups

`python scripts/backup_db.py` writes `data/backups/<db>-<timestamp>.surql` (keeps the newest 14). Restore never overwrites the live database:

```bash
python scripts/backup_db.py --restore data/backups/<file>.surql --into context_layer_restored
SURREAL_DB=context_layer_restored python scripts/diagnostics.py
```

`python scripts/handoff_cli.py backup` is a lighter alternative that exports each project's handoffs as JSON. It doesn't include the decision ledger, so use `backup_db.py` for a full backup.

## Logs

Logs go to stderr and `data/logs/context-layer.log` (5 MB x 3). `CONTEXT_LAYER_LOG_LEVEL`, `CONTEXT_LAYER_LOG_FORMAT=json` and `CONTEXT_LAYER_LOG_FILE` (`-` disables the file) control them. Hook failures, which clients hide, are logged here, and every MCP tool call is logged with its duration.

## Data handling

- **What is stored:** handoffs hold the text of user and assistant messages; tool output and reasoning are skipped by the Claude Code, Codex, and OpenCode adapters. The Copilot checkpoint hook stores the transcript file as it finds it. Nothing is redacted, so a secret typed in chat is stored as typed.
- **Where it goes:** handoffs stay on your machine, with one exception: when `ANTHROPIC_API_KEY` is set, transcripts are sent to Anthropic for extraction. The embedding model and tokenizer are downloaded once, and embedding runs locally.
- **`CONTEXT.md`:** hooks write the latest summary, decisions, and next steps to this file in the session's working directory. Add it to `.gitignore` in projects where it shouldn't be committed.
- **Removing data:** `python scripts/handoff_cli.py forget <task_slug> --yes` deletes a project's handoffs. Ledger entries are separate and stay. There is no retention policy, so nothing expires on its own.

## Security

MCP runs over stdio and has no network listener. The HTTP API is the only service Context Layer exposes:

- Without `CONTEXT_LAYER_API_KEY`, it binds to loopback only and answers only requests with a localhost `Host` header, which blocks DNS rebinding.
- It refuses to listen on another address without a key.
- CORS is off unless `CONTEXT_LAYER_CORS_ORIGINS` lists an origin, and POST bodies must be JSON.

Database credentials live in `.env`, which is ignored by Git. Generated client files reference the checkout and don't hold the password.

## Least-privilege database user

`python scripts/create_app_user.py --write-env` creates a database-level user, switches `.env` to it, and keeps root only in `SURREAL_ROOT_USER`/`SURREAL_ROOT_PASS`. The test suite needs root, since it creates and drops throwaway databases.

## Reproducible installs

`constraints.txt` holds the dependency versions the tests ran against. For an exact install: `pip install -c constraints.txt -e .`.

## Troubleshooting

Start with `python scripts/diagnostics.py`, then check `data/logs/context-layer.log`.

- **MCP connection timed out:** the server normally answers within a few seconds, but starting the database can add up to 30. Check that SurrealDB can start and that nothing else holds port 8010.
- **First semantic search or handoff is slow:** the embedding model is loading, or downloading for the first time, in the background. It is stored in `data/models`, so this happens once. Pre-fetch it with `python scripts/diagnostics.py --download-model`.
- **HTTP 401 from a hook:** the hook can't find the database password. Check `SURREAL_PASS` and `SURREAL_AUTH_LEVEL` in the checkout's `.env`.
- **"The table 'decision' does not exist":** migration `0005` isn't applied yet. Restart the client, or run `python scripts/run_migrations.py`.
- **New hooks don't run:** run `context-layer init` in the project again and restart the client.
- **No context at session start:** a fresh project has nothing saved yet. Otherwise, check that `.context-layer.json` resolves to the slug you expect with `python -m context_layer.project_identity resolve <dir>`. Two folders with different slugs have separate histories.
- **OpenCode saves nothing:** the plugin is deployed per project, so run `context-layer init` in that project. A global MCP entry gives the tools but not the plugin.
