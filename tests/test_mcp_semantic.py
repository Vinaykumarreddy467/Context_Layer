"""MCP stdio test for semantic search, hybrid search and lineage tools."""
import pytest

pytestmark = pytest.mark.integration


async def test_semantic_and_lineage_tools(mcp_server):
    h1 = await mcp_server.call_tool("create_handoff", {
        "task_slug": "semantic-mcp-test",
        "git_branch": "main",
        "decisions": [{"text": "Use JWT", "rationale": "Stateless"}],
        "next_steps": ["Add refresh rotation"],
        "raw_content": "We decided to use JWT tokens for authentication because they are "
                       "stateless and work across services. The login endpoint needs rate limiting.",
    })
    h2 = await mcp_server.call_tool("create_handoff", {
        "task_slug": "semantic-mcp-test",
        "git_branch": "main",
        "decisions": [{"text": "Added refresh", "rationale": "Closes theft window"}],
        "next_steps": ["Deploy to staging"],
        "raw_content": "Continued: implemented refresh token rotation to close the token "
                       "theft window. Next is deploying to staging.",
        "continues_from_id": str(h1["id"]),
    })
    ids = {str(h1["id"]), str(h2["id"])}

    for tool, query in (
        ("semantic_search_handoffs", "how do we handle login security and session tokens?"),
        ("hybrid_search_handoffs", "authentication and tokens"),
    ):
        response = await mcp_server.request("tools/call", {
            "name": tool,
            "arguments": {"query": query, "task_slug": "semantic-mcp-test", "limit": 3},
        })
        structured = response["result"]["structuredContent"]
        hits = structured.get("result", structured)
        assert ids & {str(hit["id"]) for hit in hits}, (tool, hits)

    lineage = await mcp_server.call_tool("get_handoff_lineage", {"handoff_id": str(h2["id"])})
    assert [str(x["id"]) for x in lineage["continues_from"]] == [str(h1["id"])]
