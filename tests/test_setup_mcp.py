"""Unit tests for setup_mcp.py config writers (no database needed)."""
import json
import shutil
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

import setup_mcp

REPO = Path(__file__).resolve().parent.parent
SERVER = {
    "name": "context-layer", "type": "stdio", "command": "/opt/cl/venv/bin/python",
    "args": ["/opt/cl/start_mcp.py"], "cwd": "/opt/cl", "env": {},
}
EVENTS = (("SessionStart", "startup|resume"), ("PreCompact", None), ("SessionEnd", None))
COMMAND = '"/opt/cl/venv/bin/python" "/opt/cl/adapters/codex/hook.py"'


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _hook_commands(settings: dict, event: str) -> list[str]:
    return [h["command"] for g in settings["hooks"].get(event, []) for h in g["hooks"]]


# --- venv_python_path ------------------------------------------------------

@pytest.mark.parametrize("system, parts", [
    ("Windows", ("venv", "Scripts", "python.exe")),
    ("Linux", ("venv", "bin", "python")),
    ("Darwin", ("venv", "bin", "python")),
])
def test_venv_python_path(system, parts):
    root = Path("project")
    assert setup_mcp.venv_python_path(root, system) == root.joinpath(*parts)


def test_venv_python_path_defaults_to_current_os(monkeypatch):
    monkeypatch.setattr(setup_mcp.platform, "system", lambda: "Windows")
    assert setup_mcp.venv_python_path(Path("p")).parts[-2:] == ("Scripts", "python.exe")
    monkeypatch.setattr(setup_mcp.platform, "system", lambda: "Linux")
    assert setup_mcp.venv_python_path(Path("p")).parts[-2:] == ("bin", "python")


# --- _merge_hook_py_hooks --------------------------------------------------

def test_merge_adds_one_group_per_event():
    data = {}
    setup_mcp._merge_hook_py_hooks(data, COMMAND, EVENTS)
    assert set(data["hooks"]) == {"SessionStart", "PreCompact", "SessionEnd"}
    start = data["hooks"]["SessionStart"]
    assert start == [{"matcher": "startup|resume", "hooks": [{
        "type": "command", "command": COMMAND,
        "statusMessage": "Loading Context Layer context"}]}]
    assert "matcher" not in data["hooks"]["PreCompact"][0]
    assert data["hooks"]["SessionEnd"][0]["hooks"][0]["statusMessage"] == \
        "Saving Context Layer handoff"


def test_merge_is_idempotent():
    data = {}
    setup_mcp._merge_hook_py_hooks(data, COMMAND, EVENTS)
    first = json.loads(json.dumps(data))
    setup_mcp._merge_hook_py_hooks(data, COMMAND, EVENTS)
    assert data == first


def test_merge_treats_backslash_and_case_variants_as_same_command():
    windows = '"C:\\CL\\venv\\Scripts\\python.exe" "C:\\CL\\adapters\\codex\\hook.py"'
    data = {}
    setup_mcp._merge_hook_py_hooks(data, windows, EVENTS)
    setup_mcp._merge_hook_py_hooks(
        data, '"c:/cl/venv/scripts/python.exe" "c:/cl/adapters/codex/hook.py"', EVENTS)
    assert _hook_commands(data, "SessionStart") == [windows]


def test_merge_replaces_stale_checkout_and_keeps_user_hooks():
    stale = '"C:\\Users\\old\\venv\\Scripts\\python.exe" "C:\\Users\\old\\adapters\\codex\\hook.py"'
    user_hook = {"type": "command", "command": "echo hello"}
    data = {"hooks": {
        "SessionStart": [
            {"matcher": "startup", "hooks": [{"type": "command", "command": stale}]},
            {"matcher": "startup", "hooks": [user_hook, {"type": "command", "command": stale}]},
            {"matcher": "resume", "hooks": []},
        ],
        "Stop": [{"hooks": [user_hook]}],
    }}
    setup_mcp._merge_hook_py_hooks(data, COMMAND, EVENTS)
    start = data["hooks"]["SessionStart"]
    assert start[0] == {"matcher": "startup", "hooks": [user_hook]}
    assert start[1] == {"matcher": "resume", "hooks": []}
    assert _hook_commands(data, "SessionStart") == ["echo hello", COMMAND]
    assert data["hooks"]["Stop"] == [{"hooks": [user_hook]}]


# --- write_claude_code -----------------------------------------------------

