"""Tests for adapters/codex/hook.py (only the integration-marked one needs a database)."""
import io
import json
import uuid

import pytest


def _write_jsonl(path, records):
    lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def test_codex_transcript(codex_hook, tmp_path):
    path = _write_jsonl(tmp_path / "rollout.jsonl", [
        {"type": "session_meta", "payload": {"id": "abc", "cwd": "/work"}},
        {"type": "response_item", "payload": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": "Add JWT auth"}]}},
        {"type": "response_item", "payload": {
            "type": "message", "role": "developer",
            "content": [{"type": "input_text", "text": "system instructions"}]}},
        {"type": "response_item", "payload": {
            "type": "function_call", "name": "shell", "arguments": "{}"}},
        {"type": "response_item", "payload": {
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "Done. "},
                        {"type": "output_text", "text": "Tests pass."}]}},
    ])
    assert codex_hook._read_transcript(path) == "user: Add JWT auth\nassistant: Done. \nTests pass."


def test_claude_code_transcript(codex_hook, tmp_path):
    path = _write_jsonl(tmp_path / "session.jsonl", [
        {"type": "summary", "summary": "Earlier work"},
        {"type": "user", "message": {"role": "user", "content": "Fix the login bug"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "hidden"},
            {"type": "text", "text": "Looking at auth.py"},
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"path": "auth.py"}},
        ]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "file body"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "  Fixed it.  "}]}},
    ])
    assert codex_hook._read_transcript(path) == (
        "user: Fix the login bug\nassistant: Looking at auth.py\nassistant: Fixed it.")


def test_transcript_tolerates_bad_lines(codex_hook, tmp_path):
    path = _write_jsonl(tmp_path / "mixed.jsonl", [
        "",
        "not json at all",
        "[1, 2, 3]",
        {"payload": "not a dict"},
        {"role": "user", "content": "top-level message"},
        {"message": {"role": "assistant", "content": {"unexpected": "shape"}}},
        {"message": {"role": "assistant", "content": [{"type": "text", "text": 42}, "x"]}},
    ])
    assert codex_hook._read_transcript(path) == "not json at all\nuser: top-level message"


def test_missing_transcript(codex_hook, tmp_path):
    assert codex_hook._read_transcript(None) == ""
    assert codex_hook._read_transcript("") == ""
    assert codex_hook._read_transcript(str(tmp_path / "absent.jsonl")) == ""


async def test_session_start_emits_additional_context(codex_hook, monkeypatch, capsys):
    async def fake_context(task_slug):
        assert task_slug == "proj"
        return {"sections": [{"content": "Latest decisions"}, {"content": ""},
                             {"content": "Next steps"}]}

    monkeypatch.setattr(codex_hook.cl, "get_current_context", fake_context)
    await codex_hook._session_start("proj")
    output = json.loads(capsys.readouterr().out)
    hook_output = output["hookSpecificOutput"]
    assert hook_output["hookEventName"] == "SessionStart"
    assert hook_output["additionalContext"] == (
        "Relevant Context Layer handoff for this project:\n\nLatest decisions\n\nNext steps\n\n"
        + codex_hook.LEDGER_NUDGE.format(slug="proj"))


async def test_session_start_without_context_only_nudges(codex_hook, monkeypatch, capsys):
    async def no_context(task_slug):
        return None

    monkeypatch.setattr(codex_hook.cl, "get_current_context", no_context)
    await codex_hook._session_start("proj")
    context = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert context == codex_hook.LEDGER_NUDGE.format(slug="proj")
    assert "record_decision" in context and "task_slug: proj" in context


async def test_session_end_with_empty_transcript_saves_nothing(codex_hook, monkeypatch, tmp_path):
    async def must_not_save(**kwargs):
        raise AssertionError("empty transcript must not create a handoff")

    monkeypatch.setattr(codex_hook.auto_handoff, "summarize_and_store", must_not_save)
    monkeypatch.setenv("CONTEXT_LAYER_TASK_SLUG", "proj")
    event = {"hook_event_name": "SessionEnd", "cwd": str(tmp_path),
             "transcript_path": str(tmp_path / "absent.jsonl")}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    await codex_hook.main()


@pytest.mark.integration
async def test_post_compact_saves_the_summary_and_its_pitfalls(codex_hook, monkeypatch, tmp_path):
    slug = f"post-compact-{uuid.uuid4().hex[:8]}"
    first = await codex_hook.cl.create_handoff(slug, raw_content="user: raw transcript")
    monkeypatch.setenv("CONTEXT_LAYER_TASK_SLUG", slug)
    summary = (
        "Summary:\n1. Primary Request and Intent:\n   - Fix the login bug.\n\n"
        "4. Errors and fixes:\n   - Calling refresh() in src/auth.py deadlocks.\n\n"
        "7. Pending Tasks:\n   - Add a regression test.\n\n"
        "8. Current Work:\n   - The fix is in review.\n"
    )
    event = {"hook_event_name": "PostCompact", "cwd": str(tmp_path), "session_id": "s-1",
             "trigger": "auto", "compact_summary": summary}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    await codex_hook.main()

    latest = await codex_hook.cl.get_latest_handoff(slug)
    assert latest["compacted"] is True
    assert latest["summary"] == "Request: Fix the login bug.\n\nCurrent work: The fix is in review."
    assert latest["next_steps"] == ["Add a regression test."]
    assert latest["platform_session_id"] == "s-1"
    lineage = await codex_hook.cl.get_handoff_lineage(str(latest["id"]))
    assert [str(h["id"]) for h in lineage["continues_from"]] == [str(first["id"])]

    [pitfall] = await codex_hook.cl.list_decisions(slug, file="src/auth.py")
    assert pitfall["kind"] == "dead_end"
    assert str(pitfall["source"]) == str(latest["id"])
    assert (tmp_path / "CONTEXT.md").is_file()
