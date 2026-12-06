"""
Context Layer: core data-access functions for the handoff/ledger system.
Wraps SurrealDB so nothing downstream ever has to write SurrealQL.

Requires: pip install surrealdb
Schema is managed by the versioned migrations in `sql/migrations/`.
"""

import asyncio
import hashlib
import hmac
import os
import re
import threading
import weakref
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Optional

from surrealdb import AsyncSurreal
from surrealdb.errors import NotAllowedError, NotFoundError, TransportError
from surrealdb.data.types.record_id import RecordID

from .paths import file_basename, file_matches

# Separates the generated summary from captured transcript text in raw_content.
HANDOFF_CONTENT_SEPARATOR = "\n\n===CONTEXT_LAYER_SUMMARY_TRANSCRIPT_SEPARATOR===\n\n"

# Connect to a standalone `surreal start` server, not a second embedded
# instance -- two embedded processes can't safely share one RocksDB file.
SURREAL_URL = os.environ.get("SURREAL_URL", "ws://127.0.0.1:8010")
SURREAL_NS = os.environ.get("SURREAL_NS", "dev")
SURREAL_DB = os.environ.get("SURREAL_DB", "context_layer")
SURREAL_USER = os.environ.get("SURREAL_USER", "root")
SURREAL_PASS = os.environ.get("SURREAL_PASS", "")
# Level SURREAL_USER is defined at: "root" (default), "namespace" or
# "database". Use a database-level user (scripts/create_app_user.py) so the
# app never holds root credentials.
SURREAL_AUTH_LEVEL = os.environ.get("SURREAL_AUTH_LEVEL", "root").strip().lower()
# Root credentials start the local server and create the app user. With a
# root-level SURREAL_USER they default to it; otherwise set them explicitly.
SURREAL_ROOT_USER = os.environ.get("SURREAL_ROOT_USER") or (
    SURREAL_USER if SURREAL_AUTH_LEVEL == "root" else "root")
SURREAL_ROOT_PASS = os.environ.get("SURREAL_ROOT_PASS") or (
    SURREAL_PASS if SURREAL_AUTH_LEVEL == "root" else "")

# Multi-tenancy: optional namespace prefix for isolation (e.g., "user_123_")
# Set CONTEXT_LAYER_TENANT_PREFIX to enable. Empty = single-tenant (default).
TENANT_PREFIX = os.environ.get("CONTEXT_LAYER_TENANT_PREFIX", "")
# Auth: optional API key for MCP server (set CONTEXT_LAYER_API_KEY to enable)
API_KEY = os.environ.get("CONTEXT_LAYER_API_KEY", "")

# Local embedding model (fastembed, ONNX, offline, no API key).
# 384-dim vectors matching the HNSW index in sql/migrations/0001_initial_schema.surql.
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
ROOT = Path(__file__).resolve().parent.parent


def normalize_task_slug(task_slug: Optional[str]) -> Optional[str]:
    """The canonical form of a task slug: trimmed and lowercased.

    Slugs were compared exactly, so "Context_layer" and "context_layer" were
    two projects with separate histories. Every core function that takes a
    slug normalizes it first, and migration 0006 makes the database store
    the same form (string::lowercase) whatever writes it.
    """
    return task_slug.strip().lower() if task_slug is not None else None

_embedder = None
_embedder_lock = threading.Lock()


def embedding_cache_dir() -> Path:
    """Where the embedding model is stored: FASTEMBED_CACHE_PATH, else <checkout>/data/models.

    fastembed's own default is <tmp>/fastembed_cache, which many Linux systems
    clear at boot, so the model was downloaded again after every restart.
    """
    configured = os.environ.get("FASTEMBED_CACHE_PATH")
    return Path(configured).expanduser() if configured else ROOT / "data" / "models"


def import_embedding_runtime() -> None:
    """Import fastembed and its native libraries (numpy, onnxruntime, tokenizers)
    on the calling thread. Call it before any worker thread loads the model.

    On Windows, loading a native DLL on one thread while another thread is
    being started can deadlock both on the OS loader lock. CI hit exactly
    this: the MCP warmup thread hung importing numpy while the event loop
    hung in Thread.start() for asyncio.to_thread, and the tool call never
    returned. Importing here, on the main or event-loop thread, means worker
    threads only ever find these modules already loaded. A no-op once done.
    """
    import fastembed  # noqa: F401


def _load_embedder():
    """Load the embedding model once per process, downloading it on first use. Thread-safe.

    Call import_embedding_runtime() on the main or event-loop thread first
    when this runs in a worker thread (see its docstring)."""
    global _embedder
    with _embedder_lock:
        if _embedder is None:
            from fastembed import TextEmbedding
            _embedder = TextEmbedding(
                model_name=EMBEDDING_MODEL, cache_dir=str(embedding_cache_dir()))
    return _embedder


async def _ensure_embedder_loaded():
    """Load the embedding model in a worker thread so the event loop keeps running."""
    if _embedder is None:
        import_embedding_runtime()  # native imports stay on this thread
        await asyncio.to_thread(_load_embedder)


def _get_embedder():
    """The embedding model, loading it synchronously if it isn't loaded yet."""
    return _embedder if _embedder is not None else _load_embedder()


def _embed(text: str) -> list[float]:
    """Embed text locally into a 384-dim vector."""
    return list(_get_embedder().embed([text]))[0].tolist()


async def _embed_async(text: str) -> list[float]:
    """_embed in a worker thread: loading and inference never block the event loop."""
    if _embedder is None:
        import_embedding_runtime()  # native imports stay on this thread
    return await asyncio.to_thread(_embed, text)


def _to_record_id(s: str) -> RecordID:
    """Parse 'handoff:abc' (or 'handoff:⟨...⟩') into a RecordID for RELATE."""
    table, _, key = s.partition(":")
    return RecordID(table, key.strip("⟨⟩"))


