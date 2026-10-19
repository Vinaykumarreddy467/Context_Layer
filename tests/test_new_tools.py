"""auto_summarize_handoff, get_context_capsule and the window tools without any API key."""
import pytest

pytestmark = pytest.mark.integration

TRANSCRIPT = (
    "user: We need to add authentication\n"
    "assistant: I'll implement JWT-based auth\n"
    "user: Decision: Use JWT over sessions\n"
    "assistant: Next step: Add refresh token rotation"
)


async def test_tools_work_without_api_key(mcp_server):
    await mcp_server.call_tool("create_handoff", {
        "task_slug": "new-tools-test",
        "git_branch": "main",
        "decisions": [{"text": "Test decision", "rationale": "Testing"}],
        "next_steps": ["Test step"],
        "raw_content": "Test handoff for new tools.",
    })

    capsule = await mcp_server.call_tool("get_context_capsule", {"task_slug": "new-tools-test"})
    assert "Context primer" in capsule
    assert "Test decision" in capsule

    summarized = await mcp_server.call_tool("auto_summarize_handoff", {
        "transcript": TRANSCRIPT, "task_slug": "auto-summarize-test", "git_branch": "main",
    })
    assert summarized.get("extraction_status") in ("local", "local_fallback")
    assert summarized.get("extraction_warning") is None

    ctx = await mcp_server.call_tool(
        "context_for_window", {"task_slug": "new-tools-test", "max_tokens": 4000})
    assert ctx.get("total_tokens", 0) > 0

    summary = await mcp_server.call_tool(
        "summarize_for_window", {"task_slug": "new-tools-test", "target_tokens": 2000})
    assert "action" in summary

    budget = await mcp_server.call_tool("token_budget_report", {"task_slug": "new-tools-test"})
    assert "recommendations" in budget
