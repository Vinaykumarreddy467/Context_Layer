/**
 * Context-layer plugin for OpenCode / OpenWork.
 *
 * Two hooks, one engine:
 *   1. The `session.idle` event - fires after every model response. Runs
 *      hooks/context-layer-checkpoint.js, which estimates transcript tokens
 *      and only saves a handoff when the threshold is crossed (proactive).
 *   2. `experimental.session.compacting` - fires right before OpenCode
 *      compacts. Runs the shared Python engine (save_before_compact.py)
 *      so nothing is lost at the limit (reactive safety net).
 *
 * The transcript is handed over in a temporary file, not an environment
 * variable: Linux caps one variable at 128 KiB and Windows the whole
 * environment at ~32K characters, far less than a transcript worth saving.
 *
 * Install: `python setup_mcp.py` in your project deploys this file to
 * `.opencode/plugins/context-layer.ts` with the paths below filled in.
 * No config registration needed. OpenCode calls every export of a plugin
 * file as a plugin, so this file exports only ContextLayerPlugin.
 *
 * Env: CONTEXT_LAYER_DIR (defaults to the context_layer checkout),
 *      CONTEXT_LAYER_CHECKPOINT_JS (defaults to the deployed hook),
 *      CONTEXT_LAYER_PYTHON (defaults to the context_layer venv python).
 */

import type { Plugin } from "@opencode-ai/plugin"
import { execFile } from "node:child_process"
import { mkdtemp, rm, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { promisify } from "node:util"

const CONTEXT_LAYER_DIR =
  process.env.CONTEXT_LAYER_DIR ?? "__CONTEXT_LAYER_DIR__"
const CHECKPOINT_JS =
  process.env.CONTEXT_LAYER_CHECKPOINT_JS ?? "__CHECKPOINT_JS__"
const CONTEXT_LAYER_PYTHON =
  process.env.CONTEXT_LAYER_PYTHON ?? "__CONTEXT_LAYER_PYTHON__"

const run = promisify(execFile)

/** "role: text" lines from the SDK's session messages ({ info, parts }[]); text parts only. */
function transcriptText(messages: any[]): string {
  return messages
    .map((message) => {
      const text = (message?.parts ?? [])
        .filter((part: any) => part?.type === "text" && typeof part.text === "string" && !part.ignored)
        .map((part: any) => part.text.trim())
        .filter(Boolean)
        .join("\n")
      return text ? `${message?.info?.role ?? "unknown"}: ${text}` : ""
    })
    .filter(Boolean)
    .join("\n")
}

/** Run fn with the transcript written to a private temp file, removed afterwards. */
async function withTranscriptFile<T>(transcript: string, fn: (file: string) => Promise<T>): Promise<T> {
  const dir = await mkdtemp(join(tmpdir(), "context-layer-"))
  try {
    const file = join(dir, "transcript.txt")
    await writeFile(file, transcript, { encoding: "utf-8", mode: 0o600 })
    return await fn(file)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
}

export const ContextLayerPlugin: Plugin = async ({ client, directory }) => {
  const projectDir = directory ?? process.cwd()
  let checkpointRunning = false

  async function log(level: "info" | "warn" | "error", message: string, extra: Record<string, unknown>) {
    try {
      await client.app.log({ body: { service: "context-layer", level, message, extra } })
    } catch {
      // Logging must never break the session either.
    }
  }

  async function transcriptFor(sessionID: string): Promise<string> {
    try {
      const response: any = await client.session.messages({ path: { id: sessionID } })
      if (response?.error || !Array.isArray(response?.data)) {
        await log("warn", "could not read session messages", { error: String(response?.error) })
        return ""
      }
      return transcriptText(response.data)
    } catch (err) {
      await log("warn", "could not read session messages", { error: String(err) })
      return ""
    }
  }

  return {
    event: async ({ event }) => {
      if (event.type !== "session.idle" || checkpointRunning) return
      const sessionID = (event as any).properties?.sessionID
      if (!sessionID) return
      // One checkpoint at a time: a slow save must not start a second one.
      checkpointRunning = true
      try {
        const transcript = await transcriptFor(sessionID)
        if (!transcript.trim()) return
        const { stdout } = await withTranscriptFile(transcript, (file) =>
          run("node", [CHECKPOINT_JS, "--transcript-file", file], { cwd: projectDir }))
        if (stdout.trim()) await log("info", "checkpoint result", { result: stdout })
      } catch (err) {
        // Never block the session on our failure.
        await log("error", "checkpoint failed", { error: String(err) })
      } finally {
        checkpointRunning = false
      }
    },

    "experimental.session.compacting": async (input, output) => {
      const transcript = await transcriptFor(input.sessionID)
      if (!transcript.trim()) return
      try {
        const { stdout } = await withTranscriptFile(transcript, (file) =>
          run(CONTEXT_LAYER_PYTHON, [
            join(CONTEXT_LAYER_DIR, "adapters", "opencode", "save_before_compact.py"),
            "--cwd", projectDir, "--transcript-file", file,
          ], { cwd: CONTEXT_LAYER_DIR, env: { ...process.env, CONTEXT_LAYER_SESSION_ID: input.sessionID } }))
        output.context.push(
          `\n## Context Layer\nA detailed handoff for this task was saved outside OpenCode's own memory (project: ${projectDir}).\n`
        )
        await log("info", "handoff saved before compaction", { result: stdout })
      } catch (err) {
        await log("error", "failed to save handoff before compaction", { error: String(err) })
      }
    },
  }
}
