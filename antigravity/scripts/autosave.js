#!/usr/bin/env node
"use strict";

// Stop hook: Antigravity has no PreCompact/SessionEnd, so at the end of each turn the session draft
// in 12-<agentId>/session-drafts/ is refreshed from the transcript (one per conversation per day,
// non-canonical, left alone once reviewed). Never blocks the stop.

const fs = require("fs");
const { argValue, core, out, readStdinJson } = require("./_runtime");

const WRITE_TOOLS = /^(write_file|write_to_file|create_file|edit_file|replace_file_content|multi_replace_file_content|delete_file|move_file|edit_notebook)$/;

function parseTranscript(file) {
  const { clip } = core("autosave.js");
  const t = { prompts: [], files: new Set(), commands: [], lastAssistant: "", cwd: "", branch: "" };
  let raw = "";
  try {
    raw = fs.readFileSync(file, "utf8");
  } catch {
    return t;
  }
  for (const line of raw.split("\n")) {
    if (!line.trim()) continue;
    let e;
    try {
      e = JSON.parse(line);
    } catch {
      continue;
    }
    if (e.type === "USER_INPUT" && e.source === "USER_EXPLICIT" && typeof e.content === "string") {
      const m = e.content.match(/<USER_REQUEST>\s*([\s\S]*?)\s*<\/USER_REQUEST>/);
      const text = (m ? m[1] : e.content).trim();
      if (text) t.prompts.push(clip(text, 400));
    }
    if (e.type === "PLANNER_RESPONSE") {
      if (typeof e.content === "string" && e.content.trim()) t.lastAssistant = e.content;
      for (const c of e.tool_calls || []) {
        const args = {};
        for (const [k, v] of Object.entries(c.args || {})) args[k] = argValue(v);
        if (WRITE_TOOLS.test(c.name)) {
          const p = args.Path || args.TargetFile || args.AbsolutePath || args.FilePath;
          if (p) t.files.add(String(p));
        }
        if (c.name === "run_command" && args.CommandLine) {
          t.commands.push(clip(args.CommandLine, 200));
          if (args.Cwd) t.cwd = String(args.Cwd);
        }
      }
    }
  }
  return t;
}

try {
  const input = readStdinJson();
  const S = core("lib.js").loadSettings();
  if (S.vaultExists && input.transcriptPath) {
    const { MIN_PROMPTS_FOR_SESSION_END, saveDraft } = core("autosave.js");
    const t = parseTranscript(input.transcriptPath);
    // Same threshold as Claude's SessionEnd: skip trivial sessions unless files were touched.
    if (t.prompts.length >= MIN_PROMPTS_FOR_SESSION_END || t.files.size > 0) {
      const cwd = (input.workspacePaths || [])[0] || "";
      saveDraft(S, { sessionId: input.conversationId, trigger: "stop (turn end)", cwd, transcript: input.transcriptPath }, { ...t, cwd: cwd || t.cwd });
    }
  }
} catch (e) {
  process.stderr.write(`obsidian-memory autosave: ${e.message}\n`);
}
out({ decision: "stop" });
