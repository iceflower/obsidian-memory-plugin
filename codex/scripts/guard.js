#!/usr/bin/env node
"use strict";

// PreToolUse(Bash|apply_patch) hook: protect memory isolation (other agents' private folders,
// append-only decisions, RAW originals, plugin-managed shared tools).
//
// Codex does not support permissionDecision "ask" in PreToolUse (the hook is marked failed and the
// tool runs anyway), so protected paths are DENIED with a reason. No output = no opinion.

const path = require("path");
const { core, out, patchPaths, readStdinJson } = require("./_runtime");

function check(input) {
  const S = core("lib.js").loadSettings();
  if (!S.vaultExists) return null;
  const { decide } = core("guard.js");
  const cwd = input.cwd || process.cwd();
  const ti = input.tool_input || {};
  if (input.tool_name === "Bash") {
    const command = Array.isArray(ti.command) ? ti.command.join(" ") : String(ti.command || "");
    return decide({ tool_name: "Bash", tool_input: { command }, cwd }, S);
  }
  if (input.tool_name === "apply_patch") {
    for (const p of patchPaths(ti.command || ti.patch || ti.input)) {
      const reason = decide({ tool_name: "Write", tool_input: { file_path: path.resolve(cwd, p) }, cwd }, S);
      if (reason) return reason;
    }
  }
  return null;
}

try {
  const reason = check(readStdinJson());
  if (reason) {
    out({
      hookSpecificOutput: {
        hookEventName: "PreToolUse",
        permissionDecision: "deny",
        permissionDecisionReason:
          `[obsidian-memory] ${reason} ` +
          "If the user explicitly asked for exactly this change, explain the block and let them make it themselves or disable the obsidian-memory hook in /hooks.",
      },
    });
  }
} catch (e) {
  process.stderr.write(`obsidian-memory guard: ${e.message}\n`);
}
