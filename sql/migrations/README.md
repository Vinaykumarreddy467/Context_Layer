# SurrealDB migrations

The application schema is managed by the numbered SurrealQL files in this directory. The MCP server applies pending migrations during normal startup and records applied versions in the `schema_version` table. Hooks and the HTTP API don't apply them.

| Version | Adds |
|---|---|
| `0001` | The `handoff` table, full-text and vector indexes, the `continues_from` relation, and `schema_version`. |
| `0002` | The handoff `version` field. |
| `0003` | Makes `git_branch` optional. |
| `0004` | `content_hash` for duplicate detection. |
| `0005` | The `decision` table (decision ledger). |
| `0006` | Stores `task_slug` trimmed and lowercased, and normalizes existing records. |

## Migration workflow

1. Check the current database state:

   ```bash
   python scripts/run_migrations.py --status
   ```

   The database must already be reachable with the configured `SURREAL_*` variables.

2. Add a new file with the next four-digit version, for example `0007_add_handoff_field.surql`.
3. Make the migration safe to apply to the expected prior schema. Avoid editing migrations that have already shipped or been applied; add a new migration instead.
4. Validate the migration against a disposable database before using it with important data. The test suite does this for you: it migrates a throwaway database from scratch.
5. Start the MCP server or run `python scripts/run_migrations.py` to apply pending versions.
6. Confirm the result with `python scripts/run_migrations.py --status`.

Each migration file runs as one transaction together with its `schema_version` record (`context_layer/migrations.py`, shared by the MCP server and `scripts/run_migrations.py`). If any statement fails, the whole migration is rolled back and nothing is recorded. Don't put `USE NS ... DB ...` in a migration: the runner rejects it, because it would redirect the migration away from the configured `SURREAL_NS` / `SURREAL_DB`.

Code that reads a new table may run before the migration does, because hooks start independently of the MCP server. Make that path tolerate the missing table, as `assemble_context` does for the decision ledger.

## Manual database and connections

The standalone migration runner does not start SurrealDB. Start the database first, then configure `SURREAL_URL`, `SURREAL_NS`, `SURREAL_DB`, `SURREAL_USER`, and `SURREAL_PASS` in the process environment (plus `SURREAL_AUTH_LEVEL` for a non-root user). The default local database is `dev/context_layer` at `ws://127.0.0.1:8010`.

`python scripts/run_migrations.py --fake <version>` marks a version as applied without executing its SQL. Use this only after manually applying the corresponding schema changes to the same database.

## Reference schema

`sql/001_schema.surql` is a human-readable schema and query reference. It contains sample data-changing queries, including an example delete; it is not the versioned migration file and is not automatically executed by the MCP server. For actual schema evolution, use numbered migrations in this directory.
