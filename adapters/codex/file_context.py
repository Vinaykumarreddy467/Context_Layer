"""Claude Code PreToolUse hook: before an agent edits a file, show what the ledger says about it.

Settled decisions and dead ends whose text names the file are added to the
agent's context next to the edit (hookSpecificOutput.additionalContext), so
memory arrives where the work happens instead of only at session start.

It runs on every Edit/Write, so it stays light: standard library only (the
context_layer modules it needs are loaded by path, skipping the package's
heavy imports, and it runs under `python -S`), one HTTP query to SurrealDB
per session (cached in a temp state file with the files already reported),
and each file is reported at most once per session. Any failure is silent;
the edit always proceeds.
"""

import base64
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
MAX_ENTRIES = 8
STATE_DIR = Path(tempfile.gettempdir()) / "context-layer-file-context"


def _load(name: str):
    """A standard-library-only context_layer module, loaded by path."""
    spec = importlib.util.spec_from_file_location(
        f"_context_layer_{name}", ROOT / "context_layer" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _query(sql: str, variables: dict, timeout: float = 2.0) -> list:
    """Run one statement over SurrealDB's HTTP /sql endpoint (variables go in the URL)."""
    import http.client  # only when a lookup is needed; urllib.request costs twice as much
    import urllib.parse

    endpoint = urllib.parse.urlsplit(os.environ.get("SURREAL_URL", "ws://127.0.0.1:8010"))
    secure = endpoint.scheme in {"wss", "https"}
    ns = os.environ.get("CONTEXT_LAYER_TENANT_PREFIX", "") + os.environ.get("SURREAL_NS", "dev")
    db = os.environ.get("SURREAL_DB", "context_layer")
    credentials = f"{os.environ.get('SURREAL_USER', 'root')}:{os.environ.get('SURREAL_PASS', '')}"
    headers = {
        "Accept": "application/json", "Content-Type": "text/plain",
        "surreal-ns": ns, "surreal-db": db,
        "Authorization": "Basic " + base64.b64encode(credentials.encode()).decode(),
    }
    # Non-root users must say where they are defined (see SURREAL_AUTH_LEVEL).
    level = os.environ.get("SURREAL_AUTH_LEVEL", "root").strip().lower()
    if level in {"namespace", "database"}:
        headers["surreal-auth-ns"] = ns
    if level == "database":
        headers["surreal-auth-db"] = db
    connection_class = http.client.HTTPSConnection if secure else http.client.HTTPConnection
    connection = connection_class(endpoint.netloc, timeout=timeout)
    try:
        connection.request("POST", "/sql?" + urllib.parse.urlencode(variables),
                           body=sql.encode(), headers=headers)
        response = connection.getresponse()
        body = response.read()
    finally:
        connection.close()
    if response.status != 200:
        raise RuntimeError(f"SurrealDB HTTP {response.status}")
    statement = json.loads(body)[0]
    if statement.get("status") != "OK":
        raise RuntimeError(statement.get("result"))
    return statement.get("result") or []


def _ledger_entries(task_slug: str) -> list:
    """The task's settled ledger entries that name files (newest first)."""
    return _query(
        "SELECT kind, text, rationale, files, updated_at FROM decision "
        "WHERE task_slug = $slug AND status = 'settled' AND array::len(files) > 0 "
        "ORDER BY updated_at DESC LIMIT 300;",
        {"slug": task_slug},
    )


def _session_state(session_id: str | None, task_slug: str) -> tuple[dict, Path | None]:
    """This session's state: the ledger entries (queried once per session) and files seen."""
    if not session_id:
        return {"entries": _ledger_entries(task_slug), "seen": []}, None
    STATE_DIR.mkdir(exist_ok=True)
    state_file = STATE_DIR / (re.sub(r"[^A-Za-z0-9_-]", "_", session_id) + ".json")
    if state_file.exists():
        return json.loads(state_file.read_text(encoding="utf-8")), state_file
    for old in STATE_DIR.glob("*.json"):  # forget sessions older than two days
        if time.time() - old.stat().st_mtime > 2 * 86400:
            old.unlink(missing_ok=True)
    return {"entries": _ledger_entries(task_slug), "seen": []}, state_file


def _project_path(file_path: str, cwd: str) -> str:
    """file_path relative to the project when it is inside it, else as given."""
    try:
        relative = os.path.relpath(file_path, cwd) if os.path.isabs(file_path) else file_path
    except ValueError:  # another drive on Windows
        return file_path
    return file_path if relative.startswith("..") else relative.replace("\\", "/")


def file_notes(payload: dict) -> str | None:
    """The additionalContext for an edit, or None when there is nothing to say."""
    if payload.get("tool_name") not in EDIT_TOOLS:
        return None
    tool_input = payload.get("tool_input") or {}
    file_path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not file_path:
        return None
    cwd = payload.get("cwd") or os.getcwd()
    try:
        task_slug = _load("project_identity").resolve_task_slug(cwd)
    except RuntimeError:
        return None  # not a Context Layer project
    path = _project_path(file_path, cwd)
    state, state_file = _session_state(payload.get("session_id"), task_slug)
    if path in state["seen"]:
        return None  # each file is reported once per session
    state["seen"].append(path)
    if state_file is not None:
        state_file.write_text(json.dumps(state, default=str), encoding="utf-8")

    paths = _load("paths")
    # Either side may be the longer path: "auth.py" in a note is about src/auth.py.
    matches = [r for r in state["entries"]
               if any(paths.file_matches(f, path) or paths.file_matches(path, f)
                      for f in r.get("files") or [])][:MAX_ENTRIES]
    if not matches:
        return None
    lines = [f"Context Layer notes on {path} from earlier sessions:"]
    for row in matches:
        label = "Decision" if row.get("kind") == "decision" else "Dead end"
        why = f" -- {row['rationale']}" if row.get("rationale") else ""
        lines.append(f"- {label}: {row.get('text', '')}{why}")
    return "\n".join(lines)


def main() -> int:
    payload = json.load(sys.stdin)
    _load("env").load_local_env(ROOT / ".env")
    notes = file_notes(payload)
    if notes:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "additionalContext": notes}}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # never block an edit
        print(f"context-layer file notes skipped: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(0)
