"""The OpenCode plugin (adapters/opencode/context-layer-plugin.ts), run under Node.

A fake OpenCode client returns SDK-shaped session messages, and fake checkpoint
and save_before_compact scripts record what the plugin hands them. Needs Bun or
Node 22.6+ with TypeScript type stripping; skipped otherwise.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "adapters" / "opencode" / "context-layer-plugin.ts"
BIG_TEXT = "x" * 300_000  # over Linux's 128 KiB limit for one environment variable

HARNESS = """
import { pathToFileURL } from "node:url"

const messages = [
  { info: { role: "user" }, parts: [
    { type: "text", text: "Please fix the login bug" }, { type: "file", url: "file:///a.png" } ] },
  { info: { role: "assistant" }, parts: [
    { type: "reasoning", text: "PRIVATE REASONING" },
    { type: "text", text: "x".repeat(Number(process.env.BIG_TEXT_LEN)) },
    { type: "tool", state: {} } ] },
  { info: { role: "assistant" }, parts: [ { type: "text", text: "IGNORED PART", ignored: true } ] },
]
const calls = [], logs = []
const client = {
  session: { messages: async (options) => { calls.push(options); return { data: messages } } },
  app: { log: async ({ body }) => { logs.push(body) } },
}
const mod = await import(pathToFileURL(process.argv[2]).href)
const hooks = await mod.ContextLayerPlugin({ client, directory: process.env.PROJECT_DIR })
await hooks.event({ event: { type: "message.updated", properties: { sessionID: "ses_other" } } })
await hooks.event({ event: { type: "session.idle", properties: { sessionID: "ses_1" } } })
const output = { context: [] }
await hooks["experimental.session.compacting"]({ sessionID: "ses_1" }, output)
console.log(JSON.stringify({ exports: Object.keys(mod), calls, logs, context: output.context }))
"""

FAKE_CHECKPOINT = """
import { readFileSync, writeFileSync } from "node:fs"
const args = process.argv.slice(2)
const file = args[args.indexOf("--transcript-file") + 1]
writeFileSync(process.env.RECORD_DIR + "/checkpoint.json", JSON.stringify(
  { args, cwd: process.cwd(), file, transcript: readFileSync(file, "utf-8") }))
console.log("checkpoint ok")
"""

FAKE_SAVE_BEFORE_COMPACT = """
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
file = args[args.index("--transcript-file") + 1]
Path(os.environ["RECORD_DIR"], "compact.json").write_text(json.dumps({
    "args": args, "cwd": os.getcwd(), "file": file,
    "transcript": Path(file).read_text(encoding="utf-8"),
    "session": os.environ.get("CONTEXT_LAYER_SESSION_ID"),
}), encoding="utf-8")
print("saved")
"""


def _typescript_runtime(tmp_path: Path) -> list[str] | None:
    """A command that runs TypeScript: Bun, or Node with built-in type stripping."""
    if bun := shutil.which("bun"):
        return [bun]
    node = shutil.which("node")
    if not node:
        return None
    # Some distro builds of Node accept the flag but lack TypeScript support.
    probe_file = tmp_path / "probe.ts"
    probe_file.write_text("const n: number = 1\nconsole.log(n)\n", encoding="utf-8")
    command = [node, "--experimental-strip-types", "--no-warnings"]
    probe = subprocess.run([*command, str(probe_file)], capture_output=True, text=True, timeout=30)
    return command if probe.returncode == 0 else None


def test_plugin_hands_full_transcript_to_both_hooks(tmp_path):
    runtime = _typescript_runtime(tmp_path)
    if not runtime or not shutil.which("node"):
        pytest.skip("needs Node (the plugin runs the checkpoint with it) and Bun or "
                    "Node 22.6+ with TypeScript support to load the plugin")

    project, records, fake_dir = tmp_path / "project", tmp_path / "records", tmp_path / "cl"
    project.mkdir()
    records.mkdir()
    (fake_dir / "adapters" / "opencode").mkdir(parents=True)
    (fake_dir / "adapters" / "opencode" / "save_before_compact.py").write_text(
        FAKE_SAVE_BEFORE_COMPACT, encoding="utf-8")
    (tmp_path / "checkpoint.mjs").write_text(FAKE_CHECKPOINT, encoding="utf-8")
    (tmp_path / "harness.mjs").write_text(HARNESS, encoding="utf-8")

    env = {
        **os.environ,
        "CONTEXT_LAYER_CHECKPOINT_JS": str(tmp_path / "checkpoint.mjs"),
        "CONTEXT_LAYER_PYTHON": sys.executable,
        "CONTEXT_LAYER_DIR": str(fake_dir),
        "RECORD_DIR": str(records),
        "PROJECT_DIR": str(project),
        "BIG_TEXT_LEN": str(len(BIG_TEXT)),
    }
    run = subprocess.run(
        [*runtime, str(tmp_path / "harness.mjs"), str(PLUGIN)],
        capture_output=True, text=True, timeout=120, env=env,
    )
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout.strip().splitlines()[-1])

    # OpenCode calls every export as a plugin, so there must be exactly one.
    assert result["exports"] == ["ContextLayerPlugin"]
    assert result["calls"] == [{"path": {"id": "ses_1"}}] * 2
    assert not [log for log in result["logs"] if log["level"] != "info"], result["logs"]
    assert len(result["context"]) == 1

    expected = "user: Please fix the login bug\nassistant: " + BIG_TEXT
    checkpoint = json.loads((records / "checkpoint.json").read_text(encoding="utf-8"))
    assert checkpoint["transcript"] == expected
    assert Path(checkpoint["cwd"]).resolve() == project.resolve()
    assert not Path(checkpoint["file"]).exists(), "temp transcript file was not removed"

    compact = json.loads((records / "compact.json").read_text(encoding="utf-8"))
    assert compact["transcript"] == expected
    assert compact["session"] == "ses_1"
    assert compact["args"][:2] == ["--cwd", str(project)]
    assert not Path(compact["file"]).exists()


def _load_save_before_compact():
    spec = importlib.util.spec_from_file_location(
        "save_before_compact", ROOT / "adapters" / "opencode" / "save_before_compact.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_save_before_compact_prefers_the_transcript_file(tmp_path, monkeypatch):
    module = _load_save_before_compact()
    transcript = tmp_path / "transcript.txt"
    transcript.write_text("  from the file  \n", encoding="utf-8")
    monkeypatch.setenv("CONTEXT_LAYER_TRANSCRIPT", "from the env")

    assert module._read_transcript(str(transcript)) == "from the file"
    assert module._read_transcript(None) == "from the env"