def _content_hash(raw_content: str) -> str:
    """SHA-256 over whitespace-normalized raw_content for duplicate detection."""
    normalized = " ".join(raw_content.split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _tenant_ns(base_ns: str) -> str:
    """Apply tenant prefix to namespace for multi-tenancy isolation."""
    if TENANT_PREFIX:
        return f"{TENANT_PREFIX}{base_ns}"
    return base_ns


def signin_params(
    user: str, password: str, ns: str, db: str, level: str = "root",
) -> dict:
    """Build SurrealDB signin credentials for a root, namespace or database user."""
    if level not in {"root", "namespace", "database"}:
        raise ValueError(
            f"SURREAL_AUTH_LEVEL must be root, namespace or database, not {level!r}"
        )
    params = {"username": user, "password": password}
    if level in {"namespace", "database"}:
        params["namespace"] = ns
    if level == "database":
        params["database"] = db
    return params


async def _connect(ns: Optional[str] = None, db: Optional[str] = None) -> AsyncSurreal:
    """Connect to SurrealDB. Optional ns/db override for multi-tenancy."""
    namespace, database_name = _tenant_ns(ns or SURREAL_NS), db or SURREAL_DB
    database = AsyncSurreal(SURREAL_URL)
    await database.connect()
    await database.signin(signin_params(
        SURREAL_USER, SURREAL_PASS, namespace, database_name, SURREAL_AUTH_LEVEL,
    ))
    await database.use(namespace, database_name)
    return database


CONNECT_ATTEMPTS = max(1, int(os.environ.get("CONTEXT_LAYER_DB_CONNECT_ATTEMPTS", "3")))
# Errors that mean the socket is unusable (as opposed to a bad query).
_CONNECTION_ERRORS = (OSError, TransportError, asyncio.TimeoutError)

# One live connection per (event loop, namespace, database). Keyed weakly by
# loop so connections from finished asyncio.run() calls are not reused.
_shared_connections: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict]" = (
    weakref.WeakKeyDictionary())


async def _connect_with_retry(ns: Optional[str] = None, db: Optional[str] = None) -> AsyncSurreal:
    """_connect with exponential backoff for transient network errors (not auth errors)."""
    delay = 0.25
    for attempt in range(1, CONNECT_ATTEMPTS + 1):
        try:
            return await _connect(ns, db)
        except _CONNECTION_ERRORS:
            if attempt == CONNECT_ATTEMPTS:
                raise
            await asyncio.sleep(delay)
            delay *= 2
    raise AssertionError("unreachable")


@asynccontextmanager
async def _db(ns: Optional[str] = None, db: Optional[str] = None) -> AsyncIterator[AsyncSurreal]:
    """Borrow this event loop's shared connection, opening it on first use.

    The SDK multiplexes concurrent requests over one websocket, so callers
    share it instead of paying a connect + signin per call. A connection error
    discards it; the next call reconnects.
    """
    loop = asyncio.get_running_loop()
    state = _shared_connections.get(loop)
    if state is None:
        state = _shared_connections[loop] = {"lock": asyncio.Lock(), "conns": {}}
    key = (ns, db)
    async with state["lock"]:
        conn = state["conns"].get(key)
        if conn is not None and not _is_alive(conn):
            await _discard(state, key, conn)
            conn = None
        if conn is None:
            conn = state["conns"][key] = await _connect_with_retry(ns, db)
    try:
        yield conn
    except _CONNECTION_ERRORS:
        await _discard(state, key, conn)
        raise
    except NotAllowedError as exc:
        # The SDK silently reopens a dropped socket without signing in again,
        # which surfaces as anonymous access; start over with a fresh login.
        if "anonymous" in str(exc).lower():
            await _discard(state, key, conn)
        raise


def _is_alive(conn: AsyncSurreal) -> bool:
    """Whether the websocket and its reader are still up (SDK internals, guarded)."""
    if getattr(conn, "socket", object()) is None:
        return False
    reader = getattr(conn, "recv_task", None)
    return reader is None or not reader.done()


async def _discard(state: dict, key: tuple, conn: AsyncSurreal) -> None:
    if state["conns"].get(key) is conn:
        del state["conns"][key]
    try:
        await conn.close()
    except Exception:  # noqa: BLE001 - already broken; nothing to release
        pass


async def close_shared_connections() -> None:
    """Close this event loop's shared connections (e.g. at server shutdown)."""
    state = _shared_connections.pop(asyncio.get_running_loop(), None)
    for conn in (state or {}).get("conns", {}).values():
        try:
            await conn.close()
        except Exception:  # noqa: BLE001 - best effort during shutdown
            pass


def check_api_key(provided: Optional[str]) -> bool:
    """Verify API key if auth is enabled. Returns True if valid or auth disabled."""
    if not API_KEY:
        return True  # auth disabled
    # Constant-time comparison so response timing doesn't leak the key.
    return hmac.compare_digest((provided or "").encode("utf-8"), API_KEY.encode("utf-8"))


# --- File/ref extraction: first-class metadata on handoffs ---

