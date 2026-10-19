"""Drive the MCP server over stdio with the official MCP Python client."""
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parent.parent
SLUG = "mcp-live-test"
CONTENT = "Live MCP test: a real client drives the Context Layer server end to end over stdio."


def _text(result) -> str:
    return "\n".join(c.text for c in result.content if hasattr(c, "text"))


async def test_live_client_session():
    params = StdioServerParameters(
        command=sys.executable, args=[str(ROOT / "mcp_server.py")],
        cwd=str(ROOT), env=dict(os.environ),
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        init = await session.initialize()
        assert init.serverInfo.name == "context-layer"
        assert len((await session.list_tools()).tools) >= 15

        args = {
            "task_slug": SLUG,
            "raw_content": CONTENT,
            "decisions": [{"text": "Use MCP stdio for the live test",
                           "rationale": "Verify a real client can drive the server"}],
            "next_steps": ["Confirm live test passed"],
        }
        created = await session.call_tool("create_handoff", args)
        assert not created.isError, _text(created)
        hid = json.loads(_text(created))["id"]

        duplicate = await session.call_tool("create_handoff", args)
        assert json.loads(_text(duplicate))["id"] == hid, "same content must dedupe"

        for tool in ("search_handoffs", "hybrid_search_handoffs"):
            res = await session.call_tool(tool, {"query": "live MCP test", "task_slug": SLUG, "limit": 3})
            assert SLUG in _text(res), (tool, _text(res))

        res = await session.call_tool("get_context_capsule", {"task_slug": SLUG})
        assert "Live MCP test" in _text(res)

        res = await session.call_tool("resume_handoff", {"task_slug": SLUG})
        assert "resumed" in _text(res)

        res = await session.call_tool("append_next_step",
                                      {"handoff_id": hid, "step": "Appended via live MCP test"})
        assert "Appended via live MCP test" in _text(res)

        res = await session.call_tool("token_budget_report", {"task_slug": SLUG})
        assert "latest_handoff" in _text(res)

        resource = await session.read_resource(f"context://current/{SLUG}")
        assert "Live MCP test" in resource.contents[0].text

        res = await session.call_tool("close_handoff", {"handoff_id": hid})
        assert "closed" in _text(res)
