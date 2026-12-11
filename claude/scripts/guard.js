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

function realishParent(p) {
  const abs = path.resolve(p);
  const parent = path.dirname(abs);
  if (parent === abs) return abs;
  return path.join(realish(parent), path.basename(abs));
}

function lstatExists(p) {
  try {
    fs.lstatSync(p);
    return true;
  } catch {
    return false;
  }
}

function routingMap(sharedRoot) {
  const file = path.join(realish(sharedRoot), "memory_routing.json");
  try {
    const parsed = JSON.parse(fs.readFileSync(file, "utf8"));
    return parsed && typeof parsed.agents === "object" && parsed.agents ? parsed.agents : {};
  } catch {
    return {};
  }
}

function pathReason(target, S) {
  if (S.configFile && (target === realish(S.configFile) || target === realishParent(S.configFile))) {
    return "The obsidian-memory config holds the opt-in `autoApply` policy (automatic canonical writes). Change it only on an explicit user request.";
  }
  const vault = realish(S.vaultPath);
  const lexVault = path.resolve(expandHome(S.vaultPath));
  const root = isInside(target, vault) ? vault : isInside(target, lexVault) ? lexVault : null;
  if (!root) return null;

  const sharedName = S.sharedName || "12-shared";
  const privateNorm = String(S.privateName || "").replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
  const canonicalTop = new Set(["12-shared", "wiki", "raw-sources", "templates", sharedName.toLowerCase()]);
  const ownPriv = realish(S.privateRoot);
  const ownPrivLex = path.resolve(expandHome(S.privateRoot));
  const inOwnPriv = isInside(target, ownPriv) || isInside(target, ownPrivLex);
  if (!inOwnPriv) {
    for (const [aid, info] of Object.entries(routingMap(S.sharedRoot))) {
      if (aid === S.agentId || !info || typeof info.vault_private_root !== "string") continue;
      const rawRel = info.vault_private_root.trim();
      if (!rawRel || path.isAbsolute(rawRel) || /^[A-Za-z]:[\\/]/.test(rawRel) || rawRel.includes("\\")) continue;
      const cleanRel = rawRel.replace(/^\/+|\/+$/g, "");
      const cleanParts = cleanRel.split("/").filter(Boolean);
      const topPart = (cleanParts[0] || "").toLowerCase();
      if (!cleanRel || !cleanParts.length || cleanParts.includes(".") || cleanParts.includes("..") || canonicalTop.has(topPart) || cleanRel.toLowerCase() === privateNorm.toLowerCase()) continue;
      const otherAbs = realish(path.resolve(vault, cleanRel));
      const otherLex = path.resolve(lexVault, cleanRel);
      if (isInside(target, otherAbs) || isInside(target, otherLex)) {
        return `\`${cleanRel}/\` belongs to another agent's private memory (${aid}; memory isolation). Edit it only on an explicit user request.`;
      }
    }
  }

  const relParts = path.relative(root, target).split(path.sep);
  const top = relParts[0];
  if (/^12-/.test(top) && top !== sharedName && top !== privateNorm && !inOwnPriv) {
    return `\`${top}/\` is another agent's private memory (memory isolation). Edit it only on an explicit user request.`;
  }
  if (relParts[0] === "raw-sources" && ["pdfs", "00 RAW INBOX"].includes(relParts[1]) && (fs.existsSync(target) || lstatExists(target))) {
    return `RAW originals (${relParts.slice(0, 2).join("/")}/) are never overwritten. Same name with different content → quarantine/report (wiki/AGENTS.md).`;
  }
  if ((relParts[0] === "12-shared" || relParts[0] === sharedName) && ["scripts", "graph"].includes(relParts[1]) && target.endsWith(".py")) {
    return `Shared tool scripts in ${relParts[0]} are plugin-managed (\`memory.js setup --apply --update-tools\`). Editing them affects every agent using this vault.`;
  }
  if ((relParts[0] === "12-shared" || relParts[0] === sharedName) && relParts[1] === "locks") {
    return `${relParts[0]}/locks/ holds cross-device lease records. Change them only through \`vault_lock.py\` or \`memory_activity claim/complete\`, never by hand.`;
  }
  if (target === path.join(realish(S.sharedRoot), "memory_decisions.md") || target === path.join(path.resolve(expandHome(S.sharedRoot)), "memory_decisions.md")) {
    return `memory_decisions.md is an append-only shared log. Add new decisions with \`node "${S.cli}" decision "..."\`; changing or superseding an existing decision needs user approval.`;
  }
  if (target === path.join(realish(S.sharedRoot), "wiki_promote_state.jsonl") || target === path.join(path.resolve(expandHome(S.sharedRoot)), "wiki_promote_state.jsonl")) {
    return "wiki_promote_state.jsonl tracks memory-to-wiki promotion state. Modify it only via `wiki_promote.py` / `promotion.py` with explicit user approval for `--apply`.";
  }
  return null;
}

