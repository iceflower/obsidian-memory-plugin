#!/usr/bin/env node
"use strict";

// PreToolUse hook: protect memory isolation (other agents' private folders, append-only decisions,
// RAW originals, plugin-managed shared tools).
//
// Antigravity treats an empty or missing decision as a DENY, so this hook always answers:
//   "ask"       → normal permission flow (respects allow-rules, modes and the "Always Allow" cache)
//   "force_ask" → always prompt, with the reason, when a protected vault path is involved

const { argValue, core, out, readStdinJson } = require("./_runtime");

const PATH_KEY = /^(path|targetfile|absolutepath|filepath|file_path|file|target|destination|destinationpath|source|sourcepath|notebookpath)$/i;

function patchPaths(patch) {
  const paths = [];
  for (const m of String(patch || "").matchAll(/^\*\*\* (?:Add File|Update File|Delete File|Move to):\s*(.+?)\s*$/gm)) {
    if (m[1]) paths.push(m[1].trim());
  }
  return paths;
}

function check(input) {
  const { loadSettings } = core("lib.js");
  const { decide } = core("guard.js");
  const S = loadSettings();
  if (!S.vaultExists) return null;
  const call = input.toolCall || {};
  const args = {};
  for (const [k, v] of Object.entries(call.args || {})) args[k] = argValue(v);
  const workspace = (input.workspacePaths || [])[0] || process.cwd();

  if (call.name === "run_command") {
    const command = args.CommandLine || args.command || "";
    return decide({ tool_name: "Bash", tool_input: { command }, cwd: args.Cwd || workspace }, S);
  }
  if (call.name === "apply_patch") {
    const patchBody = args.patch || args.patchText || args.input || args.Patch || "";
    for (const p of patchPaths(patchBody)) {
      const reason = decide({ tool_name: "Write", tool_input: { file_path: p }, cwd: workspace }, S);
      if (reason) return reason;
    }
  }
  for (const [k, v] of Object.entries(args)) {
    if (!PATH_KEY.test(k) || typeof v !== "string" || !v.trim()) continue;
    const reason = decide({ tool_name: "Write", tool_input: { file_path: v }, cwd: workspace }, S);
    if (reason) return reason;
  }
  return decide({ tool_name: call.name || "Write", tool_input: args, cwd: workspace }, S);
}

let reason = null;
try {
  reason = check(readStdinJson());
} catch (e) {
  process.stderr.write(`obsidian-memory guard: ${e.message}\n`);
}
out(reason ? { decision: "force_ask", reason: `[obsidian-memory] ${reason}` } : { decision: "ask" });
