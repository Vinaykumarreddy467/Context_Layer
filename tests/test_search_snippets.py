"""MCP search tools return snippets, not full transcripts."""
from context_layer import server


def test_snippet_short_text_is_unchanged():
    assert server._snippet("a  short\ntext", "short", 500) == "a short text"


def test_snippet_centres_on_query_term():
    text = "x " * 2000 + "the refresh token rotation decision " + "y " * 2000
    out = server._snippet(text, "token rotation", 200)
    assert "token" in out
    assert out.startswith("...") and out.endswith("...")
    assert len(out) <= 206


def test_snippet_without_match_starts_at_beginning():
    out = server._snippet("abc " * 500, "zzz", 100)
    assert out.startswith("abc") and out.endswith("...")


def test_search_hits_replace_raw_content():
    rows = [{"id": "handoff:1", "raw_content": "word " * 10_000, "files": []}]
    hits = server._search_hits(rows, "word", 300)
    assert "raw_content" not in hits[0]
    assert hits[0]["content_chars"] == 50_000
    assert len(hits[0]["snippet"]) <= 306
    assert rows[0]["raw_content"], "input rows must not be mutated"


def test_search_hits_zero_keeps_full_content():
    rows = [{"id": "handoff:1", "raw_content": "full"}]
    assert server._search_hits(rows, "full", 0) == rows
