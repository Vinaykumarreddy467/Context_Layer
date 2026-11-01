"""Regression tests for context assembly failure paths."""

import asyncio

from context_layer import core


def test_assemble_context_uses_fallback_query_in_semantic_heading(monkeypatch):
    class FakeDatabase:
        async def query(self, _sql, _params=None):
            return [[{
                "id": "handoff:latest",
                "task_slug": "assembly-regression",
                "git_branch": "main",
                "status": "open",
                "decisions": [],
                "next_steps": ["Continue implementation"],
                "raw_content": "Latest context",
            }]]

        async def close(self):
            return None

    async def connect(_ns=None, _db=None):
        return FakeDatabase()

    async def hybrid_search(query, task_slug=None, limit=5):
        assert query == "Continue implementation"
        assert task_slug == "assembly-regression"
        assert limit == 5
        return [{
            "id": "handoff:related",
            "raw_content": "Related context",
            "rrf_score": 0.5,
        }]

    monkeypatch.setattr(core, "_connect", connect)
    monkeypatch.setattr(core, "hybrid_search_handoffs", hybrid_search)

    result = asyncio.run(core.assemble_context(
        "assembly-regression",
        max_tokens=4000,
        include_lineage=False,
        include_semantic=True,
    ))

    semantic = next(section for section in result["sections"]
                    if section["name"] == "semantic_related")
    assert "Continue implementation" in semantic["content"]
    assert "Related context" in semantic["content"]


def _latest_section(monkeypatch, record: dict, max_tokens: int) -> dict:
    """assemble_context's latest_handoff section for a single stored record."""
    class FakeDatabase:
        async def query(self, _sql, _params=None):
            return [[record]]

        async def close(self):
            return None

    async def connect(_ns=None, _db=None):
        return FakeDatabase()

    monkeypatch.setattr(core, "_connect", connect)
    result = asyncio.run(core.assemble_context(
        record["task_slug"], max_tokens=max_tokens,
        include_lineage=False, include_semantic=False,
    ))
    return next(s for s in result["sections"] if s["name"] == "latest_handoff")


def test_long_transcript_keeps_summary_decisions_and_next_steps(monkeypatch):
    # The SessionStart hook's budget: get_current_context gives the latest handoff 40% of 4000.
    transcript = "\n".join(
        f"user: message {i} " + "filler words " * 20 for i in range(3000)
    ) + "\nassistant: FINAL LINE"
    section = _latest_section(monkeypatch, {
        "id": "handoff:big", "task_slug": "big", "git_branch": "main", "status": "open",
        "summary": "Moved auth to JWT.",
        "decisions": [{"text": "Use JWT", "rationale": "stateless"}],
        "next_steps": ["Add refresh tokens"],
        "files": ["src/auth.py"],
        "raw_content": "Moved auth to JWT." + core.HANDOFF_CONTENT_SEPARATOR + transcript,
    }, max_tokens=4000)

    content = section["content"]
    assert "## Summary\nMoved auth to JWT." in content
    assert "## Decisions\n- Use JWT: stateless" in content
    assert "## Next Steps\n- Add refresh tokens" in content
    assert "## Files\n- src/auth.py" in content
    # The transcript keeps its most recent part, and the summary isn't repeated.
    assert "## Recent Transcript" in content and content.endswith("FINAL LINE")
    assert "message 0 " not in content
    assert content.count("Moved auth to JWT.") == 1
    assert section["tokens"] <= 1600 + 20


def test_manual_raw_content_keeps_its_start(monkeypatch):
    section = _latest_section(monkeypatch, {
        "id": "handoff:notes", "task_slug": "notes", "git_branch": None, "status": "open",
        "decisions": [], "next_steps": ["Review the design"],
        "raw_content": "# Design notes\nFIRST LINE\n" + "detail " * 20000,
    }, max_tokens=2000)

    content = section["content"]
    assert "## Next Steps\n- Review the design" in content
    assert "## Raw Content\n# Design notes\nFIRST LINE" in content
    assert content.endswith("...[truncated]...")


def test_missing_ledger_table_keeps_the_rest_of_the_context(monkeypatch):
    from surrealdb.errors import NotFoundError

    record = {"id": "handoff:x", "task_slug": "pre-0005", "git_branch": None, "status": "open",
              "decisions": [], "next_steps": ["Ship it"], "raw_content": "notes"}

    class FakeDatabase:
        async def query(self, sql, _params=None):
            if "FROM decision" in sql:
                raise NotFoundError("NotFound", "The table 'decision' does not exist")
            return [[record]]

        async def close(self):
            return None

    async def connect(_ns=None, _db=None):
        return FakeDatabase()

    monkeypatch.setattr(core, "_connect", connect)
    result = asyncio.run(core.get_current_context("pre-0005"))
    names = [s["name"] for s in result["sections"]]
    assert names[0] == "latest_handoff" and "decision_ledger" not in names


def test_truncate_to_tokens_keeps_requested_end():
    text = "START " + "middle " * 5000 + " END"
    assert core._truncate_to_tokens(text, 50).endswith(" END")
    assert core._truncate_to_tokens(text, 50, keep="start").startswith("START ")
    assert core._truncate_to_tokens("short", 50) == "short"
