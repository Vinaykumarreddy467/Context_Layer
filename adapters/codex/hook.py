"""Codex / Claude Code lifecycle adapter for loading and saving Context Layer handoffs.

Codex and Claude Code both pass one JSON event on stdin (hook_event_name,
cwd, transcript_path, session_id) and accept the same SessionStart
hookSpecificOutput.additionalContext reply. SessionStart injects the latest
saved context; PreCompact and SessionEnd capture the session transcript;
PostCompact (Claude Code) stores the summary the model itself just wrote,
which is the best handoff available. Hook errors are logged and never
prevent the client from continuing.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

import context_layer as cl  # noqa: E402
from context_layer import auto_handoff, compact_summary, export_capsule as capsule  # noqa: E402
from context_layer import project_identity  # noqa: E402
from context_layer.log import configure_logging  # noqa: E402

log = configure_logging("hook")

LEDGER_NUDGE = (
    "Context Layer: when you settle a decision, or an approach fails, record it with the "
    "record_decision tool (task_slug: {slug}; kind \"decision\" or \"dead_end\", with the why) "
    "so later sessions don't relitigate or retry it."
)


def _git_branch(cwd: str) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return result.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _read_transcript(transcript_path: str | None) -> str:
    """Extract message text from a Codex or Claude Code JSONL transcript defensively.

    Codex nests messages under "payload", Claude Code under "message". Codex
    documents transcript_path as a convenience field whose wire format may
    change, so unknown records and content blocks are ignored safely.
    """
    if not transcript_path:
        return ""
    path = Path(transcript_path).expanduser()
    if not path.is_file():
        return ""

    messages: list[str] = []
    with path.open("r", encoding="utf-8") as transcript_file:
        for raw_line in transcript_file:
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                messages.append(line)
                continue
            if not isinstance(entry, dict):
                continue

            payload = entry.get("payload") or entry.get("message") or entry
            if not isinstance(payload, dict):
                continue
            role = payload.get("role") or entry.get("role")
            if role not in {"user", "assistant"}:
                continue
            content = payload.get("content", "")
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = "\n".join(
                    block.get("text", "")
                    for block in content
                    if isinstance(block, dict)
                    and block.get("type") in {"text", "input_text", "output_text"}
                    and isinstance(block.get("text"), str)
                )
            else:
                text = ""
            if text.strip():
                messages.append(f"{role}: {text.strip()}")
    return "\n".join(messages)


async def _latest_handoff_id(task_slug: str) -> str | None:
    db = await cl._connect()
    try:
        result = await db.query(
            "SELECT id, timestamp FROM handoff WHERE task_slug = $slug "
            "ORDER BY timestamp DESC LIMIT 1;",
            {"slug": task_slug},
        )
        rows = result[0] if result else []
        return str(rows[0]["id"]) if rows else None
    finally:
        await db.close()


async def _session_start(task_slug: str) -> None:
    context = await cl.get_current_context(task_slug)
    sections = context.get("sections", []) if context else []
    saved = "\n\n".join(
        section.get("content", "") for section in sections if section.get("content")
    ).strip()
    parts = ["Relevant Context Layer handoff for this project:\n\n" + saved] if saved else []
    parts.append(LEDGER_NUDGE.format(slug=task_slug))
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": "\n\n".join(parts),
        }
    }))


async def _save_handoff(payload: dict, cwd: str, task_slug: str) -> None:
    transcript = _read_transcript(payload.get("transcript_path"))
    if not transcript.strip():
        return
    previous_id = await _latest_handoff_id(task_slug)
    handoff = await auto_handoff.summarize_and_store(
        transcript=transcript,
        task_slug=task_slug,
        git_branch=_git_branch(cwd),
        continues_from_id=previous_id,
        platform_session_id=payload.get("session_id"),
    )
    if handoff.get("error"):
        raise RuntimeError(handoff["error"])
    log.info("saved handoff %s on %s (task=%s)", handoff.get("id"),
             payload.get("hook_event_name"), task_slug)
    await capsule.sync_capsule(task_slug, cwd)


async def _save_compact_summary(payload: dict, cwd: str, task_slug: str) -> None:
    """Store the client's compaction summary as a distilled handoff; its pitfalls go to the ledger."""
    text = payload.get("compact_summary") or ""
    if not text.strip():
        return
    parsed = compact_summary.parse(text)
    handoff = await cl.create_handoff(
        task_slug=task_slug,
        git_branch=_git_branch(cwd),
        decisions=parsed["decisions"],
        next_steps=parsed["next_steps"],
        raw_content=compact_summary.strip_wrapper(text),
        summary=parsed["summary"],
        token_count=len(text) // 4,
        # Chains to the PreCompact handoff that holds the raw transcript.
        continues_from_id=await _latest_handoff_id(task_slug),
        platform_session_id=payload.get("session_id"),
        compacted=True,
    )
    recorded = await auto_handoff.record_ledger(
        task_slug, parsed["decisions"], handoff["id"], parsed["dead_ends"])
    log.info("saved compaction summary as handoff %s with %d ledger entries (task=%s)",
             handoff.get("id"), recorded, task_slug)
    await capsule.sync_capsule(task_slug, cwd)


async def main() -> None:
    payload = json.load(sys.stdin)
    cwd = payload.get("cwd") or os.getcwd()
    task_slug = project_identity.resolve_task_slug(cwd)
    event = payload.get("hook_event_name")

    if event == "SessionStart":
        await _session_start(task_slug)
    elif event in {"PreCompact", "SessionEnd"}:
        await _save_handoff(payload, cwd, task_slug)
    elif event == "PostCompact":
        await _save_compact_summary(payload, cwd, task_slug)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        # Clients often hide hook stderr; the log file keeps the traceback.
        log.exception("context-layer hook failed (non-blocking)")
        sys.exit(0)