_FILE_EXT = (
    r"py|ts|tsx|js|jsx|rs|go|java|kt|cs|cpp|c|h|hpp|rb|php|sql|json|jsonc|"
    r"yaml|yml|toml|md|html|css|scss|sh|ps1|bat|tf|vue|svelte|ipynb|txt|ini|"
    r"cfg|lock|mod|sum|xml|proto|graphql|surql|env"
)
# A path must not be embedded in another word or URL path segment, and the
# extension must end the name (so "settings.json" is not cut to "settings.js").
# Second alternative: Windows absolute paths (C:\...\file.py) — the
# lookbehind in the first branch would reject them (segment preceded by \).
# "*" and "-" in the lookbehind keep glob fragments out ("*-generic.py" must
# not yield "-generic.py" or "generic.py").
_FILE_RE = re.compile(
    r"(?<![\w/\\*-])(?:[\w./\\-]+\.(?:" + _FILE_EXT + r"))(?![\w-])(?::\d+(?:-\d+)?)?"
    r"|(?<![A-Za-z])[A-Za-z]:[\\/][\w./\\-]*\.(?:" + _FILE_EXT + r")(?![\w-])(?::\d+(?:-\d+)?)?",
    re.I,
)
# Library names that look like files when mentioned without a path.
_NOT_FILES = {
    "alpine.js", "chart.js", "d3.js", "ember.js", "express.js", "nest.js", "next.js",
    "node.js", "nuxt.js", "react.js", "solid.js", "three.js", "vue.js",
}
# Match issue refs but not inside URLs - negative lookbehind for / or :
_REF_RE = re.compile(
    r"(?<![\w/:])(?:#\d+|(?:[A-Z][A-Z0-9]{1,9}-\d+)|(?:GH|PR)-?\d+)(?![\w-])"
)
# PREFIX-123 names that are standards, encodings or models rather than tickets.
_NOT_TICKET_PREFIXES = {
    "AES", "CP", "ECMA", "ES", "GPT", "HTTP", "IPV", "ISO", "MD", "RSA", "SHA", "SSL",
    "TLS", "UTF",
}
_URL_REF_RE = re.compile(r"https?://[^\s)]+/(?:issues|pull|merge_requests)/\d+")
_TRAIL = ".,;:!?)]}>\"'"


def extract_files_refs(*texts: str) -> tuple[list[str], list[str]]:
    """Extract file paths and issue/requirement refs from handoff text.

    Files: path-like tokens with a known code/doc extension, optional :line.
    Refs: #123, ABC-123 (Jira), GH-123/PR-123, and issue/PR/merge URLs.
    Returns (files, refs), deduped in first-mention order, capped at 50 each.
    """
    blob = "\n".join(t for t in texts if t)
    files, refs = [], []
    for m in _FILE_RE.finditer(blob):
        # Collapse JSON-escaped separators: C:\\repo\\a.py -> C:\repo\a.py
        f = re.sub(r"\\{2,}", r"\\", m.group(0).rstrip(_TRAIL))
        # A leading backslash on a relative path is a join artefact
        # (CLI_DIR + "\\scripts\\x.py"), not part of the file's name.
        f = f.lstrip("\\")
        if not re.search(r"[\\/]", f) and f.lower() in _NOT_FILES:
            continue
        if f not in files and _FILE_RE.fullmatch(f):
            files.append(f)
    # A bare name is replaced by a fuller path to it mentioned anywhere:
    # "hook.py" adds nothing next to "adapters/codex/hook.py", and
    # file_matches still finds the handoff by either form. The fuller path
    # takes the bare name's (earlier) slot so the 50 cap cannot drop it.
    merged = []
    for f in files:
        if not re.search(r"[\\/]", f):
            f = next((g for g in files if g != f and file_matches(g, f)), f)
        if f not in merged:
            merged.append(f)
    files = merged
    for m in _REF_RE.finditer(blob):
        r = m.group(0)
        if r.partition("-")[0] in _NOT_TICKET_PREFIXES:
            continue
        if r not in refs:
            refs.append(r)
    for m in _URL_REF_RE.finditer(blob):
        u = m.group(0).rstrip(_TRAIL)
        if u not in refs:
            refs.append(u)
    return files[:50], refs[:50]


# --- Context assembly helpers (new) ---

try:
    import tiktoken
except ModuleNotFoundError as exc:
    if exc.name != "tiktoken":
        raise
    tiktoken = None

if tiktoken is not None:
    # Errors from a broken install or unavailable encoding should surface;
    # only the optional package being absent uses the estimate fallback.
    # The encoding loads on first use, not at import: it may need a download.
    _enc = None

    def _count_tokens(text: str) -> int:
        global _enc
        if _enc is None:
            # tiktoken also defaults to a temp folder that is cleared at boot,
            # which would mean a download (or, offline, a failure) every restart.
            if not (os.environ.get("TIKTOKEN_CACHE_DIR") or os.environ.get("DATA_GYM_CACHE_DIR")):
                os.environ["TIKTOKEN_CACHE_DIR"] = str(embedding_cache_dir() / "tiktoken")
            _enc = tiktoken.get_encoding("cl100k_base")
        return len(_enc.encode(text))
