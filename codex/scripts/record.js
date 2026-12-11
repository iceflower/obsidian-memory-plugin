#!/usr/bin/env node
"use strict";

// Session draft recorder for Codex. Codex documents its transcript format as unstable, so instead of
// parsing it this hook keeps its own small per-session log from hook events:
//   prompt     (UserPromptSubmit) → user prompt
//   tool       (PostToolUse)      → Bash command / apply_patch files; after `git push`, a memory reminder
//   stop       (Stop)             → last assistant message, refresh the draft
//   precompact (PreCompact)       → refresh the draft
//   end        (SessionEnd)       → refresh the draft, drop the log
// Drafts are non-canonical (12-<agentId>/session-drafts/), one per session per day, left alone once reviewed.

const fs = require("fs");
const os = require("os");
const path = require("path");
const { core, out, patchPaths, readStdinJson } = require("./_runtime");

const mode = process.argv[2] || "";

function logFile(sessionId) {
  const uid = typeof process.getuid === "function" ? process.getuid() : "local";
  const dir = process.env.PLUGIN_DATA || process.env.CLAUDE_PLUGIN_DATA || path.join(os.tmpdir(), `obsidian-memory-codex-${uid}`);
  return path.join(dir, "sessions", `${String(sessionId || "unknown").replace(/[^\w-]/g, "")}.json`);
}

function load(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return { prompts: [], files: [], commands: [], lastAssistant: "", cwd: "" };
  }
}

function save(file, log) {
  const dir = path.dirname(file);
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  const tmp = path.join(dir, `.${path.basename(file)}.tmp-${process.pid}-${Date.now()}-${Math.random().toString(16).slice(2)}`);
  try {
    fs.writeFileSync(tmp, JSON.stringify(log), { encoding: "utf8", mode: 0o600 });
    fs.renameSync(tmp, file);
  } catch (err) {
    try {
      fs.unlinkSync(tmp);
    } catch {}
    throw err;
  }
}

function writeDraft(S, input, log, trigger, { requireThreshold = true, skipAutoApply = false } = {}) {
  const { MIN_PROMPTS_FOR_SESSION_END, saveDraft } = core("autosave.js");
  // Same threshold as Claude's SessionEnd: skip trivial sessions unless files were touched.
  if (requireThreshold && log.prompts.length < MIN_PROMPTS_FOR_SESSION_END && !log.files.length) return;
  const t = { prompts: log.prompts, files: new Set(log.files), commands: log.commands, lastAssistant: log.lastAssistant, cwd: log.cwd, branch: "" };
  saveDraft(S, { sessionId: input.session_id, trigger, cwd: input.cwd, transcript: input.transcript_path || "" }, t, { skipAutoApply });
}

function main() {
  const input = readStdinJson();
  const S = core("lib.js").loadSettings();
  if (!S.vaultExists) return mode === "stop" ? out({}) : undefined;
  const { clip } = core("autosave.js");
  const file = logFile(input.session_id);
  const log = load(file);
  if (input.cwd) log.cwd = input.cwd;

  if (mode === "prompt") {
    const text = String(input.prompt || "").trim();
    if (text) log.prompts.push(clip(text, 400));
    log.prompts = log.prompts.slice(-50);
    save(file, log);
    return;
  }
  if (mode === "tool") {
    const ti = input.tool_input || {};
    let reminder = "";
    if (input.tool_name === "Bash") {
      const command = Array.isArray(ti.command) ? ti.command.join(" ") : String(ti.command || "");
      if (command) log.commands.push(clip(command, 200));
      if (core("post-tool-use.js").isGitPush(command)) reminder = core("post-tool-use.js").reminder(S);
    } else if (input.tool_name === "apply_patch") {
      for (const p of patchPaths(ti.command || ti.patch || ti.input)) log.files.push(path.resolve(input.cwd || process.cwd(), p));
    }
    log.commands = log.commands.slice(-50);
    log.files = [...new Set(log.files)].slice(-80);
    save(file, log);
    if (reminder) out({ hookSpecificOutput: { hookEventName: "PostToolUse", additionalContext: reminder } });
    return;
  }
  if (mode === "stop") {
    if (input.last_assistant_message) log.lastAssistant = String(input.last_assistant_message);
    save(file, log);
    writeDraft(S, input, log, "stop (turn end)");
    out({}); // Stop expects JSON on stdout
    return;
  }
  if (mode === "precompact") {
    writeDraft(S, input, log, `precompact (${input.trigger || "auto"})`, { requireThreshold: false, skipAutoApply: false });
    return;
  }
  if (mode === "end") {
    writeDraft(S, input, log, `session-end (${input.reason || "other"})`, { requireThreshold: true, skipAutoApply: true });
    fs.rmSync(file, { force: true });
  }
}

try {
  main();
} catch (e) {
  process.stderr.write(`obsidian-memory record: ${e.message}\n`);
  if (mode === "stop") out({});
}
