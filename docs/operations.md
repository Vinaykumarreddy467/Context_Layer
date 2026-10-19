# Operating Context Layer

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

## Docker

`cp .env.example .env`, set `SURREAL_PASS` and `CONTEXT_LAYER_API_KEY`, then `docker compose up -d`. This runs SurrealDB and the HTTP API only; MCP servers stay stdio processes started by your editor.

## Backups

`python scripts/backup_db.py` writes `data/backups/<db>-<timestamp>.surql` (keeps the newest 14). Restore never overwrites the live database:

```bash
python scripts/backup_db.py --restore data/backups/<file>.surql --into context_layer_restored
SURREAL_DB=context_layer_restored python scripts/diagnostics.py
```

## Logs

Logs go to stderr and `data/logs/context-layer.log` (5 MB x 3). `CONTEXT_LAYER_LOG_LEVEL`, `CONTEXT_LAYER_LOG_FORMAT=json` and `CONTEXT_LAYER_LOG_FILE` (`-` disables the file) control them. Hook failures, which clients hide, are logged here.

## Least-privilege database user

`python scripts/create_app_user.py --write-env` creates a database-level user, switches `.env` to it, and keeps root only in `SURREAL_ROOT_USER`/`SURREAL_ROOT_PASS`. The test suite needs root, since it creates and drops throwaway databases.

## Reproducible installs

`constraints.txt` holds the dependency versions the tests ran against. For an exact install: `pip install -c constraints.txt -e .`.