else:
    # tiktoken is optional; use a rough estimate when it is not installed.
    def _count_tokens(text: str) -> int:
        return max(1, len(text) // 4)


def _estimate_tokens(text: str) -> int:
    """Token count using tiktoken if available, else rough estimate."""
    return _count_tokens(text)


def _truncate_to_tokens(text: str, max_tokens: int, *, keep: str = "end") -> str:
    """Truncate text to roughly max_tokens, keeping its end (default) or its start."""
    if _estimate_tokens(text) <= max_tokens:
        return text

    def piece(n: int) -> str:
        return text[-n:] if keep == "end" else text[:n]

    # Binary search for the truncation point
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _estimate_tokens(piece(mid)) <= max_tokens:
            lo = mid
        else:
            hi = mid - 1
    if lo == 0:
        return "[truncated]"
    if keep == "end":
        return "...[truncated]...\n" + piece(lo)
    return piece(lo) + "\n...[truncated]..."


def _fmt_decisions(decisions) -> str:
    return "\n".join(
        f"- {d.get('text', '')}: {d.get('rationale', '')}"
        for d in (decisions or [])
    )


def _fmt_steps(steps) -> str:
    return "\n".join(f"- {s}" for s in (steps or []))


def _latest_handoff_section(latest: dict, budget: int) -> str:
    """Markdown for the latest handoff, within roughly budget tokens.

    The summary, decisions, next steps, files and refs come first and are cut
    only if they alone exceed the budget; the raw content gets what is left.
    Auto-captured handoffs store summary + separator + transcript, so only the
    transcript's most recent part is kept; other raw content keeps its start.
    """
    raw = latest.get("raw_content") or ""
    summary_part, separator, transcript = raw.partition(HANDOFF_CONTENT_SEPARATOR)
    summary = (latest.get("summary") or (summary_part if separator else "")).strip()
    lines = [
        f"# Latest Handoff ({latest['id']})",
        f"## Task: {latest['task_slug']} | Branch: {latest.get('git_branch') or 'unknown'}"
        f" | Status: {latest['status']}",
    ]
    if summary:
        lines += ["## Summary", summary]
    lines += [
        "## Decisions", _fmt_decisions(latest.get("decisions", [])),
        "## Next Steps", _fmt_steps(latest.get("next_steps", [])),
    ]
    if latest.get("files"):
        lines += ["## Files", "\n".join(f"- {f}" for f in latest["files"])]
    if latest.get("refs"):
        lines += ["## Refs", "\n".join(f"- {r}" for r in latest["refs"])]
    content = _truncate_to_tokens("\n".join(lines), budget, keep="start")

    if separator:
        title, body, keep = "## Recent Transcript", transcript.strip(), "end"
    else:
        title, body, keep = "## Raw Content", raw.strip(), "start"
    room = budget - _estimate_tokens(content) - _estimate_tokens(title) - 2
    if body and room >= 50:
        content += f"\n{title}\n" + _truncate_to_tokens(body, room, keep=keep)
    return content


def _ledger_section(rows: list[dict], budget: int) -> str:
    """Markdown for settled ledger entries (newest first), or "" when there are none."""
    def lines(kind: str) -> list[str]:
        return [f"- {r['text']}" + (f" -- {r['rationale']}" if r.get("rationale") else "")
                for r in rows if r.get("kind") == kind and r.get("text")][:15]

    decisions, dead_ends = lines("decision"), lines("dead_end")
    if not (decisions or dead_ends):
        return ""
    parts = ["# Decision Ledger"]
    if decisions:
        parts += ["## Settled decisions (don't relitigate)", *decisions]
    if dead_ends:
        parts += ["## Dead ends and pitfalls (don't retry)", *dead_ends]
    return _truncate_to_tokens("\n".join(parts), budget, keep="start")


async def assemble_context(
    task_slug: str,
    max_tokens: int = 8000,
    include_lineage: bool = True,
    include_semantic: bool = True,
    semantic_query: Optional[str] = None,
    include_ledger: bool = True,
) -> dict:
    """
    Assemble a prioritized context package for a task within a token budget.
    
    Priority order (highest first):
    1. Latest handoff (decisions, next_steps, raw_content)
    2. Decision ledger (settled decisions and dead ends for the task)
    3. Lineage chain (predecessor handoffs)
    4. Semantic search results for semantic_query (or latest next_steps as query)
    5. Related handoffs from same project (same git_branch)

    Each section is truncated to fit within max_tokens.
    """
    task_slug = normalize_task_slug(task_slug)
    async with _db() as db:
        # 1. Get latest handoff
        latest_result = await db.query(
            "SELECT * FROM handoff WHERE task_slug = $slug "
            "ORDER BY timestamp DESC LIMIT 1;",
            {"slug": task_slug},
        )
        latest_rows = latest_result[0] if latest_result else []
        if not latest_rows:
            return {"task_slug": task_slug, "sections": [], "total_tokens": 0}
        
        latest = latest_rows[0]
        
        # Build sections with token budgets
        sections = []
        remaining = max_tokens
        
        # Section 1: Latest handoff (highest priority, gets ~40% of budget)
        latest_budget = int(max_tokens * 0.4)
        latest_truncated = _latest_handoff_section(latest, latest_budget)
        sections.append({
            "name": "latest_handoff",
            "priority": 1,
            "tokens": _estimate_tokens(latest_truncated),
            "content": latest_truncated,
        })
        remaining -= sections[-1]["tokens"]

        # Section 2: Decision ledger (what was settled, what not to retry)
        if include_ledger and remaining > 500:
            ledger_budget = min(int(max_tokens * 0.2), remaining - 500)
            try:
                ledger_result = await db.query(
                    "SELECT kind, text, rationale, updated_at FROM decision "
                    "WHERE task_slug = $slug AND status = 'settled' "
                    "ORDER BY updated_at DESC LIMIT 40;",
                    {"slug": task_slug},
                )
            except NotFoundError:
                # Hooks don't run migrations: until the MCP server applies 0005
                # the table is missing, which must not cost the rest of the context.
                ledger_result = []
            ledger_content = _ledger_section(ledger_result[0] if ledger_result else [], ledger_budget)
            if ledger_content:
                sections.append({
                    "name": "decision_ledger",
                    "priority": 2,
                    "tokens": _estimate_tokens(ledger_content),
                    "content": ledger_content,
                })
                remaining -= sections[-1]["tokens"]

        # Section 3: Lineage (if requested and budget allows)
        if include_lineage and remaining > 500:
            lineage_budget = min(int(max_tokens * 0.3), remaining - 500)
            backward = await db.query(
                "SELECT * FROM type::record($id)->continues_from->handoff;",
                {"id": latest["id"]},
            )
            lineage_rows = backward[0] if backward else []
            if lineage_rows:
                lineage_content = "# Lineage (Predecessor Handoffs)\n"
                for h in lineage_rows:
                    lineage_content += f"\n## {h['id']} ({h['task_slug']})\n"
                    lineage_content += f"Decisions:\n{_fmt_decisions(h.get('decisions', []))}\n"
                    lineage_content += f"Next Steps:\n{_fmt_steps(h.get('next_steps', []))}\n"
                    lineage_content += f"Content: {h.get('raw_content', '')[:500]}...\n"
                lineage_truncated = _truncate_to_tokens(lineage_content, lineage_budget)
                sections.append({
                    "name": "lineage",
                    "priority": 3,
                    "tokens": _estimate_tokens(lineage_truncated),
                    "content": lineage_truncated,
                })
                remaining -= sections[-1]["tokens"]
        
        # Section 4: Related context via hybrid search (BM25 + vector, RRF-fused)
        if include_semantic and remaining > 500:
            semantic_budget = min(int(max_tokens * 0.2), remaining - 500)
            # Better fallback: use summary or raw_content excerpt instead of just task_slug
            fallback_query = (
                semantic_query 
                or " ".join(latest.get("next_steps", [])[:3]) 
                or latest.get("summary", "")[:200]
                or latest.get("raw_content", "")[:200]
                or task_slug
            )
            semantic_rows = await hybrid_search_handoffs(fallback_query, task_slug=task_slug, limit=5)
            if semantic_rows:
                semantic_content = f"# Related Context (hybrid search: '{fallback_query}')\n"
                for h in semantic_rows:
                    if h["id"] == latest["id"]:
                        continue  # skip self
                    semantic_content += f"\n## {h['id']} (relevance: {h.get('rrf_score', 0):.2f})\n"
                    semantic_content += h.get("raw_content", "")[:300] + "...\n"
                semantic_truncated = _truncate_to_tokens(semantic_content, semantic_budget)
                sections.append({
                    "name": "semantic_related",
                    "priority": 4,
                    "tokens": _estimate_tokens(semantic_truncated),
                    "content": semantic_truncated,
                })
                remaining -= sections[-1]["tokens"]
        
        # Section 5: Same-branch handoffs (if budget allows and branch known)
        if remaining > 500 and latest.get("git_branch"):
            branch_budget = min(int(max_tokens * 0.1), remaining - 500)
            branch_result = await db.query(
                "SELECT * FROM handoff WHERE git_branch = $branch AND task_slug != $slug "
                "ORDER BY timestamp DESC LIMIT 3;",
                {"branch": latest["git_branch"], "slug": task_slug},
            )
            branch_rows = branch_result[0] if branch_result else []
            if branch_rows:
                branch_content = f"# Other Tasks on Branch '{latest['git_branch']}'\n"
                for h in branch_rows:
                    branch_content += f"\n## {h['id']} ({h['task_slug']})\n"
                    branch_content += f"Decisions:\n{_fmt_decisions(h.get('decisions', []))}\n"
                    branch_content += f"Next Steps:\n{_fmt_steps(h.get('next_steps', []))}\n"
                branch_truncated = _truncate_to_tokens(branch_content, branch_budget)
                sections.append({
                    "name": "same_branch",
                    "priority": 5,
                    "tokens": _estimate_tokens(branch_truncated),
                    "content": branch_truncated,
                })
        
        total_tokens = sum(s["tokens"] for s in sections)
        return {
            "task_slug": task_slug,
            "latest_handoff_id": str(latest["id"]),
            "sections": sections,
            "total_tokens": total_tokens,
            "max_tokens": max_tokens,
        }


async def get_current_context(task_slug: str) -> Optional[dict]:
    """
    Get the minimal current context for a task: latest handoff + immediate lineage.
    Lightweight version of assemble_context for quick access.
    """
    return await assemble_context(task_slug, max_tokens=4000, include_lineage=True, include_semantic=False)


# --- Existing functions ---


async def create_handoff(
    task_slug: str,
    git_branch: Optional[str] = None,
    decisions: Optional[list[dict]] = None,
    next_steps: Optional[list[str]] = None,
    raw_content: str = "",
    token_count: int = 0,
    continues_from_id: Optional[str] = None,
    summary: str = "",
    *,
    platform_session_id: Optional[str] = None,
    compacted: bool = False,
) -> dict:
    """Create a new handoff, optionally chained to a predecessor by id.

    platform_session_id: the originating platform's native session id
    (e.g. Claude Code's session_id), stored purely as metadata for
    debugging/traceability. It is NOT a linking key -- task_slug is the
    only thing that links handoffs across platforms.

    compacted: the content is a distilled summary (e.g. the client's own
    compaction summary) rather than a captured transcript.

    Duplicate guard: hooks (PreCompact + SessionEnd) can fire twice with
    identical content. A handoff with the same task_slug AND the same
    normalized content (content_hash) stored within the last 60 seconds
    is treated as a duplicate and the existing record is returned.
    platform_session_id alone is never a duplicate signal.
    """
    task_slug = normalize_task_slug(task_slug)
    decisions = decisions or []
    next_steps = next_steps or []
    async with _db() as db:
        content_hash = _content_hash(raw_content)
        dup = await db.query(
            "SELECT * FROM handoff WHERE task_slug = $slug AND content_hash = $hash "
            "AND timestamp > time::now() - 60s ORDER BY timestamp DESC LIMIT 1;",
            {"slug": task_slug, "hash": content_hash},
        )
        rows = dup[0] if dup else []
        if rows:
            return rows[0]

        files, refs = extract_files_refs(
            raw_content, summary,
            " ".join(d.get("text", "") for d in decisions),
            " ".join(next_steps),
        )
        data = {
            "task_slug": task_slug,
            "git_branch": git_branch,
            "status": "open",
            "version": 1,
            "decisions": decisions,
            "next_steps": next_steps,
            "raw_content": raw_content,
            "summary": summary,
            "platform_session_id": platform_session_id,
            "token_count": token_count,
            "files": files,
            "refs": refs,
            "content_hash": content_hash,
            "compacted": compacted,
            "embedding": await _embed_async(raw_content),
            # timestamp omitted: schema default time::now() sets it
        }

        if continues_from_id:
            # Validate the predecessor up front: RELATE to a missing record
            # silently creates a dangling edge instead of failing.
            prev = _to_record_id(continues_from_id)
            exists = await db.query(
                "SELECT VALUE count() FROM type::record($prev) GROUP ALL;",
                {"prev": prev},
            )
            if not exists or not exists[0] or not exists[0][0]:
                raise ValueError(f"continues_from_id not found: {continues_from_id}")
            # Create the handoff and its lineage edge atomically: if any
            # statement fails the transaction rolls back, so no orphan
            # handoff is left behind.
            result = await db.query(
                "BEGIN TRANSACTION; "
                "LET $new = CREATE handoff CONTENT $data; "
                "LET $new_id = $new[0].id; "
                "RELATE $new_id->continues_from->$prev; "
                "COMMIT TRANSACTION; "
                "SELECT * FROM $new_id;",
                {"data": data, "prev": prev},
            )
            rows = result[-1] if result else []
            if not rows:
                raise RuntimeError("handoff created but lineage could not be confirmed")
            return rows[0]

        created = await db.create("handoff", data)
        return created[0] if isinstance(created, list) else created


async def get_latest_handoff(task_slug: str) -> Optional[dict]:
    """Fetch the most recent handoff for a task, without side effects."""
    task_slug = normalize_task_slug(task_slug)
    async with _db() as db:
        result = await db.query(
            "SELECT * FROM handoff WHERE task_slug = $slug "
            "ORDER BY timestamp DESC LIMIT 1;",
            {"slug": task_slug},
        )
        rows = result[0] if result else []
        return rows[0] if rows else None


async def resume_handoff(task_slug: str) -> Optional[dict]:
    """Fetch the most recent handoff for a task and mark it resumed."""
    latest = await get_latest_handoff(task_slug)
    if not latest:
        return None
    async with _db() as db:
        return await db.update(latest["id"]).merge({"status": "resumed"})


async def search_handoffs(
    query: str, task_slug: Optional[str] = None, limit: int = 5
) -> list[dict]:
    """Full-text (BM25) search across handoff content."""
    task_slug = normalize_task_slug(task_slug)
    async with _db() as db:
        if task_slug:
            sql = (
                "SELECT id, task_slug, raw_content, files, refs, timestamp, "
                "search::score(1) AS relevance FROM handoff "
                "WHERE task_slug = $slug AND raw_content @1@ $q "
                "ORDER BY relevance DESC LIMIT $limit;"
            )
            params = {"slug": task_slug, "q": query, "limit": limit}
        else:
            sql = (
                "SELECT id, task_slug, raw_content, files, refs, timestamp, "
                "search::score(1) AS relevance FROM handoff "
                "WHERE raw_content @1@ $q "
                "ORDER BY relevance DESC LIMIT $limit;"
            )
            params = {"q": query, "limit": limit}

        result = await db.query(sql, params)
        return result[0] if result else []


async def semantic_search_handoffs(
    query: str, task_slug: Optional[str] = None, limit: int = 5
) -> list[dict]:
    """Semantic (vector) search across handoff content, using the HNSW index."""
    task_slug = normalize_task_slug(task_slug)
    vector = await _embed_async(query)
    async with _db() as db:
        # Clamp limit to reasonable range for KNN literal
        k = max(1, min(int(limit), 100))
        if task_slug:
            sql = (
                "SELECT id, task_slug, raw_content, files, refs, timestamp, "
                "(1 - vector::distance::knn()) AS relevance FROM handoff "
                f"WHERE task_slug = $slug AND embedding <|{k}, 40|> $vector "
                "ORDER BY relevance DESC;"
            )
            params = {"slug": task_slug, "vector": vector}
        else:
            sql = (
                "SELECT id, task_slug, raw_content, files, refs, timestamp, "
                "(1 - vector::distance::knn()) AS relevance FROM handoff "
                f"WHERE embedding <|{k}, 40|> $vector "
                "ORDER BY relevance DESC;"
            )
            params = {"vector": vector}

        result = await db.query(sql, params)
        return result[0] if result else []


async def hybrid_search_handoffs(
    query: str, task_slug: Optional[str] = None, limit: int = 5
) -> list[dict]:
    """Hybrid search: BM25 full-text + vector semantic, fused with reciprocal rank fusion (search::rrf)."""
    task_slug = normalize_task_slug(task_slug)
    vector = await _embed_async(query)
    async with _db() as db:
        pool = max(limit * 4, 10)  # candidate pool per leg; rrf re-ranks
        k = int(pool)  # <|K, EF|> requires a literal integer, not a param
        # Clamp limit to reasonable range
        limit = max(1, min(int(limit), 100))
        if task_slug:
            sql = (
                "LET $vs = SELECT id, task_slug, raw_content, files, refs, timestamp, "
                "vector::distance::knn() AS distance FROM handoff "
                f"WHERE task_slug = $slug AND embedding <|{k}, 40|> $vector; "
                "LET $ft = SELECT id, task_slug, raw_content, files, refs, timestamp, "
                "search::score(1) AS score FROM handoff "
                "WHERE task_slug = $slug AND raw_content @1@ $q "
                "ORDER BY score DESC LIMIT $pool; "
                f"search::rrf([$vs, $ft], 60, {limit});"
            )
            params = {"slug": task_slug, "vector": vector, "q": query, "pool": pool}
        else:
            sql = (
                "LET $vs = SELECT id, task_slug, raw_content, files, refs, timestamp, "
                "vector::distance::knn() AS distance FROM handoff "
                f"WHERE embedding <|{k}, 40|> $vector; "
                "LET $ft = SELECT id, task_slug, raw_content, files, refs, timestamp, "
                "search::score(1) AS score FROM handoff "
                "WHERE raw_content @1@ $q "
                "ORDER BY score DESC LIMIT $pool; "
                f"search::rrf([$vs, $ft], 60, {limit});"
            )
            params = {"vector": vector, "q": query, "pool": pool}

        result = await db.query(sql, params)
        # SurrealDB 3.x returns fused array as last statement result; handle empty/malformed
        if not result:
            return []
        fused = result[-1]
        if not isinstance(fused, list):
            return []
        return fused[:limit]


async def find_handoffs_by_file(path: str, limit: int = 10) -> list[dict]:
    """Find handoffs referencing a file path: exact match or path suffix
    (e.g. 'auth.py' matches 'src/auth.py'). Answers 'which handoffs touched
    this file'."""
    name = file_basename(path)
    if not name:
        return []
    async with _db() as db:
        # The substring test narrows the candidates; file_matches decides.
        result = await db.query(
            "SELECT id, task_slug, git_branch, timestamp, files, refs FROM handoff "
            "WHERE files != NONE AND string::contains(array::join(files, ' '), $name) "
            "ORDER BY timestamp DESC;",
            {"name": name},
        )
    rows = result[0] if result else []
    matches = [r for r in rows if any(file_matches(f, path) for f in r.get("files") or [])]
    return matches[:max(0, limit)]


async def get_handoff_lineage(handoff_id: str) -> dict:
    """Walk the handoff chain: what this handoff continues from, and what continued from it."""
    async with _db() as db:
        backward = await db.query(
            "SELECT * FROM type::record($id)->continues_from->handoff;",
            {"id": handoff_id},
        )
        forward = await db.query(
            "SELECT * FROM type::record($id)<-continues_from<-handoff;",
            {"id": handoff_id},
        )
        return {
            "handoff_id": handoff_id,
            "continues_from": backward[0] if backward else [],
            "continued_by": forward[0] if forward else [],
        }


async def append_next_step(handoff_id: str, step: str) -> dict:
    """Append a next step to an existing handoff without overwriting the array."""
    async with _db() as db:
        result = await db.query(
            "UPDATE type::record($id) SET next_steps += $step RETURN AFTER;",
            {"id": handoff_id, "step": step},
        )
        return result[0][0]


async def close_handoff(handoff_id: str) -> dict:
    """Mark a handoff as closed."""
    async with _db() as db:
        result = await db.query(
            "UPDATE type::record($id) MERGE $data RETURN AFTER;",
            {"id": handoff_id, "data": {"status": "closed"}},
        )
        rows = result[0] if result else []
        if not rows:
            raise ValueError(f"Handoff not found: {handoff_id}")
        return rows[0]


# --- Decision ledger ---

DECISION_KINDS = ("decision", "dead_end")


def _decision_key(task_slug: str, kind: str, text: str) -> tuple[str, str]:
    """(record key, text hash) for a ledger entry: one record per task, kind and statement."""
    text_hash = hashlib.sha256(" ".join(text.lower().split()).encode("utf-8")).hexdigest()
    key = hashlib.sha256(f"{task_slug}\n{kind}\n{text_hash}".encode("utf-8")).hexdigest()[:40]
    return key, text_hash


def _table_record(record_id: str, table: str) -> RecordID:
    rid = _to_record_id(record_id)
    if rid.table_name != table or not str(rid.id):
        raise ValueError(f"expected a {table} id like '{table}:abc', got {record_id!r}")
    return rid


async def record_decision(
    task_slug: str,
    text: str,
    rationale: str = "",
    *,
    kind: str = "decision",
    files: Optional[list[str]] = None,
    source_handoff_id: Optional[str] = None,
    supersedes_id: Optional[str] = None,
) -> dict:
    """Add a decision or dead end to the task's ledger; recording the same statement again updates it.

    kind: "decision" (a settled choice) or "dead_end" (an approach that failed,
    or a pitfall, so it isn't retried). supersedes_id marks an earlier ledger
    entry superseded by this one. Files are taken from the text if not given.
    """
    task_slug = normalize_task_slug(task_slug)
    if kind not in DECISION_KINDS:
        raise ValueError(f"kind must be one of {DECISION_KINDS}, not {kind!r}")
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("decision text is empty")
    rationale = " ".join((rationale or "").split())
    if files is None:
        files, _ = extract_files_refs(text, rationale)
    key, text_hash = _decision_key(task_slug, kind, text)
    params: dict = {"key": key, "slug": task_slug, "kind": kind, "text": text,
                    "hash": text_hash, "files": files}
    assignments = [
        "task_slug = $slug", "kind = $kind", "text = $text", "text_hash = $hash",
        "files = array::union(files ?? [], $files)", "status = status ?? 'settled'",
        "updated_at = time::now()",
    ]
    if rationale:
        assignments.append("rationale = $rationale")
        params["rationale"] = rationale
    if source_handoff_id:
        assignments.append("source = $source")
        params["source"] = _table_record(source_handoff_id, "handoff")

    async with _db() as db:
        old = None
        if supersedes_id:
            old = _table_record(supersedes_id, "decision")
            if str(old.id) == key:
                raise ValueError("a decision cannot supersede itself")
            found = await db.query("SELECT id FROM $old;", {"old": old})
            if not found or not found[0]:
                raise ValueError(f"decision not found: {supersedes_id}")
        result = await db.query(
            f"UPSERT type::record('decision', $key) SET {', '.join(assignments)} RETURN AFTER;",
            params,
        )
        record = result[0][0]
        if old is not None:
            await db.query(
                "UPDATE $old SET status = 'superseded', superseded_by = $new, "
                "updated_at = time::now();",
                {"old": old, "new": record["id"]},
            )
        return record


async def list_decisions(
    task_slug: str,
    *,
    kind: Optional[str] = None,
    file: Optional[str] = None,
    include_superseded: bool = False,
    limit: int = 50,
) -> list[dict]:
    """Ledger entries for a task, newest first; file narrows to entries about that file."""
    task_slug = normalize_task_slug(task_slug)
    if kind is not None and kind not in DECISION_KINDS:
        raise ValueError(f"kind must be one of {DECISION_KINDS}, not {kind!r}")
    limit = max(1, min(int(limit), 200))
    where, params = ["task_slug = $slug"], {"slug": task_slug, "limit": limit}
    if kind:
        where.append("kind = $kind")
        params["kind"] = kind
    if not include_superseded:
        where.append("status = 'settled'")
    # With a file filter the path rule runs here, so fetch before limiting.
    sql = f"SELECT * FROM decision WHERE {' AND '.join(where)} ORDER BY updated_at DESC"
    async with _db() as db:
        result = await db.query(sql + ("" if file else " LIMIT $limit") + ";", params)
    rows = result[0] if result else []
    if file:
        rows = [r for r in rows if any(file_matches(f, file) for f in r.get("files") or [])]
    return rows[:limit]


# --- Window management (new) ---

async def summarize_for_window(
    task_slug: str,
    target_tokens: int = 4000,
    max_raw_chars: int = 2000,
) -> dict:
    """
    Auto-summarize the task's context to fit within target_tokens.
    Creates a new handoff with compressed content if needed.
    
    Strategy:
    1. Get FULL context (no truncation)
    2. If already under budget, return as-is
    3. Otherwise, extract key info and create compressed handoff
    4. Return the compressed context
    """
    task_slug = normalize_task_slug(task_slug)
    # Get full context without budget truncation
    ctx = await assemble_context(task_slug, max_tokens=32000)
    if ctx["total_tokens"] <= target_tokens:
        return {"action": "none", "context": ctx, "reason": "already within budget"}
    
    # Extract key info for compression
    async with _db() as db:
        latest_result = await db.query(
            "SELECT * FROM handoff WHERE task_slug = $slug ORDER BY timestamp DESC LIMIT 1;",
            {"slug": task_slug},
        )
    latest_rows = latest_result[0] if latest_result else []
    if not latest_rows:
        return {"action": "none", "context": ctx, "reason": "no handoffs"}
    latest = latest_rows[0]
    
    # Build compressed content
    compressed = f"""# Compressed Context for {task_slug}
## Key Decisions
{_fmt_decisions(latest.get('decisions', []))}
## Active Next Steps
{_fmt_steps(latest.get('next_steps', []))}
## Summary
{latest.get('raw_content', '')[:max_raw_chars]}...
## Full Lineage: {len(await get_lineage_ids(latest['id']))} predecessor(s)
"""
    
    # Create new handoff with compressed content
    async with _db() as db:
        files, refs = extract_files_refs(compressed)
        created = await db.create("handoff", {
            "task_slug": task_slug,
            "git_branch": latest.get("git_branch"),
            "status": "open",
            "decisions": latest.get("decisions", []),
            "next_steps": latest.get("next_steps", []),
            "raw_content": compressed,
            "token_count": _estimate_tokens(compressed),
            "files": files,
            "refs": refs,
            "content_hash": _content_hash(compressed),
            "embedding": await _embed_async(compressed),
        })
        record = created[0] if isinstance(created, list) else created
        return {
            "action": "compressed",
            "new_handoff_id": str(record["id"]),
            "old_tokens": ctx["total_tokens"],
            "new_tokens": _estimate_tokens(compressed),
            "context": await assemble_context(task_slug, max_tokens=target_tokens),
        }


async def get_lineage_ids(handoff_id: str, _seen: Optional[set[str]] = None) -> list:
    """Get all predecessor handoff IDs in the chain."""
    seen = _seen if _seen is not None else set()
    current_id = str(handoff_id)
    if current_id in seen:
        return []
    seen.add(current_id)
    async with _db() as db:
        result = await db.query(
            "SELECT * FROM type::record($id)->continues_from->handoff;",
            {"id": handoff_id},
        )
        rows = result[0] if result else []
        ids = []
        # Recursively get deeper lineage while avoiding cyclic/repeated records.
        for r in rows:
            predecessor_id = str(r["id"])
            if predecessor_id in seen:
                continue
            ids.append(predecessor_id)
            ids.extend(await get_lineage_ids(predecessor_id, seen))
        return ids


async def get_token_budget_report(task_slug: str) -> dict:
    """
    Report on token usage for a task's context.
    Useful for monitoring and debugging window pressure.
    """
    task_slug = normalize_task_slug(task_slug)
    ctx = await assemble_context(task_slug, max_tokens=32000)
    async with _db() as db:
        latest_result = await db.query(
            "SELECT * FROM handoff WHERE task_slug = $slug ORDER BY timestamp DESC LIMIT 1;",
            {"slug": task_slug},
        )
    latest_rows = latest_result[0] if latest_result else []
    
    return {
        "task_slug": task_slug,
        "latest_handoff": str(latest_rows[0]["id"]) if latest_rows else None,
        "current_context_tokens": ctx["total_tokens"],
        "sections": [
            {"name": s["name"], "tokens": s["tokens"], "priority": s["priority"]}
            for s in ctx["sections"]
        ],
        "recommendations": _budget_recommendations(ctx["total_tokens"]),
    }


def _budget_recommendations(total_tokens: int) -> list[str]:
    """Generate recommendations based on token usage."""
    recs = []
    if total_tokens > 24000:
        recs.append("CRITICAL: Context exceeds typical 24k window; run summarize_for_window")
    elif total_tokens > 16000:
        recs.append("WARNING: Context >16k; consider compression before next model call")
    elif total_tokens > 8000:
        recs.append("NOTICE: Context >8k; monitor for window pressure")
    else:
        recs.append("OK: Context fits comfortably in standard windows")
    return recs
