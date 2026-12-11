"use strict";

// Vault SETUP (upstream SKILL.md → SETUP): install the wiki / raw-sources / templates structure and the
// shared graph + operator tools into the vault. Idempotent and non-destructive:
//   - existing notes are never overwritten
//   - tool scripts (*.py) are only replaced with --update-tools (they are plugin-owned code)
//   - this agent is registered in 12-shared/memory_routing.json if missing (other agents are kept)

const fs = require("fs");
const path = require("path");
const { today } = require("./lib");

// Installed layout: <plugin>/assets/vault. Repo layout: <repo>/shared/vault.
function assetsDir() {
  const candidates = [
    process.env.OBSIDIAN_ASSETS_DIR,
    path.join(__dirname, "..", "assets", "vault"),
    path.join(__dirname, "..", "..", "shared", "vault"),
  ];
  return candidates.find((p) => p && fs.existsSync(path.join(p, "wiki", "AGENTS.md"))) || "";
}

function setupDirs(S) {
  const shared = S.sharedName || "12-shared";
  return [
    "wiki/summaries",
    "wiki/entities",
    "wiki/concepts",
    "wiki/synthesis",
    "wiki/domains",
    "wiki/wings",
    "wiki/drawers",
    "raw-sources/converted",
    "raw-sources/provenance",
    "raw-sources/pdfs",
    "raw-sources/00 RAW INBOX",
    "raw-sources/quarantine",
    "templates",
    `${shared}/scripts`,
    `${shared}/graph`,
  ];
}

function plan(S, assets) {
  const shared = S.sharedName || "12-shared";
  const items = []; // { src, dest, kind: note|tool|state, render }
  const add = (src, dest, kind, render = false) => items.push({ src: path.join(assets, src), dest: path.join(S.vaultPath, dest), kind, render });
  add("wiki/AGENTS.md", "wiki/AGENTS.md", "note", true);
  add("wiki/index.md", "wiki/index.md", "note", true);
  add("wiki/log.md", "wiki/log.md", "note", true);
  for (const f of fs.readdirSync(path.join(assets, "templates"))) if (f.endsWith(".md")) add(`templates/${f}`, `templates/${f}`, "note");
  for (const f of fs.readdirSync(path.join(assets, "scripts"))) if (f.endsWith(".py")) add(`scripts/${f}`, `${shared}/scripts/${f}`, "tool");
  for (const f of fs.readdirSync(path.join(assets, "graph"))) {
    if (f.endsWith(".py") || f === "requirements.txt") add(`graph/${f}`, `${shared}/graph/${f}`, "tool");
  }
  add("graph/review-state.jsonl", `${shared}/graph/review-state.jsonl`, "state");
  add("memory_routing.json", `${shared}/memory_routing.json`, "note");
  add("gitignore", ".gitignore", "note");
  return items;
}

function render(text, S) {
  return text.replace(/\{\{date\}\}/g, today()).replace(/\{\{language\}\}/g, S.language);
}

function routingEntry(S) {
  return {
    runtime: S.runtime || "Claude Code plugin (obsidian-memory)",
    device: S.deviceId,
    vault_private_root: S.privateName,
    vault_private_files: ["memory_active.md", "memory_corrections.md", "memory_improvements_backlog.md"],
    drafts: `${S.privateName}/session-drafts`,
  };
}

// Returns the new JSON text when this agent is missing from the routing file, else "".
function routingUpdate(S, routingText) {
  let data;
  try {
    data = JSON.parse(routingText);
  } catch {
    return "";
  }
  data.agents = data.agents || {};
  if (data.agents[S.agentId]) return "";
  data.agents[S.agentId] = routingEntry(S);
  return `${JSON.stringify(data, null, 2)}\n`;
}

function runSetup(S, { apply = false, updateTools = false } = {}) {
  if (!S.vaultExists) throw new Error(`vault not found: ${S.vaultPath}`);
  const assets = assetsDir();
  if (!assets) throw new Error("vault assets not found (expected <plugin>/assets/vault; set OBSIDIAN_ASSETS_DIR to override)");
  const rel = (p) => path.relative(S.vaultPath, p);
  const lines = [];
  for (const d of setupDirs(S)) {
    const full = path.join(S.vaultPath, d);
    if (!fs.existsSync(full)) {
      lines.push(`mkdir   ${d}/`);
      if (apply) fs.mkdirSync(full, { recursive: true });
    }
  }
  for (const it of plan(S, assets)) {
    const exists = fs.existsSync(it.dest);
    let content = fs.readFileSync(it.src, "utf8");
    if (it.render) content = render(content, S);
    if (it.src.endsWith("memory_routing.json")) {
      const next = routingUpdate(S, exists ? fs.readFileSync(it.dest, "utf8") : content);
      if (next) {
        lines.push(`${exists ? "update " : "create "} ${rel(it.dest)}  (register agent ${S.agentId})`);
        if (apply) {
          fs.mkdirSync(path.dirname(it.dest), { recursive: true });
          fs.writeFileSync(it.dest, next, "utf8");
        }
        continue;
      }
    }
    if (!exists) {
      lines.push(`create  ${rel(it.dest)}`);
      if (apply) {
        fs.mkdirSync(path.dirname(it.dest), { recursive: true });
        fs.writeFileSync(it.dest, content, "utf8");
      }
    } else if (it.kind === "tool" && fs.readFileSync(it.dest, "utf8") !== content) {
      if (updateTools) {
        lines.push(`update  ${rel(it.dest)}`);
        if (apply) fs.writeFileSync(it.dest, content, "utf8");
      } else {
        lines.push(`differs ${rel(it.dest)}  (kept; use --update-tools to replace)`);
      }
    }
  }
  if (!lines.length) return `vault already set up — nothing to do (assets: ${assets})`;
  return `${apply ? "SETUP applied" : "SETUP dry-run (add --apply to write)"} — ${S.vaultPath}\n${lines.map((l) => `  ${l}`).join("\n")}`;
}

module.exports = { assetsDir, routingUpdate, runSetup };
