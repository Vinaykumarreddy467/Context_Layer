"""adapters/codex/file_context.py: ledger notes added right before a file is edited."""
import importlib.util
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "adapters" / "codex" / "file_context.py"

ENTRIES = [
    {"kind": "dead_end", "text": "Calling refresh() in src/auth.py deadlocks", "rationale": "",
     "files": ["src/auth.py"]},
    {"kind": "decision", "text": "Keep auth.py stateless", "rationale": "scales out",
     "files": ["auth.py"]},
    {"kind": "decision", "text": "lib/oauth.py uses PKCE", "rationale": "", "files": ["lib/oauth.py"]},
]


@pytest.fixture
def hook(monkeypatch, tmp_path):
    """The hook module with its database query and state folder redirected."""
    spec = importlib.util.spec_from_file_location("file_context", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.queries = []

    def fake_query(sql, variables, timeout=2.0):
        module.queries.append(variables)
        return ENTRIES

    monkeypatch.setattr(module, "_query", fake_query)
    monkeypatch.setattr(module, "STATE_DIR", tmp_path / "state")
    monkeypatch.setenv("CONTEXT_LAYER_TASK_SLUG", "proj")
    return module


def _edit(project: Path, relative: str, session="s1", tool="Edit") -> dict:
    return {"session_id": session, "cwd": str(project), "hook_event_name": "PreToolUse",
            "tool_name": tool, "tool_input": {"file_path": str(project / relative)}}


def test_notes_for_the_edited_file_only(hook, tmp_path):
    notes = hook.file_notes(_edit(tmp_path, "src/auth.py"))
    assert notes == (
        "Context Layer notes on src/auth.py from earlier sessions:\n"
        "- Dead end: Calling refresh() in src/auth.py deadlocks\n"
        "- Decision: Keep auth.py stateless -- scales out"
    )
    assert "PKCE" not in notes  # oauth.py is a different file


def test_each_file_once_per_session_with_one_query(hook, tmp_path):
    assert hook.file_notes(_edit(tmp_path, "src/auth.py"))
    assert hook.file_notes(_edit(tmp_path, "src/auth.py")) is None
    assert hook.file_notes(_edit(tmp_path, "lib/oauth.py"))
    assert hook.queries == [{"slug": "proj"}], "the ledger is read once per session"
    assert hook.file_notes(_edit(tmp_path, "src/auth.py", session="s2"))


def test_files_without_notes_and_other_tools_are_silent(hook, tmp_path):
    assert hook.file_notes(_edit(tmp_path, "src/other.py")) is None
    assert hook.file_notes(_edit(tmp_path, "src/auth.py", tool="Bash")) is None


def test_projects_without_an_identity_are_skipped(hook, monkeypatch, tmp_path):
    monkeypatch.delenv("CONTEXT_LAYER_TASK_SLUG")
    assert hook.file_notes(_edit(tmp_path / "no-identity", "a.py")) is None
    assert hook.queries == []


@pytest.mark.integration
async def test_real_query_and_hook_output(tmp_path):
    import context_layer as cl

    slug = f"file-context-{uuid.uuid4().hex[:8]}"
    await cl.record_decision(slug, "Keep src/auth.py stateless", "scales out")
    (tmp_path / ".context-layer.json").write_text(json.dumps({"task_slug": slug}), encoding="utf-8")
    payload = _edit(tmp_path, "src/auth.py", session=f"s-{uuid.uuid4().hex}")

    run = subprocess.run(
        [sys.executable, "-S", str(SCRIPT)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=60, env={**os.environ},
    )
    assert run.returncode == 0, run.stderr
    output = json.loads(run.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "PreToolUse"
    assert output["additionalContext"] == (
        "Context Layer notes on src/auth.py from earlier sessions:\n"
        "- Decision: Keep src/auth.py stateless -- scales out"
    )
