"""
Focused reliability tests for Context Layer:

1. Duplicate-checkpoint guard: dedup only on task_slug + content_hash
   (SHA-256 over normalized raw_content); platform_session_id alone is
   never a duplicate signal; historic records without a hash still load.
2. Safe create + lineage: handoff and continues_from edge are created
   atomically; an invalid continues_from_id errors and leaves no orphan.
3. REST API input validation: invalid limit / max_tokens / task_slug /
   JSON body return 400 with the stable {"error": {"code", "message"}}
   shape; creating a handoff without git_branch works end to end.

Runs against the throwaway database from conftest.py.
"""
import time

import pytest

import context_layer as cl
from context_layer.core import _embed_async

pytestmark = pytest.mark.integration

SLUG = f"reliability-{int(time.time())}"
SLUG2 = f"{SLUG}-b"


async def _wipe() -> None:
    db = await cl._connect()
    try:
        await db.query("DELETE handoff WHERE task_slug IN [$a, $b];",
                       {"a": SLUG, "b": SLUG2})
    finally:
        await db.close()


async def test_duplicate_guard() -> None:
    await _wipe()

    # (a) same content twice within 60s -> original handoff returned
    h1 = await cl.create_handoff(
        task_slug=SLUG, decisions=[{"text": "d", "rationale": "r"}],
        next_steps=["n"], raw_content="duplicate guard content alpha",
    )
    h2 = await cl.create_handoff(
        task_slug=SLUG, decisions=[{"text": "d", "rationale": "r"}],
        next_steps=["n"], raw_content="duplicate guard content alpha",
    )
    assert str(h1["id"]) == str(h2["id"]), "same content must dedupe within 60s"
    assert h2.get("content_hash"), "duplicate return must carry content_hash"

    # (b) different content, same platform_session_id -> second handoff
    h3 = await cl.create_handoff(
        task_slug=SLUG, decisions=[{"text": "d", "rationale": "r"}],
        next_steps=["n"], raw_content="duplicate guard content beta",
        platform_session_id="sess-1",
    )
    assert str(h1["id"]) != str(h3["id"]), \
        "platform_session_id alone must not dedupe different content"

    # (c) different tasks, identical content -> separate handoffs
    h4 = await cl.create_handoff(
        task_slug=SLUG2, decisions=[{"text": "d", "rationale": "r"}],
        next_steps=["n"], raw_content="duplicate guard content alpha",
    )
    assert str(h1["id"]) != str(h4["id"]), \
        "identical content in different tasks must not dedupe"

    # (d) historic record without content_hash still loads and resumes
    db = await cl._connect()
    try:
        created = await db.create("handoff", {
            "task_slug": SLUG, "git_branch": "main", "status": "open", "version": 1,
            "decisions": [], "next_steps": [],
            "raw_content": "historic record without a content hash",
            "summary": "", "token_count": 0, "files": [], "refs": [],
            "embedding": await _embed_async("historic record without a content hash"),
        })
    finally:
        await db.close()
    historic = created[0] if isinstance(created, list) else created
    assert not historic.get("content_hash"), "fixture must simulate a pre-0004 record"

    latest = await cl.get_latest_handoff(SLUG)
    assert latest is not None and str(latest["id"]) == str(historic["id"])
    resumed = await cl.resume_handoff(SLUG)
    assert resumed is not None and resumed["status"] == "resumed"
    ctx = await cl.assemble_context(SLUG, max_tokens=4000)
    assert ctx["total_tokens"] > 0, "historic record must assemble into context"



async def test_lineage_safety() -> None:
    # (a) valid predecessor -> lineage confirmed
    parent = await cl.create_handoff(
        task_slug=SLUG, decisions=[], next_steps=[],
        raw_content="lineage parent content",
    )
    child = await cl.create_handoff(
        task_slug=SLUG, decisions=[], next_steps=[],
        raw_content="lineage child content",
        continues_from_id=str(parent["id"]),
    )
    lineage = await cl.get_handoff_lineage(str(child["id"]))
    assert any(str(r["id"]) == str(parent["id"]) for r in lineage["continues_from"]), \
        "child must link to its parent"

    # (b) invalid continues_from_id -> clear error
    before = await cl.get_latest_handoff(SLUG)
    with pytest.raises(ValueError, match="continues_from_id not found"):
        await cl.create_handoff(
            task_slug=SLUG, decisions=[], next_steps=[],
            raw_content="lineage orphan content",
            continues_from_id="handoff:doesnotexist",
        )

    # (c) no orphan handoff left behind
    after = await cl.get_latest_handoff(SLUG)
    assert str(before["id"]) == str(after["id"]), \
        "failed create must not leave an orphan handoff"



def test_api_validation(api_server) -> None:
    request = api_server.request

    # invalid limit -> 400 invalid_limit
    for bad in ("0", "101", "abc"):
        status, body = request("GET", f"/search?q=test&limit={bad}")
        assert status == 400 and body["error"]["code"] == "invalid_limit", body

    # invalid max_tokens -> 400 invalid_max_tokens
    for bad in ("100", "99999", "abc"):
        status, body = request("GET", f"/context/{SLUG}?max_tokens={bad}")
        assert status == 400 and body["error"]["code"] == "invalid_max_tokens", body

    # invalid task_slug -> 400 invalid_task_slug
    status, body = request("GET", "/context/-bad")
    assert status == 400 and body["error"]["code"] == "invalid_task_slug", body
    status, body = request("POST", "/handoffs", {"task_slug": "bad slug!"})
    assert status == 400 and body["error"]["code"] == "invalid_task_slug", body

    # invalid JSON body -> 400 invalid_json
    status, body = request("POST", "/handoffs", raw=b"{not json")
    assert status == 400 and body["error"]["code"] == "invalid_json", body

    # optional git_branch: create / resume / assemble all work
    status, handoff = request("POST", "/handoffs", {
        "task_slug": SLUG,
        "decisions": [{"text": "d", "rationale": "r"}],
        "next_steps": ["n"],
        "raw_content": "api optional git_branch content",
    })
    assert status == 201, handoff
    assert handoff.get("git_branch") is None, handoff
    status, context = request("GET", f"/context/{SLUG}?max_tokens=2000")
    assert status == 200 and "sections" in context, context
    status, capsule = request("GET", f"/capsule/{SLUG}")
    assert status == 200 and SLUG in capsule["capsule"], capsule
