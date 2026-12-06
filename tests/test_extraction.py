"""File and issue-ref extraction, and the file-path rule behind find_handoffs_by_file."""
import uuid

import pytest

import context_layer as cl
from context_layer.core import extract_files_refs
from context_layer.paths import file_matches


def test_extensions_are_not_cut_short():
    files, _ = extract_files_refs(
        "Edited .claude/settings.json, src/App.tsx, tsconfig.jsonc and lib/util.js.")
    assert files == [".claude/settings.json", "src/App.tsx", "tsconfig.jsonc", "lib/util.js"]


def test_line_suffixes_and_windows_paths():
    files, _ = extract_files_refs(r"See src/app.py:12-20 and C:\repo\scripts\run.py:7")
    assert files == ["src/app.py:12-20", r"C:\repo\scripts\run.py:7"]


def test_json_escaped_backslashes_are_collapsed():
    files, _ = extract_files_refs(r'{"path": "C:\\repo\\scripts\\handoff_cli.py"}')
    assert files == [r"C:\repo\scripts\handoff_cli.py"]


def test_library_names_are_not_files_unless_they_have_a_path():
    files, _ = extract_files_refs("Built with Next.js and Node.js; see web/next.js")
    assert files == ["web/next.js"]


def test_standard_names_are_not_ticket_refs():
    _, refs = extract_files_refs(
        "Hash with SHA-256, encode as UTF-8, call GPT-4, use TLS-1. Fixes ABC-123, #45, GH-7.")
    assert refs == ["ABC-123", "#45", "GH-7"]


@pytest.mark.parametrize("stored, query, expected", [
    ("src/auth.py", "auth.py", True),
    ("src/auth.py:42", "auth.py", True),
    ("src\\auth.py", "src/auth.py", True),
    ("auth.py", "auth.py", True),
    ("lib/oauth.py", "auth.py", False),
    ("src/auth.py", "rc/auth.py", False),
    ("src/auth.py", "", False),
])
def test_file_matches_whole_path_segments(stored, query, expected):
    assert file_matches(stored, query) is expected


@pytest.mark.integration
async def test_find_handoffs_by_file_ignores_partial_names():
    slug = f"file-lookup-{uuid.uuid4().hex[:8]}"
    auth = await cl.create_handoff(slug, raw_content="Changed src/auth.py:42 and config/settings.json")
    oauth = await cl.create_handoff(slug, raw_content="Refactored lib/oauth.py")
    assert set(auth["files"]) == {"src/auth.py:42", "config/settings.json"}

    found = {str(h["id"]) for h in await cl.find_handoffs_by_file("auth.py", limit=50)}
    assert str(auth["id"]) in found
    assert str(oauth["id"]) not in found

    by_json = await cl.find_handoffs_by_file("settings.json", limit=50)
    assert str(auth["id"]) in {str(h["id"]) for h in by_json}


def test_glob_fragments_are_not_files():
    files, _ = extract_files_refs("names like `agent-openai.py` or `*-generic.py` or *.md")
    assert files == ["agent-openai.py"]


def test_leading_backslash_from_a_path_join_is_dropped():
    files, _ = extract_files_refs(r'path = CLI_DIR + "\\scripts\\handoff_cli.py"')
    assert files == [r"scripts\handoff_cli.py"]


def test_bare_name_dropped_when_full_path_is_mentioned():
    files, _ = extract_files_refs(
        "Edited hook.py, then adapters/codex/hook.py; also notes.md and oauth.py vs auth.py")
    assert files == ["adapters/codex/hook.py", "notes.md", "oauth.py", "auth.py"]


def test_bare_name_takes_full_path_slot_before_the_cap():
    filler = " ".join(f"dir/f{i}.py" for i in range(60))
    files, _ = extract_files_refs(f"api_server.py {filler} scripts/api_server.py")
    assert files[0] == "scripts/api_server.py"
    assert "api_server.py" not in files and len(files) == 50
