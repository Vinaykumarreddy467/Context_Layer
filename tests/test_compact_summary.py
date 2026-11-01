"""Parsing a client's compaction summary into handoff fields (no database)."""
from context_layer import compact_summary

# The shape Claude Code writes into the transcript after compacting.
CLAUDE_SUMMARY = """This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

Summary:
1. Primary Request and Intent:
   - Make the hooks work on Linux and macOS.
   - **Do not push** without asking.

2. Key Technical Concepts:
   - Claude Code hooks

3. Files and Code Sections (repo /opt/app):
   - **hooks/run.js**
     - Uses path.join

4. Errors and fixes:
   - **Hooks got HTTP 401** because .env was read from cwd only. Fixed by also
     loading the checkout .env.
   - `pkill -f` killed my own shell (exit 144).

7. Pending Tasks:
   - None explicitly outstanding. Optional open items:
     - Delete the stray generated files.
     - Check the CI result.
   - Ship the release notes.

8. Current Work:
   - Making OpenCode show the MCP server; it now connects.

9. Optional Next Step:
   - Restart OpenWork and confirm the tools appear.

If you need specific details from before compaction (like exact code snippets), read the full transcript at: /tmp/x.jsonl
Continue the conversation from where it left off without asking the user any further questions.
"""


def test_claude_summary_sections_become_fields():
    parsed = compact_summary.parse(CLAUDE_SUMMARY)
    assert parsed["structured"] is True
    assert parsed["summary"] == (
        "Request: Make the hooks work on Linux and macOS. Do not push without asking.\n\n"
        "Current work: Making OpenCode show the MCP server; it now connects."
    )
    # A lead-in bullet ending in ":" contributes its children, not itself.
    assert parsed["next_steps"] == [
        "Delete the stray generated files.",
        "Check the CI result.",
        "Ship the release notes.",
        "Restart OpenWork and confirm the tools appear.",
    ]
    assert parsed["dead_ends"] == [
        "Hooks got HTTP 401 because .env was read from cwd only. Fixed by also "
        "loading the checkout .env.",
        "`pkill -f` killed my own shell (exit 144).",
    ]
    assert parsed["decisions"] == []


def test_wrapper_is_stripped():
    body = compact_summary.strip_wrapper(CLAUDE_SUMMARY)
    assert body.startswith("1. Primary Request and Intent:")
    assert "If you need specific details" not in body
    assert "Continue the conversation" not in body


def test_markdown_headings_and_decisions_section():
    parsed = compact_summary.parse(
        "## Decisions\n- Use JWT over sessions\n\n## Next steps\n1. Add refresh tokens\n")
    assert parsed["decisions"] == [
        {"text": "Use JWT over sessions", "rationale": "recorded in the session summary"}]
    assert parsed["next_steps"] == ["Add refresh tokens"]


def test_children_without_a_lead_in_fold_into_their_parent():
    parsed = compact_summary.parse(
        "Pending Tasks:\n- Fix the build\n  - on Windows\n  - on macOS\n")
    assert parsed["next_steps"] == ["Fix the build (on Windows; on macOS)"]


def test_unknown_layout_still_gives_a_summary():
    parsed = compact_summary.parse("We refactored the parser and all tests pass.")
    assert parsed["structured"] is False
    assert parsed["summary"] == "We refactored the parser and all tests pass."
    assert parsed["next_steps"] == parsed["dead_ends"] == parsed["decisions"] == []