// Redirections, in-place editors, file-moving commands and script-level writes.
const WRITE_PATTERN =
  /(^|[^<>&0-9])>>?(?!&)|\btee\b|\b(sed|perl|ruby)\b[^|;&]*\s-[a-zA-Z]*i|\b(sed|perl)\b[^|;&]*--in-place\b|\b(rm|rmdir|mv|cp|touch|truncate|dd|ln|rsync|install|unlink|chmod|chown|patch|shred)\b|\bgit\s+(?:rm|mv|restore|clean|apply|checkout\s+--)\b|open\([^)]*['"](?:[wax+]|r[bt]?\+|b?[wax])|write_text|write_bytes|writeFile|writeFileSync|appendFile|appendFileSync|unlinkSync|rmSync|renameSync|copyFileSync|cpSync|mkdirSync|\.write\(|Bun\.write\(|shutil\.(?:copy\w*|move|rmtree)|os\.(?:remove|unlink|rename|replace)|json\.dump\b/;
const PROMOTE_STATE_APPLY_RE =
  /(?:\bmemory\.js["']?\s+(?:op\s+wiki_promote|promote)\s+mark\b|\bwiki_promote\.py["']?\s+mark\b)[^;\n|&]*\s--apply(?:=|\b)/;
const APPROVAL_OR_AUTO_APPLY_RE =
  /\bMEMORY_OPERATOR_APPROVED\s*=\s*["']?1["']?(?=$|[\s;|&])|(?:\bpromotion\.py["']?|\bmemory\.js["']?\s+op\s+promotion)(?:\s+[^;\n|&]*)?\s+(?:approve|apply|reject)\b|(?:\bauto_apply\.py["']?|\bmemory\.js["']?\s+(?:auto-apply|op\s+auto_apply))(?:\s+[^;\n|&]*)?\s+(?:run|rollback)\b|(?:\bdecision_review_board\.py["']?|\bmemory\.js["']?\s+op\s+decision_review_board)\b[^;\n|&]*\s--mark(?:=|\b)|(?:\bgraph_review\.py["']?|\bmemory\.js["']?\s+op\s+graph_review)\b[^;\n|&]*\smark\b|\b(?:vault_lock|memory_consolidate|wiki_reconcile|raw_intake|compile_drawers|memory_activity|multimodal_ingest|raw_inbox_import|retrieval_eval)\.py["']?[^;\n|&]*\s--apply(?:=|\b)|\bmemory\.js["']?\s+(?:setup|op|intake)\b[^;\n|&]*(?:--apply(?:=|\b)|--update-tools\b)/;

const AGENT_SCOPED_TOOLS_RE =
  /\b(?:memory\.js|(?:wiki_promote|promotion|auto_apply|memory_recall|memory_activity|vault_lock|decision_review_board|retrieval_eval|memory_consolidate|bridge_health|compile_drawers|graph_review|memory_gates|operator_readiness|session_registry|lesson_lint|lesson_review_board)\.py)\b/;

function stripSafeQuotes(cmd) {
  return String(cmd || "")
    .replace(/'[^']*'/g, '""')
    .replace(/"(?:\\.|[^"$`\\])*"/g, '""');
}

function hasShellControl(cmd) {
  const unquoted = stripSafeQuotes(cmd);
  return /[;|&<>`\n]|\$\(/.test(unquoted);
}

function hasInlineInterpreter(cmd) {
  return /\b(?:python\d*(?:\.\d+)?|node|bun|deno|ruby|perl|php|sh|bash|zsh|dash|ksh|powershell|pwsh)\b[^;\n|&]*(?:\s-(?:[A-Za-z]*[ce]|Command)\b|\s<<)|\|\s*(?:python\d*(?:\.\d+)?|node|bun|deno|ruby|perl|php|sh|bash|zsh|dash|ksh|powershell|pwsh)\b/i.test(
    String(cmd || "")
  );
}

function cliMatchesConfigured(cliTok, baseCwd, S) {
  if (!cliTok || (!cliTok.includes("/") && !cliTok.includes("\\"))) return true;
  const resolved = path.resolve(baseCwd || process.cwd(), expandHome(cliTok));
  const configured = path.resolve(expandHome(S.cli));
  return realish(resolved) === realish(configured) || resolved === configured;
}

function hasAgentImpersonation(command, S, baseCwd) {
  if (/\b(?:OBSIDIAN_(?:AGENT_ID|PRIVATE_ROOT|SHARED_ROOT|MEMORY_CONFIG|AUTO_APPLY|RUNTIME|VAULT_PATH)|CLAUDE_PLUGIN_OPTION_(?:AGENT_ID|VAULT_PATH))\s*=/.test(command)) {
    return true;
  }
  for (const m of command.matchAll(/(?:"([^"\n]*(?:[\\/])memory\.js)"|'([^'\n]*(?:[\\/])memory\.js)'|([^\s'"`;|&]*(?:[\\/])memory\.js))(?=$|[\s;|&])/g)) {
    const cliTok = m[1] || m[2] || m[3] || "";
    if (!cliMatchesConfigured(cliTok, baseCwd, S)) return true;
  }
  if (AGENT_SCOPED_TOOLS_RE.test(command)) {
    for (const m of command.matchAll(/--agent(?:-id)?(?:=|\s+)(?:"([^"]+)"|'([^']+)'|([^\s'"`;|&]+))/g)) {
      const id = (m[1] || m[2] || m[3] || "").trim();
      if (id && id !== S.agentId) return true;
    }
    if (/--private-root(?:=|\s+)/.test(command)) return true;
  }
  return false;
}