def test_write_claude_code_fresh_project(tmp_path):
    setup_mcp.write_claude_code(tmp_path, SERVER)

    mcp = _read(tmp_path / ".mcp.json")
    assert mcp == {"mcpServers": {"context-layer": {
        "type": "stdio", "command": SERVER["command"], "args": SERVER["args"], "env": {}}}}

    settings = _read(tmp_path / ".claude" / "settings.json")
    assert "mcpServers" not in settings
    assert settings["enabledMcpjsonServers"] == ["context-layer"]
    python = setup_mcp.venv_python_path(setup_mcp.ROOT).as_posix()
    expected = f'"{python}" "{(setup_mcp.ROOT / "adapters" / "codex" / "hook.py").as_posix()}"'
    for event in ("SessionStart", "PreCompact", "PostCompact", "SessionEnd"):
        assert _hook_commands(settings, event) == [expected]
    assert settings["hooks"]["SessionStart"][0]["matcher"] == "startup|resume|clear|compact"
    assert "\\" not in expected

    file_context = (f'"{python}" -S '
                    f'"{(setup_mcp.ROOT / "adapters" / "codex" / "file_context.py").as_posix()}"')
    assert settings["hooks"]["PreToolUse"] == [{
        "matcher": "Edit|MultiEdit|Write|NotebookEdit",
        "hooks": [{"type": "command", "command": file_context, "timeout": 10}],
    }]


def test_write_claude_code_merges_existing_config(tmp_path):
    (tmp_path / ".mcp.json").write_text(json.dumps(
        {"mcpServers": {"other": {"command": "other-server"}}}), encoding="utf-8")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps({
        "permissions": {"allow": ["Bash(ls)"]},
        "mcpServers": {"context-layer": {"command": "stale"}},
        "enabledMcpjsonServers": ["other"],
    }), encoding="utf-8")

    setup_mcp.write_claude_code(tmp_path, SERVER)
    setup_mcp.write_claude_code(tmp_path, SERVER)

    mcp = _read(tmp_path / ".mcp.json")
    assert set(mcp["mcpServers"]) == {"other", "context-layer"}
    settings = _read(tmp_path / ".claude" / "settings.json")
    assert settings["permissions"] == {"allow": ["Bash(ls)"]}
    assert "mcpServers" not in settings, "stale settings.json server entry must be removed"
    assert settings["enabledMcpjsonServers"] == ["other", "context-layer"]
    for event in ("SessionStart", "PreCompact", "PostCompact", "SessionEnd", "PreToolUse"):
        assert len(_hook_commands(settings, event)) == 1


def test_write_claude_code_refuses_malformed_config(tmp_path):
    (tmp_path / ".mcp.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Cannot safely merge"):
        setup_mcp.write_claude_code(tmp_path, SERVER)
    assert (tmp_path / ".mcp.json").read_text(encoding="utf-8") == "{not json"


# --- deploy_hooks_and_plugin -----------------------------------------------

@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A Context Layer checkout (path with a space) holding the real hook templates."""
    root = tmp_path / "context layer"
    for rel in ("hooks/context-layer-checkpoint.js", "hooks/context-layer-handoff.js",
                "adapters/opencode/context-layer-plugin.ts"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / rel, root / rel)
    monkeypatch.setattr(setup_mcp, "ROOT", root)
    return root


def test_deploy_templates_hooks_and_plugin(checkout, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    setup_mcp.deploy_hooks_and_plugin(project, {"copilot": True, "opencode": True})

    python = setup_mcp.venv_python_path(checkout).as_posix()
    for name in ("context-layer-checkpoint.js", "context-layer-handoff.js"):
        text = (project / "hooks" / name).read_text(encoding="utf-8")
        assert "__CONTEXT_LAYER_DIR__" not in text and "__CONTEXT_LAYER_PYTHON__" not in text
        assert f"= {json.dumps(checkout.as_posix())};" in text
        assert f"= {json.dumps(python)};" in text

    plugin = (project / ".opencode" / "plugins" / "context-layer.ts").read_text(encoding="utf-8")
    assert "__CONTEXT_LAYER_DIR__" not in plugin and "__CHECKPOINT_JS__" not in plugin
    assert checkout.as_posix() in plugin
    assert (project / "hooks" / "context-layer-checkpoint.js").as_posix() in plugin
    assert python in plugin


def test_deploy_is_stable_and_skips_unselected_platforms(checkout, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    setup_mcp.deploy_hooks_and_plugin(project, {"copilot": False, "opencode": False})
    assert not (project / "hooks").exists()

    setup_mcp.deploy_hooks_and_plugin(project, {"copilot": True, "opencode": False})
    hook = project / "hooks" / "context-layer-handoff.js"
    before = hook.stat().st_mtime_ns
    setup_mcp.deploy_hooks_and_plugin(project, {"copilot": True, "opencode": False})
    assert hook.stat().st_mtime_ns == before, "unchanged hook must not be rewritten"
    assert not (project / ".opencode").exists()


def test_deploy_leaves_checkout_sources_untouched(checkout):
    source = checkout / "hooks" / "context-layer-handoff.js"
    original = source.read_bytes()
    setup_mcp.deploy_hooks_and_plugin(checkout, {"copilot": True, "opencode": False})
    assert source.read_bytes() == original


def test_windows_paths_survive_json_templating():
    # Hooks embed paths as JS string literals via json.dumps; a Windows path
    # rendered with as_posix() must round-trip without escape damage.
    path = PureWindowsPath(r"C:\Users\Jane Doe\context_layer").as_posix()
    assert json.loads(json.dumps(path)) == "C:/Users/Jane Doe/context_layer"
    assert PurePosixPath(path).name == "context_layer"
