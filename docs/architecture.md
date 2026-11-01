# Architecture

Context Layer provides durable project memory to MCP-compatible agents. An agent or lifecycle adapter sends useful project state to the MCP server; the server stores and searches it; a later session requests a bounded context bundle.

## Component map

```text
Coding agent / MCP client                 Non-MCP agent or script
       │ MCP over stdio                          │ HTTP
       ▼                                         ▼
context_layer.server ── adapters and hooks ── scripts/api_server.py
       │                       │                 │
       ▼                       ▼                 ▼
context_layer.core ◄───────────┴─────────────────┘
       │
       ├── SurrealDB: handoffs, decision ledger, full-text and vector indexes, lineage
       └── FastEmbed: local text embeddings
```

- **MCP server** (`context_layer/server.py`): declares tools and a project context resource; ensures the configured local SurrealDB is reachable and applies pending migrations during startup. It answers the client straight away and loads the embedding model in the background, because a first-time download can outlast a client's connect timeout.
- **Core API** (`context_layer/core.py`): manages handoffs, the decision ledger, full-text/vector/hybrid retrieval, lineage, context assembly, token budgeting, and references. Each event loop shares one database connection, with retry and reconnect.
- **Migrations** (`context_layer/migrations.py`): the runner shared by the server and `scripts/run_migrations.py`. Each migration runs in one transaction with its version record.
- **Project identity** (`context_layer/project_identity.py`): maps sessions to a stable `task_slug` from an environment override or `.context-layer.json`.
- **Handoff extraction** (`context_layer/auto_handoff.py`): extracts structured decisions and next steps using local rules by default, with an optional Claude API path.
- **Compaction summaries** (`context_layer/compact_summary.py`): turns the summary a client's model writes when compacting into handoff fields.
- **HTTP API** (`scripts/api_server.py`): the same core over REST for agents without MCP. See the [HTTP API reference](mcp-reference.md#http-api).
- **Adapters** (`adapters/`, `hooks/`): connect supported host events to context loading or checkpointing. Each adapter depends on that host's event and payload format.

## Handoff data

A handoff is a durable checkpoint associated with a project slug. The current schema includes timestamps, branch, status, decisions, next steps, raw content, summary, platform session metadata, token count, compaction flag, schema version, extracted files/references, and embedding. A `continues_from` relation can connect successive handoffs. Versioned SurrealQL migrations are under `sql/migrations/`; the `version` field is set by migration `0002` and defaults to 1. `compacted` is true when the content is a distilled summary rather than a captured transcript.

`create_handoff` guards against duplicate checkpoints: a record with the same `task_slug` and the same normalized content (`content_hash`, a SHA-256 over whitespace-normalized raw content, migration `0004`) created within 60 seconds is skipped and the existing record is returned, so double-firing lifecycle events (for example PreCompact plus SessionEnd) do not create duplicate history. `platform_session_id` is metadata only and never triggers deduplication. Handoff creation with a `continues_from_id` runs in a SurrealDB transaction, so a failed lineage link leaves no orphan handoff. Capsule export includes the handoff's `version` as `capsule_version`.

The database stores user/agent-provided handoff text. Do not include credentials or unrelated sensitive conversation content. The embedding model runs locally after it has been obtained, but optional Claude extraction sends its transcript input to Anthropic when configured and used.

## Decision ledger

The `decision` table (migration `0005`) holds what should outlive any single handoff. Each entry has a `kind` (`decision`, or `dead_end` for an approach that failed or a pitfall), text, rationale, the files it names, and a `status` of `settled` or `superseded`. The record ID is derived from the project, kind, and normalized text, so recording the same statement again updates one entry. `supersedes_id` retires an older entry and links it to its replacement.

Entries come from three places, in order of how much they can be trusted:

1. An agent calling `record_decision`.
2. A client's compaction summary: "Errors and fixes" become dead ends, and a decisions section, when present, becomes decisions.
3. Decisions extracted by Claude when `ANTHROPIC_API_KEY` is set.

Decisions from the local rule-based extractor stay inside their handoff and never reach the ledger, because they are too noisy to treat as settled.

## Retrieval and context assembly

Agents can search by text, semantic similarity, or a hybrid method. Context assembly ranks available project context and fits it to a requested token budget; capsule export produces portable Markdown. The model receives only the context returned or read by the integration. Context Layer does not intercept or synchronize all platform conversations by itself.

`assemble_context` builds these sections, in priority order. Each takes a share of the budget and leaves the rest for the next.

| Priority | Section | Share of the budget | Content |
|---|---|---|---|
| 1 | Latest handoff | 40% | Summary, decisions, next steps, files, and refs first; the remaining room goes to the raw content. |
| 2 | Decision ledger | Up to 20% | Settled decisions and dead ends. |
| 3 | Lineage | Up to 30% | The direct predecessor handoff. |
| 4 | Related context | Up to 20% | Hybrid search results. |
| 5 | Same branch | Up to 10% | Other tasks on the branch. |

When raw content has to be cut, a captured transcript keeps its most recent part and other content keeps its start. The session-start hook asks for a 4,000-token bundle without the search section.

## Automatic capture scope

Automatic behavior requires a client integration that invokes Context Layer at lifecycle points such as session start, before compaction, or session end. Hook formats and event guarantees differ across clients and can change. MCP-only clients rely on the agent following instructions to checkpoint manually. See the adapter summary in the [MCP reference](mcp-reference.md#client-adapters).

In Claude Code a compaction produces two linked handoffs: `PreCompact` saves the raw transcript, then `PostCompact` stores the model's own summary with `compacted: true`. The summary is the better record; the transcript is kept as its predecessor.

The edit hook (`adapters/codex/file_context.py`) runs before every edit, so it avoids the package's imports. It uses the standard library under `python -S`, reads the project's ledger entries once per session into a temp state file, and reports each file at most once. Its failures are silent, and an edit is never blocked.

## Current limitations

- **Extraction without an API key is rough.** Local rules decide the summary, decisions, and next steps for `PreCompact` and `SessionEnd` handoffs. A later session may see more noise there than in a compaction summary or ledger entry.
- **Each save stores the whole transcript so far**, so a long session with several compactions keeps several overlapping copies.
- **Nothing is redacted.** Text typed in chat is stored as given. See [Data handling](operations.md#data-handling).
- **Hooks don't start the database or apply migrations.** Only the MCP server does. A hook that fires before the server has started fails quietly, and session-start context omits the ledger until migration `0005` is applied.
- **The HTTP API doesn't apply migrations.** See [Docker](operations.md#docker).
- **`summarize_for_window` doesn't link its compressed handoff** to the one it replaces, so that handoff has no lineage.
- **Embeddings cover only the start of long content**, because the model reads about 512 tokens. Search still indexes the full text.

## Current deployment boundary

The supported default is one local development setup with local SurrealDB. Tenant prefixes organize namespaces but do not provide authorization isolation. Before shared or hosted deployment, the application needs a reviewed authentication/authorization model, network controls, a retention policy, and operational monitoring. See [Operating Context Layer](operations.md).
