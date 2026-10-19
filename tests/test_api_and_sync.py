"""REST API (scripts/api_server.py) and the CONTEXT.md sync path."""
import json
from pathlib import Path

import pytest
from conftest import API_KEY

import context_layer as cl

SLUG = "api-test"


def test_check_api_key():
    assert cl.check_api_key(API_KEY) is True
    assert cl.check_api_key("wrong") is False


@pytest.mark.integration
def test_api_and_sync(api_server, tmp_path):
    status, _ = api_server.request("GET", "/health", key="")
    assert status == 401

    status, handoff = api_server.request("POST", "/handoffs", {
        "task_slug": SLUG,
        "git_branch": "main",
        "decisions": [{"text": "Use stdlib http.server", "rationale": "Zero new dependencies"}],
        "next_steps": ["Run the test"],
        "raw_content": "API test handoff for the REST bridge.",
    })
    assert status == 201, handoff

    status, capsule = api_server.request("GET", f"/capsule/{SLUG}")
    assert status == 200 and SLUG in capsule["capsule"], capsule

    status, results = api_server.request(
        "GET", f"/search?q=REST%20bridge&mode=hybrid&limit=5&task_slug={SLUG}")
    assert status == 200 and any(r.get("task_slug") == SLUG for r in results), results

    status, context = api_server.request("GET", f"/context/{SLUG}?max_tokens=2000")
    assert status == 200 and "sections" in context, context

    (tmp_path / ".context-layer.json").write_text(
        json.dumps({"task_slug": SLUG}), encoding="utf-8")
    status, synced = api_server.request("POST", "/sync", {"project_dir": str(tmp_path)})
    assert status == 200, synced
    target = Path(synced["synced"])
    assert target.is_file() and SLUG in target.read_text(encoding="utf-8")
