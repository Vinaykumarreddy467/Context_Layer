"""End-to-end MCP stdio test: spawn mcp_server.py, handshake, call every tool."""
import uuid

import pytest

pytestmark = pytest.mark.integration

EXPECTED_TOOLS = {
    "create_handoff", "resume_handoff", "search_handoffs", "append_next_step",
    "close_handoff", "auto_summarize_handoff", "semantic_search_handoffs",
    "hybrid_search_handoffs", "get_handoff_lineage", "find_handoffs_by_file",
    "get_context_capsule", "context_for_window", "summarize_for_window",
    "token_budget_report", "list_skills", "get_skill", "ensure_project_ready",
    "record_decision", "list_decisions",
}

TRANSCRIPT = (
    "user: We need to add authentication\n"
    "assistant: I'll implement JWT-based auth\n"
    "user: Decision: Use JWT over sessions\n"
    "assistant: Next step: Add refresh token rotation"
)


async def test_every_tool(mcp_server, tmp_path):
    assert EXPECTED_TOOLS <= set(await mcp_server.tool_names())

    handoff = await mcp_server.call_tool("create_handoff", {
        "task_slug": "e2e-test",
        "git_branch": "main",
        "decisions": [{"text": "MCP e2e works", "rationale": "Proving the stdio path"}],
        "next_steps": ["Verify all tools"],
        "raw_content": f"End-to-end MCP test handoff {uuid.uuid4().hex}. Touched src/auth.py.",
    })
    hid = str(handoff["id"])
    assert handoff["status"] == "open"

    resumed = await mcp_server.call_tool("resume_handoff", {"task_slug": "e2e-test"})
    assert resumed["task_slug"] == "e2e-test"
    assert resumed["status"] == "resumed"

    found = await mcp_server.call_tool("search_handoffs", {"query": "handoff"})
    found = found.get("result", found) if isinstance(found, dict) else found
    if isinstance(found, dict):
        found = [found]
    assert found

    appended = await mcp_server.call_tool(
        "append_next_step", {"handoff_id": hid, "step": "Appended via MCP"})
    assert "Appended via MCP" in appended["next_steps"]

    closed = await mcp_server.call_tool("close_handoff", {"handoff_id": hid})
    assert closed["status"] == "closed"

    summarized = await mcp_server.call_tool("auto_summarize_handoff", {
        "transcript": TRANSCRIPT, "task_slug": "auto-summarize-test", "git_branch": "main",
    })
    assert summarized.get("extraction_status") in ("local", "local_fallback")

    for tool in ("semantic_search_handoffs", "hybrid_search_handoffs"):
        response = await mcp_server.request("tools/call", {
            "name": tool, "arguments": {"query": "authentication and tokens", "limit": 3}})
        assert not response["result"].get("isError"), response

    lineage = await mcp_server.call_tool("get_handoff_lineage", {"handoff_id": hid})
    assert {"continues_from", "continued_by"} <= set(lineage)

    # FastMCP sends one content item per list element (none for an empty
    # list); structuredContent always carries the full result.
    response = await mcp_server.request("tools/call", {
        "name": "find_handoffs_by_file", "arguments": {"path": "auth.py", "limit": 5}})
    structured = response["result"]["structuredContent"]
    by_file = structured.get("result", structured)
    assert any(str(h.get("id")) == hid for h in by_file), "handoff not found by file"

    capsule = await mcp_server.call_tool("get_context_capsule", {"task_slug": "e2e-test"})
    assert "Context primer" in capsule

    ctx = await mcp_server.call_tool(
        "context_for_window", {"task_slug": "e2e-test", "max_tokens": 4000})
    assert ctx["sections"] and ctx["total_tokens"] > 0

    summary = await mcp_server.call_tool(
        "summarize_for_window", {"task_slug": "e2e-test", "target_tokens": 2000})
    assert "action" in summary

    budget = await mcp_server.call_tool("token_budget_report", {"task_slug": "e2e-test"})
    assert "current_context_tokens" in budget

    skills = await mcp_server.call_tool("list_skills", {})
    assert isinstance(skills["skills"], list)

    missing = await mcp_server.call_tool("get_skill", {"name": "no-such-skill"})
    assert "error" in missing

    ready = await mcp_server.call_tool(
        "ensure_project_ready", {"project_path": str(tmp_path), "task_slug": "e2e-ready"})
    assert ready["ready"] is True and ready["slug"] == "e2e-ready"
    assert set(ready["created"]) == {".vscode/mcp.json", ".context-layer.json"}
    assert (tmp_path / ".context-layer.json").is_file()

    slug = f"e2e-ledger-{uuid.uuid4().hex[:8]}"
    recorded = await mcp_server.call_tool("record_decision", {
        "task_slug": slug, "text": "Keep src/auth.py stateless", "rationale": "scales out"})
    assert recorded["status"] == "settled" and recorded["files"] == ["src/auth.py"]
    response = await mcp_server.request("tools/call", {
        "name": "list_decisions", "arguments": {"task_slug": slug, "file": "auth.py"}})
    structured = response["result"]["structuredContent"]
    listed = structured.get("result", structured)
    assert [d["id"] for d in listed] == [recorded["id"]]
