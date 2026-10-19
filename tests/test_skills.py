"""MCP stdio test for list_skills + get_skill against a temporary skills directory."""
import os

import pytest

pytestmark = pytest.mark.integration

SKILL = """---
name: demo-skill
description: A skill used by the test suite.
---
# Demo skill

Do the demo thing.
"""


@pytest.fixture
def skills_dir(tmp_path, monkeypatch):
    (tmp_path / "demo-skill").mkdir()
    (tmp_path / "demo-skill" / "SKILL.md").write_text(SKILL, encoding="utf-8")
    monkeypatch.setenv("SKILLS_DIRS", os.pathsep.join([str(tmp_path), str(tmp_path / "missing")]))
    return tmp_path


async def test_list_and_get_skill(skills_dir, mcp_server):
    assert {"list_skills", "get_skill"} <= set(await mcp_server.tool_names())

    listed = await mcp_server.call_tool("list_skills", {})
    assert listed["skills"] == [
        {"name": "demo-skill", "description": "A skill used by the test suite."}]

    skill = await mcp_server.call_tool("get_skill", {"name": "demo-skill"})
    assert skill["name"] == "demo-skill"
    assert skill["content"].replace("\r\n", "\n") == SKILL

    missing = await mcp_server.call_tool("get_skill", {"name": "no-such-skill"})
    assert "not found" in missing["error"]
