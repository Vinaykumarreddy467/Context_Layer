"""Decision ledger: recording, superseding, file lookups and session-start context."""
import uuid

import pytest

import context_layer as cl
from context_layer import auto_handoff

pytestmark = pytest.mark.integration


def _slug(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def test_same_statement_is_one_record():
    slug = _slug("ledger-dedupe")
    first = await cl.record_decision(slug, "Use JWT for auth in src/auth.py", "stateless")
    again = await cl.record_decision(slug, "  use JWT  for auth in src/auth.py ", "")
    assert again["id"] == first["id"]
    assert again["rationale"] == "stateless", "an empty rationale must not erase the old one"
    assert again["files"] == ["src/auth.py"]
    assert again["status"] == "settled"


async def test_supersede_retires_the_old_decision():
    slug = _slug("ledger-supersede")
    old = await cl.record_decision(slug, "Use JWT for auth", "stateless")
    new = await cl.record_decision(slug, "Use server sessions for auth", "need revocation",
                                   supersedes_id=str(old["id"]))

    settled = await cl.list_decisions(slug)
    assert [d["id"] for d in settled] == [new["id"]]
    everything = {str(d["id"]): d for d in await cl.list_decisions(slug, include_superseded=True)}
    retired = everything[str(old["id"])]
    assert retired["status"] == "superseded"
    assert str(retired["superseded_by"]) == str(new["id"])


@pytest.mark.parametrize("kwargs, message", [
    ({"kind": "opinion"}, "kind must be one of"),
    ({"supersedes_id": "handoff:abc"}, "expected a decision id"),
    ({"supersedes_id": "decision:missing"}, "decision not found"),
])
async def test_bad_input_is_rejected(kwargs, message):
    with pytest.raises(ValueError, match=message):
        await cl.record_decision(_slug("ledger-bad"), "Some statement", **kwargs)


async def test_list_by_file_and_kind():
    slug = _slug("ledger-files")
    auth = await cl.record_decision(slug, "Keep src/auth.py stateless")
    pitfall = await cl.record_decision(
        slug, "Calling refresh() in src/auth.py login loop deadlocks", kind="dead_end")
    await cl.record_decision(slug, "lib/oauth.py uses PKCE")

    by_file = {str(d["id"]) for d in await cl.list_decisions(slug, file="auth.py")}
    assert by_file == {str(auth["id"]), str(pitfall["id"])}
    dead_ends = await cl.list_decisions(slug, kind="dead_end")
    assert [d["id"] for d in dead_ends] == [pitfall["id"]]


async def test_session_start_context_includes_the_ledger():
    slug = _slug("ledger-context")
    await cl.create_handoff(slug, raw_content="Worked on auth", next_steps=["Ship it"])
    await cl.record_decision(slug, "Use JWT for auth", "stateless")
    await cl.record_decision(slug, "Retrying without a timeout hangs", kind="dead_end")

    context = await cl.get_current_context(slug)
    ledger = next(s for s in context["sections"] if s["name"] == "decision_ledger")
    assert "- Use JWT for auth -- stateless" in ledger["content"]
    assert "## Dead ends and pitfalls (don't retry)\n- Retrying without a timeout hangs" \
        in ledger["content"]
    assert [s["priority"] for s in context["sections"]] == sorted(
        s["priority"] for s in context["sections"])


async def test_claude_extracted_decisions_reach_the_ledger(monkeypatch):
    slug = _slug("ledger-claude")

    async def fake_extract(transcript):
        return {"summary": "Picked JWT.", "next_steps": ["Add refresh tokens"],
                "decisions": [{"text": "Use JWT", "rationale": "stateless"}]}

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    monkeypatch.setattr(auto_handoff, "_extract_with_claude", fake_extract)
    handoff = await auto_handoff.summarize_and_store("user: pick auth", slug, "main")

    assert handoff["extraction_status"] == "claude"
    [decision] = await cl.list_decisions(slug)
    assert decision["text"] == "Use JWT" and str(decision["source"]) == str(handoff["id"])


async def test_local_extraction_does_not_fill_the_ledger():
    slug = _slug("ledger-local")
    await auto_handoff.summarize_and_store("user: Decision: use JWT over sessions", slug, "main")
    assert await cl.list_decisions(slug) == []