function isSafeMemoryCli(command, baseCwd, S) {
  let rest = String(command || "").trim();
  const cdMatch = rest.match(/^cd\s+(?:"[^"\n]+"|'[^'\n]+'|[^\s;&|]+)\s*&&\s*([\s\S]+)$/);
  if (cdMatch) rest = cdMatch[1].trim();
  if (hasShellControl(rest)) return false;
  const m = rest.match(
    /^(?:node\s+)?(?:"([^"\n]*memory\.js)"|'([^'\n]*memory\.js)'|([^\s'"`;|&]*memory\.js))\s+(status|search|done|focus|decision|correction|backlog|drafts|init|context|setup|lint|intake|record|graph|retrieve|recall|gates|auto-apply|op|promote)\b([\s\S]*)$/
  );
  if (!m) return false;
  const cliTok = m[1] || m[2] || m[3] || "";
  if (!cliMatchesConfigured(cliTok, baseCwd, S)) return false;
  const tail = m[5] || "";
  if (/--(?:apply|update-tools)\b/.test(tail)) return false;
  return true;
}

function checkCandidatePath(rawPath, baseCwd, S) {
  const expanded = expandHome(rawPath);
  const abs = path.resolve(baseCwd, expanded);
  const candidates = [...new Set([realishParent(abs), realish(abs), abs])];
  for (const cand of candidates) {
    const reason = pathReason(cand, S);
    if (reason) return reason;
  }
  return null;
}

function bashCandidates(command, bases) {
  const raw = [];
  for (const m of command.matchAll(/"([^"]+)"|'([^']+)'/g)) raw.push(m[1] || m[2]);
  raw.push(...(command.match(/[^\s'"`;|&<>()=]+/g) || []));
  const out = new Set();
  for (const c of raw) {
    if (!c.includes("/") && !/^12-|memory_decisions\.md|wiki_promote_state\.jsonl|obsidian-memory\.json|^raw-sources/.test(c)) continue;
    const p = expandHome(c.replace(/\\/g, "").trim());
    if (!p) continue;
    if (path.isAbsolute(p)) {
      out.add(realish(p));
      out.add(realishParent(p));
      out.add(path.resolve(p));
    } else {
      for (const b of bases) {
        const abs = path.resolve(b, p);
        out.add(realish(abs));
        out.add(realishParent(abs));
        out.add(abs);
      }
    }
  }
  return [...out];
}

