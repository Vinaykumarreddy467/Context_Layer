# Development

This guide is for contributors working in the Context Layer checkout. See [Repository map](../FOLDER_STRUCTURE.md) for the package and script layout.

## Install for development

The package declares runtime dependencies in `pyproject.toml` and optional development dependencies under the `dev` extra:

```text
python -m venv venv
# Activate the environment for your shell.
python -m pip install -e ".[dev]"
```

Configure `.env` before running the integration tests. The `dev` extra includes pytest, pytest-asyncio, ruff, and tiktoken.

## Tests and data safety

`tests/` is a pytest suite. Unit tests need no database. Tests marked `integration` need a running SurrealDB and a root login, because they create and drop their own database.

```bash
pytest -m "not integration"            # unit tests, no database
SURREAL_DB=context_layer_test3 pytest  # everything, against SurrealDB
```

On Windows, set the variable first: `$env:SURREAL_DB = "context_layer_test3"`.

`tests/conftest.py` protects your data: `SURREAL_DB` must contain "test", or the run refuses to start, and a random name is used when it is unset. The test database is dropped and migrated before the session and dropped afterwards. The suite also removes any Claude API key, so it never calls the paid API.

Tests log to `data/logs/context-layer.log` like any other run. Set `CONTEXT_LAYER_LOG_FILE=-` to keep them out of it.

`tests/test_opencode_plugin.py` loads the TypeScript plugin, so it needs Bun, or Node 22.6+ built with TypeScript support (some distro packages lack it). It skips otherwise.

## Lint and CI

```bash
ruff check .
pre-commit install   # optional: run ruff on each commit
```

`.github/workflows/ci.yml` runs ruff, the unit tests, and the integration tests against an in-memory SurrealDB, on Linux and Windows with Python 3.12 and Node 22.

## Code changes

- Keep schema changes in a new numbered file under `sql/migrations/`; do not rewrite a migration that has shipped or been applied.
- Keep MCP protocol output on stdout and startup/logging messages on stderr for stdio clients.
- Preserve clear startup and diagnostic errors so users can distinguish database, migration, model, and client setup failures.
- Keep client-specific lifecycle assumptions inside adapters and document limitations when host event support is incomplete.
- Keep `adapters/codex/file_context.py` free of third-party imports. It runs before every edit under `python -S`, and it loads `context_layer/env.py`, `paths.py`, and `project_identity.py` directly by path, so those three must stay standard-library only and import nothing heavy at module level.
- In the OpenCode plugin, export only `ContextLayerPlugin`: OpenCode calls every export of a plugin file as a plugin.
- Never commit `.env`, real credentials, or machine-specific generated paths.

See [Migration workflow](../sql/migrations/README.md) before changing the schema.

## Retrieval evaluation

`scripts/evaluate_retrieval.py` compares search results with a labeled JSON dataset. Each case needs a query, project `task_slug`, and one or more relevant handoff IDs:

```json
{
  "cases": [
    {
      "query": "Why did we choose SurrealDB?",
      "task_slug": "context-layer",
      "relevant_ids": ["handoff:REPLACE_WITH_ID"]
    }
  ]
}
```

The baseline is reproducible: `scripts/eval_fixture.py` creates six deterministic handoffs under the `eval-fixture` task slug (fixed content, so embeddings and scores are stable), writes a gold set with the real record IDs to `output/eval/gold_set.json`, and prints the evaluation command. No machine-specific handoff IDs are committed. Recreate the fixture and re-run the baseline after retrieval changes:

```text
python scripts/eval_fixture.py
python scripts/evaluate_retrieval.py output/eval/gold_set.json --search hybrid -k 5
```

Recorded baseline (hybrid `-k 5`): hit rate 1.000, mean recall 1.000, mean precision 0.200, MRR 0.917.

Run each search mode against the same labeled set to compare rankings:

```text
python scripts/evaluate_retrieval.py output/eval/gold_set.json --search hybrid -k 5
python scripts/evaluate_retrieval.py output/eval/gold_set.json --search text -k 5 --json
python scripts/evaluate_retrieval.py output/eval/gold_set.json --search semantic -k 5 --min-mrr 0.6
```

Remove the fixture handoffs when done:

```text
python scripts/eval_fixture.py --cleanup
```

The evaluator only reads/searches the configured database; it does not create handoffs. `hit_rate@k` is the fraction of queries with any expected handoff in the results; `mean_recall@k` is the average fraction of expected handoffs found; `mean_precision@k` is the average fraction of returned slots that are relevant; `MRR@k` rewards putting a relevant result near the top. These scores reflect the quality of the labeled examples, so review expected IDs carefully and keep the dataset representative of real resume questions.
