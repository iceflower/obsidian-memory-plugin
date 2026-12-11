#!/usr/bin/env node
"use strict";

// PreToolUse(Write|Edit|MultiEdit|NotebookEdit|Bash) hook: protect memory isolation.
//   - other agents' private roots (12-<other>/)  → ask
//   - shared memory_decisions.md (append-only)    → ask (use `memory.js decision` instead)
//   - existing RAW originals (raw-sources/pdfs, 00 RAW INBOX) → ask (never overwrite RAW)
//   - shared tool scripts (12-shared/scripts|graph/*.py) → ask (plugin-managed)
//   - cross-device lease records (12-shared/locks/)  → ask (use vault_lock.py / memory_activity claim)
//   - the plugin config file (obsidian-memory.json) → ask (it holds the opt-in autoApply policy)
// Bash: asks only when the command looks like a write AND names a protected path
// (reads like cat/grep/ls pass; the memory.js CLI is the sanctioned writer and passes).
// Everything else passes through untouched.

const fs = require("fs");
const path = require("path");
const { expandHome, isInside, loadSettings, parseJson, readStdin } = require("./lib");

function realish(p) {
  // Resolve symlinks on the deepest existing ancestor so /private/var vs /var etc. compare correctly.
  let cur = path.resolve(p);
  const tail = [];
  while (!fs.existsSync(cur) && path.dirname(cur) !== cur) {
    tail.unshift(path.basename(cur));
    cur = path.dirname(cur);
  }
  try {
    cur = fs.realpathSync(cur);
  } catch {}
  return path.join(cur, ...tail);
}

function pathReason(target, S) {
  if (S.configFile && target === realish(S.configFile)) {
    return "The obsidian-memory config holds the opt-in `autoApply` policy (automatic canonical writes). Change it only on an explicit user request.";
  }
  const vault = realish(S.vaultPath);
  if (!isInside(target, vault)) return null;

  const relParts = path.relative(vault, target).split(path.sep);
  const top = relParts[0];
  if (/^12-/.test(top) && top !== S.sharedName && top !== S.privateName) {
    return `\`${top}/\` is another agent's private memory (memory isolation). Edit it only on an explicit user request.`;
  }
  if (relParts[0] === "raw-sources" && ["pdfs", "00 RAW INBOX"].includes(relParts[1]) && fs.existsSync(target)) {
    return `RAW originals (${relParts.slice(0, 2).join("/")}/) are never overwritten. Same name with different content → quarantine/report (wiki/AGENTS.md).`;
  }
  if (relParts[0] === "12-shared" && ["scripts", "graph"].includes(relParts[1]) && target.endsWith(".py")) {
    return "Shared tool scripts in 12-shared are plugin-managed (`memory.js setup --apply --update-tools`). Editing them affects every agent using this vault.";
  }
  if (relParts[0] === "12-shared" && relParts[1] === "locks") {
    return "12-shared/locks/ holds cross-device lease records. Change them only through `vault_lock.py` or `memory_activity claim/complete`, never by hand.";
  }
  if (target === path.join(realish(S.sharedRoot), "memory_decisions.md")) {
    return `memory_decisions.md is an append-only shared log. Add new decisions with \`node "${S.cli}" decision "..."\`; changing or superseding an existing decision needs user approval.`;
  }
  if (target === path.join(realish(S.sharedRoot), "wiki_promote_state.jsonl")) {
    return "wiki_promote_state.jsonl tracks memory-to-wiki promotion state. Modify it only via `wiki_promote.py` / `promotion.py` with explicit user approval for `--apply`.";
  }
  return null;
}

// Redirections, in-place editors, file-moving commands and script-level writes.
const WRITE_PATTERN =
  /(^|[^<>&0-9])>>?(?!&)|\btee\b|\b(sed|perl)\b[^|;&]*\s-[a-zA-Z]*i|\b(rm|mv|cp|touch|truncate|dd|ln|rsync|install|unlink)\b|open\([^)]*['"][wax+]|write_text|writeFile|appendFile|\.write\(/;
const PROMOTE_STATE_APPLY_RE =
  /(?:\bmemory\.js["']?\s+(?:op\s+wiki_promote|promote)\s+mark\b|\bwiki_promote\.py["']?\s+mark\b)[^;\n|&]*\s--apply\b/;

function bashCandidates(command, bases) {
  const raw = [];
  for (const m of command.matchAll(/"([^"]+)"|'([^']+)'/g)) raw.push(m[1] || m[2]);
  raw.push(...(command.match(/[^\s'"`;|&<>()=]+/g) || []));
  const out = new Set();
  for (const c of raw) {
    if (!c.includes("/") && !/^12-|memory_decisions\.md|wiki_promote_state\.jsonl|^raw-sources/.test(c)) continue;
    const p = expandHome(c.replace(/\\/g, "").trim());
    if (path.isAbsolute(p)) out.add(realish(p));
    else for (const b of bases) out.add(realish(path.resolve(b, p)));
  }
  return [...out];
}

function decideBash(input, S) {
  const command = String((input.tool_input || {}).command || "");
  if (!command) return null;
  if (PROMOTE_STATE_APPLY_RE.test(command)) {
    const reason = pathReason(path.join(realish(S.sharedRoot), "wiki_promote_state.jsonl"), S);
    if (reason) return `[Bash] ${reason}`;
  }
  if (!WRITE_PATTERN.test(command)) return null;
  if (/memory\.js["']?\s+(done|focus|decision|correction|backlog|search|status|setup|promote)\b/.test(command) && !/[>|]|\b(rm|mv|cp|sed|tee)\b/.test(command) && !/\s--apply\b/.test(command)) return null;
  const cwd = input.cwd || process.cwd();
  const bases = [cwd, ...[...command.matchAll(/\bcd\s+("[^"]+"|'[^']+'|[^\s;&|]+)/g)].map((m) => path.resolve(cwd, expandHome(m[1].replace(/^["']|["']$/g, ""))))];
  for (const target of bashCandidates(command, bases)) {
    const reason = pathReason(target, S);
    if (reason) return `[Bash] ${reason}`;
  }
  return null;
}

function decide(input, S) {
  if (!S.vaultExists) return null;
  if (input.tool_name === "Bash") return decideBash(input, S);
  const ti = input.tool_input || {};
  const fp = ti.file_path || ti.notebook_path;
  if (!fp) return null;
  return pathReason(realish(expandHome(fp)), S);
}

// Normalized input: { tool_name: "Bash" | <write tool>, tool_input: { command } | { file_path }, cwd }
module.exports = { decide, pathReason, realish };

if (require.main === module) {
  try {
    const input = parseJson(readStdin());
    const reason = decide(input, loadSettings());
    if (reason) {
      process.stdout.write(
        JSON.stringify({
          hookSpecificOutput: { hookEventName: "PreToolUse", permissionDecision: "ask", permissionDecisionReason: reason },
        })
      );
    }
  } catch (e) {
    process.stderr.write(`obsidian-memory guard: ${e.message}\n`);
  }
}