function decideBash(input, S) {
  const command = String((input.tool_input || {}).command || "");
  if (!command) return null;
  const cwd = input.cwd || process.cwd();
  if (hasAgentImpersonation(command, S, cwd)) {
    return "[Bash] Overriding OBSIDIAN_AGENT_ID / private root or acting as another agent requires explicit user confirmation.";
  }
  if (PROMOTE_STATE_APPLY_RE.test(command)) {
    const reason = pathReason(path.join(realish(S.sharedRoot), "wiki_promote_state.jsonl"), S);
    if (reason) return `[Bash] ${reason}`;
  }
  if (APPROVAL_OR_AUTO_APPLY_RE.test(command)) {
    return "[Bash] Approval-gated canonical apply, auto-apply, or shared tool update requires explicit user confirmation.";
  }
  const inspectCmd = hasInlineInterpreter(command) ? command : stripSafeQuotes(command);
  if (!WRITE_PATTERN.test(inspectCmd)) return null;
  if (isSafeMemoryCli(command, cwd, S)) {
    return null;
  }
  const bases = [cwd, ...[...command.matchAll(/\bcd\s+("[^"]+"|'[^']+'|[^\s;&|]+)/g)].map((m) => path.resolve(cwd, expandHome(m[1].replace(/^["']|["']$/g, ""))))];
  for (const target of bashCandidates(command, bases)) {
    const reason = pathReason(target, S);
    if (reason) return `[Bash] ${reason}`;
  }
  return null;
}

function extractToolPaths(ti) {
  const raw = [];
  for (const key of ["file_path", "notebook_path", "path", "target_file", "target", "TargetFile", "AbsolutePath", "FilePath", "Path"]) {
    if (typeof ti[key] === "string" && ti[key].trim()) raw.push(ti[key].trim());
  }
  if (Array.isArray(ti.edits)) {
    for (const edit of ti.edits) {
      if (!edit || typeof edit !== "object") continue;
      for (const key of ["file_path", "path", "target_file"]) {
        if (typeof edit[key] === "string" && edit[key].trim()) raw.push(edit[key].trim());
      }
    }
  }
  const patchText = typeof ti.patch === "string" ? ti.patch : typeof ti.input === "string" ? ti.input : "";
  if (patchText) {
    for (const m of patchText.matchAll(/^\*\*\* (?:Add File|Update File|Delete File|Move to):\s*(.+?)\s*$/gm)) {
      if (m[1]) raw.push(m[1].trim());
    }
  }
  return [...new Set(raw)];
}

function decide(input, S) {
  if (!S.vaultExists) return null;
  if (input.tool_name === "Bash") return decideBash(input, S);
  const ti = input.tool_input || {};
  const baseCwd = input.cwd || process.cwd();
  for (const fp of extractToolPaths(ti)) {
    const reason = checkCandidatePath(fp, baseCwd, S);
    if (reason) return reason;
  }
  return null;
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
