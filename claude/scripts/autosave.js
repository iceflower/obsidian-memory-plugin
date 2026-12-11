#!/usr/bin/env node
"use strict";

// PreCompact / SessionEnd hook: write a NON-canonical session draft into
// {privateRoot}/session-drafts/ from the transcript, so context isn't lost.
// Never edits canonical memory, shared memory, or wiki/. Review drafts with /obsidian-memory:session-summary.

const fs = require("fs");
const path = require("path");
const { execFileSync } = require("child_process");
const { loadSettings, parseJson, readStdin, runtimeRoot, shortHash, today, toolEnv, writeAtomic } = require("./lib");

const AUTO_APPLY_INTERVAL_MS = 10 * 60 * 1000;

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
    `agent_id: ${JSON.stringify(String(S.agentId))}`,
    `session_id: ${JSON.stringify(String(meta.sessionId || "unknown"))}`,
    `session_date: ${day}`,
    `updated: ${now}`,
    `trigger: ${JSON.stringify(String(meta.trigger || ""))}`,
    `cwd: ${JSON.stringify(String(t.cwd || meta.cwd || ""))}`,
    t.branch ? `branch: ${JSON.stringify(String(t.branch))}` : null,
    `transcript: ${JSON.stringify(String(meta.transcript || ""))}`,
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
function saveDraft(S, meta, t, options = {}) {
  if (!S.vaultExists || !t.prompts.length) return "";
  fs.mkdirSync(S.draftRoot, { recursive: true });
  const sid = shortHash(S.agentId, String(meta.sessionId || meta.transcript || "unknown"));
  const target = path.join(S.draftRoot, `draft-${today()}-${S.agentId}-${sid}.md`);
  if (fs.existsSync(target) && !/^status:\s*draft\s*$/m.test(fs.readFileSync(target, "utf8"))) return "";
  writeAtomic(target, render(S, meta, t));
  if (!options.skipAutoApply) maybeAutoApply(S);
  return target;
}

// Opt-in (config `autoApply.enabled: true`): after a draft is saved, let auto_apply.py apply the
// policy-eligible proposals / lesson activations. Throttled so per-turn hooks (Antigravity Stop)
// do not run it every turn. Never throws: a failed run only leaves a note on stderr.
function maybeAutoApply(S, { force = false } = {}) {
  if (!S.autoApply || S.autoApply.enabled !== true) return "";
  const script = path.join(S.vaultPath, S.sharedName || "12-shared", "scripts", "auto_apply.py");
  if (!fs.existsSync(script)) return "";
  const marker = path.join(runtimeRoot(S.vaultPath), "auto-apply", `last-run-${S.agentId}`);
  try {
    if (!force && Date.now() - fs.statSync(marker).mtimeMs < AUTO_APPLY_INTERVAL_MS) return "";
  } catch {}
  try {
    fs.mkdirSync(path.dirname(marker), { recursive: true });
    fs.writeFileSync(marker, new Date().toISOString(), "utf8");
    const out = execFileSync(S.python, [script, "--vault", S.vaultPath, "--agent-id", S.agentId, "run", "--json"], {
      cwd: S.vaultPath,
      encoding: "utf8",
      timeout: 15000,
      env: toolEnv(S),
      stdio: ["ignore", "pipe", "pipe"],
    });
    const result = parseJson(out, {});
    const applied = (result.applied || []).length;
    if (applied) process.stderr.write(`obsidian-memory: auto-apply applied ${applied} proposal(s) — see \`auto_apply.py audit\`\n`);
    return out;
  } catch (e) {
    process.stderr.write(`obsidian-memory auto-apply: ${String(e.message || e).split("\n")[0]}\n`);
    return "";
  }
}

function main() {
  const input = parseJson(readStdin());
  const S = loadSettings();
  if (!S.vaultExists || !input.transcript_path) return;

  const t = parseTranscript(input.transcript_path);
  const isEnd = input.hook_event_name === "SessionEnd";
  if (isEnd && t.prompts.length < MIN_PROMPTS_FOR_SESSION_END && t.files.size === 0) return;
  const trigger = isEnd ? `session-end (${input.reason || "other"})` : `precompact (${input.trigger || "auto"})`;
  const target = saveDraft(S, { sessionId: input.session_id, trigger, cwd: input.cwd, transcript: input.transcript_path }, t, { skipAutoApply: isEnd });
  if (target) process.stderr.write(`obsidian-memory: session draft saved → ${target}\n`);
}

module.exports = { MIN_PROMPTS_FOR_SESSION_END, clip, maybeAutoApply, saveDraft };

if (require.main === module) {
  try {
    main();
  } catch (e) {
    process.stderr.write(`obsidian-memory autosave: ${e.message}\n`);
  }
}
