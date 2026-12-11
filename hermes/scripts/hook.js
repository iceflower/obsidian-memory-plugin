#!/usr/bin/env node
"use strict";

// Bridge between the Hermes Python plugin (__init__.py) and the shared Node core.
// Hermes hooks are in-process Python callbacks, so the plugin calls this script with a mode and a
// JSON payload on stdin, and reads one JSON object from stdout:
//   context  {cwd}                                   → {context}   bounded memory context (first turn)
//   guard    {paths: [abs], command, cwd}             → {reason}    protected-path check (write_file/patch/terminal)
//   push     {command}                                → {reminder}  memory reminder after `git push`
//   draft    {session_id, cwd, trigger, log}          → {path}      refresh the session draft
// The session log (prompts, files, commands, last assistant message) is kept by the Python side.

const { core, out, readStdinJson } = require("./_runtime");

function guard(input, S) {
  const { decide } = core("guard.js");
  const cwd = input.cwd || process.cwd();
  if (input.command) return decide({ tool_name: "Bash", tool_input: { command: String(input.command) }, cwd }, S);
  for (const p of input.paths || []) {
    const reason = decide({ tool_name: "Write", tool_input: { file_path: p }, cwd }, S);
    if (reason) return reason;
  }
  return null;
}

function draft(input, S) {
  const { MIN_PROMPTS_FOR_SESSION_END, saveDraft } = core("autosave.js");
  const log = input.log || {};
  const prompts = log.prompts || [];
  const files = log.files || [];
  const requireThreshold = input.require_threshold !== false;
  // Same threshold as Claude's SessionEnd: skip trivial sessions unless files were touched.
  if (requireThreshold && prompts.length < MIN_PROMPTS_FOR_SESSION_END && !files.length) return "";
  const t = { prompts, files: new Set(files), commands: log.commands || [], lastAssistant: log.lastAssistant || "", cwd: log.cwd || input.cwd || "", branch: "" };
  return saveDraft(S, { sessionId: input.session_id, trigger: input.trigger || "turn end", cwd: input.cwd, transcript: "" }, t, {
    skipAutoApply: Boolean(input.skip_auto_apply),
  });
}

function main() {
  const mode = process.argv[2] || "";
  const input = readStdinJson();
  if (mode === "context") return out({ context: core("context.js").buildContext(input.cwd || process.cwd()) });
  const S = core("lib.js").loadSettings();
  if (!S.vaultExists) return out({});
  if (mode === "guard") return out({ reason: guard(input, S) });
  if (mode === "push") {
    const p = core("post-tool-use.js");
    return out({ reminder: p.isGitPush(input.command) ? p.reminder(S) : "" });
  }
  if (mode === "draft") return out({ path: draft(input, S) });
  throw new Error(`unknown mode: ${mode}`);
}

try {
  main();
} catch (e) {
  process.stderr.write(`obsidian-memory hook: ${e.message}\n`);
  out({ error: e.message });
}
