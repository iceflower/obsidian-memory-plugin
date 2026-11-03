#!/usr/bin/env node
"use strict";

// PreCompact / SessionEnd hook: write a NON-canonical session draft into
// {privateRoot}/session-drafts/ from the transcript, so context isn't lost.
// Never edits canonical memory, shared memory, or wiki/. Review drafts with /obsidian-memory:session-summary.

const fs = require("fs");
const path = require("path");
const { loadSettings, parseJson, readStdin, shortHash, today } = require("./lib");

const MIN_PROMPTS_FOR_SESSION_END = 3;

function textOf(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .filter((b) => b && b.type === "text" && typeof b.text === "string")
    .map((b) => b.text)
    .join("\n");
}

function isRealPrompt(entry) {
  if (entry.type !== "user" || entry.isMeta || entry.isCompactSummary) return false;
  const content = entry.message && entry.message.content;
  if (Array.isArray(content) && content.some((b) => b && b.type === "tool_result")) return false;
  const text = textOf(content).trim();
  if (!text) return false;
  return !/^<(command-|local-command|system-reminder|bash-|user-memory-input)/.test(text);
}

function clip(text, max) {
  const t = String(text).replace(/<system-reminder>[\s\S]*?<\/system-reminder>/g, "").replace(/\s+/g, " ").trim();
  return t.length > max ? `${t.slice(0, max)}…` : t;
}

function parseTranscript(transcriptPath) {
  const result = { prompts: [], files: new Set(), commands: [], lastAssistant: "", cwd: "", branch: "" };
  let raw = "";
  try {
    raw = fs.readFileSync(transcriptPath, "utf8");
  } catch {
    return result;
  }
  for (const line of raw.split("\n")) {
    if (!line.trim()) continue;
    const entry = parseJson(line, null);
    if (!entry) continue;
    if (entry.cwd) result.cwd = entry.cwd;
    if (entry.gitBranch && entry.gitBranch !== "HEAD") result.branch = entry.gitBranch;
    if (isRealPrompt(entry)) result.prompts.push(clip(textOf(entry.message.content), 400));
    if (entry.type === "assistant" && entry.message && Array.isArray(entry.message.content)) {
      for (const b of entry.message.content) {
        if (b.type === "text" && b.text && b.text.trim()) result.lastAssistant = b.text;
        if (b.type !== "tool_use" || !b.input) continue;
        if (["Write", "Edit", "MultiEdit", "NotebookEdit"].includes(b.name)) {
          const fp = b.input.file_path || b.input.notebook_path;
          if (fp) result.files.add(fp);
        }
        if (b.name === "Bash" && b.input.command) result.commands.push(clip(b.input.command, 200));
      }
    }
  }
  return result;
}

// meta: { sessionId, trigger, cwd, transcript }
function render(S, meta, t) {
  const now = new Date().toISOString();
  const day = today();
  const prompts = t.prompts.slice(-12);
  const list = (items, fmt) => (items.length ? items.map(fmt).join("\n") : "- (none)");
  return [
    "---",
    `type: session-draft`,
    `status: draft`,
    `canonical: false`,
    `agent_id: ${S.agentId}`,
    `session_id: ${meta.sessionId || "unknown"}`,
    `session_date: ${day}`,
    `updated: ${now}`,
    `trigger: ${meta.trigger}`,
    `cwd: "${t.cwd || meta.cwd || ""}"`,
    t.branch ? `branch: "${t.branch}"` : null,
    `transcript: "${meta.transcript || ""}"`,
    "tags:",
    "  - memory",
    "  - session-draft",
    "---",
    "",
    `> Autosaved draft — not canonical memory until reviewed with ${S.summaryHint}.`,
    "",
    `## User Prompts (last ${prompts.length} of ${t.prompts.length})`,
    "",
    list(prompts, (p) => `- ${p}`),
    "",
    "## Files Touched",
    "",
    list([...t.files].slice(-40), (f) => `- \`${f}\``),
    "",
    "## Commands (last 15)",
    "",
    list(t.commands.slice(-15), (c) => `- \`${c.replace(/`/g, "'")}\``),
    "",
    "## Last Assistant Message",
    "",
    clip(t.lastAssistant, 1500) || "(none)",
    "",
  ]
    .filter((l) => l !== null)
    .join("\n");
}

// One draft per session per day; refreshed unless it was already reviewed. Returns the path or "".
function saveDraft(S, meta, t) {
  if (!S.vaultExists || !t.prompts.length) return "";
  fs.mkdirSync(S.draftRoot, { recursive: true });
  const sid = meta.sessionId ? String(meta.sessionId).slice(0, 8) : shortHash(meta.transcript || "unknown");
  const target = path.join(S.draftRoot, `draft-${today()}-${S.agentId}-${sid}.md`);
  if (fs.existsSync(target) && !/^status:\s*draft\s*$/m.test(fs.readFileSync(target, "utf8"))) return "";
  fs.writeFileSync(target, render(S, meta, t), "utf8");
  return target;
}

function main() {
  const input = parseJson(readStdin());
  const S = loadSettings();
  if (!S.vaultExists || !input.transcript_path) return;

  const t = parseTranscript(input.transcript_path);
  if (input.hook_event_name === "SessionEnd" && t.prompts.length < MIN_PROMPTS_FOR_SESSION_END && t.files.size === 0) return;
  const trigger = input.hook_event_name === "SessionEnd" ? `session-end (${input.reason || "other"})` : `precompact (${input.trigger || "auto"})`;
  const target = saveDraft(S, { sessionId: input.session_id, trigger, cwd: input.cwd, transcript: input.transcript_path }, t);
  if (target) process.stderr.write(`obsidian-memory: session draft saved → ${target}\n`);
}

module.exports = { MIN_PROMPTS_FOR_SESSION_END, clip, saveDraft };

if (require.main === module) {
  try {
    main();
  } catch (e) {
    process.stderr.write(`obsidian-memory autosave: ${e.message}\n`);
  }
}
