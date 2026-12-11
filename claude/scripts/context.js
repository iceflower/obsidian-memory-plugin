"use strict";

// Builds the bounded memory context injected at SessionStart.
// Load order follows upstream references/memory-schema.md:
//   private active → shared decisions → recent corrections → active lessons → route-specific shared files.

const fs = require("fs");
const path = require("path");
const { execFileSync } = require("child_process");
const { loadSettings, parseJson, readSafe, repoInfo, toolEnv } = require("./lib");
const { listDrafts, otherPrivateRoots } = require("./memory");

function latestSections(markdown, maxSections) {
  const out = [];
  let sections = 0;
  for (const line of markdown.split("\n")) {
    if (/^##\s+/.test(line)) sections += 1;
    if (sections > maxSections) break;
    if (sections > 0) out.push(line);
  }
  return out.join("\n").trim();
}

function stripFrontmatter(md) {
  return md.replace(/^---\n[\s\S]*?\n---\n*/, "");
}

function isInactiveDecision(line) {
  return /\bStatus:\s*(?:superseded|review|archived)\b/i.test(line);
}

// Decisions are a line-based log. Exclude superseded/review/archived lines even for small files.
function decisionsExcerpt(md, needles, maxChars) {
  const body = stripFrontmatter(md).trim();
  if (!body) return "";
  const allLines = body.split("\n").filter((l) => /^-\s/.test(l));
  if (!allLines.length) return body.length <= maxChars ? body : `${body.slice(0, maxChars)}\n...[truncated]`;
  const activeLines = allLines.filter((l) => !isInactiveDecision(l));
  if (!activeLines.length) return "";
  const activeText = activeLines.join("\n");
  if (activeText.length <= maxChars) return activeText;
  const lower = needles.map((n) => n.toLowerCase()).filter((n) => n.length >= 3);
  const relevant = activeLines.filter((l) => lower.some((n) => l.toLowerCase().includes(n)));
  const picked = [...new Set([...relevant, ...activeLines.slice(-20)])];
  // Drop the oldest picked lines first so the newest decisions always survive the budget.
  while (picked.length > 1 && picked.join("\n").length > maxChars) picked.shift();
  return `(${activeLines.length} active decisions total — showing repo-relevant + newest; search for more)\n${picked.join("\n")}`;
}

// Section-based registries (memory_projects/tools/repos): repo-matching sections, else the first two.
function sectionExcerpt(md, needles, maxChars) {
  const body = stripFrontmatter(md);
  if (!body.trim()) return "";
  const lower = needles.map((n) => n.toLowerCase()).filter((n) => n.length >= 3);
  const sections = body.split(/(?=^#{2,3}\s+)/m);
  const matches = sections.filter((s) => lower.some((n) => s.toLowerCase().includes(n)));
  const text = (matches.length ? matches : sections.slice(0, 2)).join("\n").trim();
  return text.length > maxChars ? `${text.slice(0, maxChars)}\n...[truncated]` : text;
}

// One-line pointer to the LLM Wiki layer (page counts), never the index itself.
function wikiSummary(vaultPath, wikiHint = "the `wiki` skill") {
  const wikiDir = path.join(vaultPath, "wiki");
  if (!fs.existsSync(wikiDir)) return "";
  const counts = [];
  for (const d of ["summaries", "entities", "concepts", "synthesis", "domains"]) {
    try {
      counts.push(`${d} ${fs.readdirSync(path.join(wikiDir, d)).filter((f) => f.endsWith(".md")).length}`);
    } catch {}
  }
  for (const d of ["wings", "drawers"]) {
    const dir = path.join(wikiDir, d);
    if (fs.existsSync(dir)) {
      try {
        counts.push(`${d} ${fs.readdirSync(dir).filter((f) => f.endsWith(".md")).length}`);
      } catch {}
    }
  }
  let inbox = 0;
  try {
    inbox = fs.readdirSync(path.join(vaultPath, "raw-sources", "00 RAW INBOX")).filter((f) => !f.startsWith(".")).length;
  } catch {}
  return `- LLM Wiki: ${counts.join(" · ")}${inbox ? ` · RAW INBOX ${inbox} file(s)` : ""} — for knowledge questions/ingest use ${wikiHint} (rules: wiki/AGENTS.md)`;
}

// Active operational lessons (<private>/lessons/*.md, schema: lesson_lint.py).
// Only the `rule` line is injected, highest impact first, so reviewed lessons apply every session.
// Injected: status active AND (human_reviewed: true OR auto_activated: true by the opt-in
// auto_apply.py policy). Auto-activated ones are marked "(auto)". Drafts are never injected.
function lessonRules(lessonsDir, maxChars) {
  let files = [];
  try {
    files = fs.readdirSync(lessonsDir).filter((f) => f.endsWith(".md") && f.toLowerCase() !== "readme.md");
  } catch {
    return "";
  }
  const field = (fm, key) => {
    const m = fm.match(new RegExp(`^${key}:[ \\t]*(.*)$`, "m"));
    if (!m) return "";
    const v = m[1].trim();
    if (/^".*"$/.test(v)) return v.slice(1, -1).replace(/\\"/g, '"');
    if (/^'.*'$/.test(v)) return v.slice(1, -1).replace(/''/g, "'");
    return v;
  };
  const rows = [];
  for (const f of files) {
    const m = readSafe(path.join(lessonsDir, f), 20000).match(/^---\n([\s\S]*?)\n---/);
    if (!m) continue;
    const fm = m[1];
    const reviewed = field(fm, "human_reviewed") === "true";
    const auto = field(fm, "auto_activated") === "true";
    if (field(fm, "status") !== "active" || (!reviewed && !auto)) continue;
    const rule = field(fm, "rule");
    if (!rule) continue;
    rows.push({
      id: field(fm, "id") || f.replace(/\.md$/, ""),
      auto: !reviewed,
      rule,
      impact: Number(field(fm, "impact_1_5")) || 0,
      confirmed: Number(field(fm, "confirmed_count")) || 0,
    });
  }
  rows.sort((a, b) => b.impact - a.impact || b.confirmed - a.confirmed || a.id.localeCompare(b.id));
  const picked = [];
  for (const r of rows) {
    const line = `- \`${r.id}\`${r.auto ? " (auto)" : ""}: ${r.rule}`;
    if (picked.length && [...picked, line].join("\n").length > maxChars) break;
    picked.push(line);
  }
  if (!picked.length) return "";
  const more = rows.length - picked.length;
  return [
    "Rules from your own repeated mistakes — apply them before acting in the matching situation. (auto) = activated by the auto-apply policy, not yet human-reviewed.",
    ...picked,
    ...(more ? [`(${more} more active lesson(s) not shown — read the lessons/ files directly)`] : []),
  ].join("\n");
}

// Files the context already injects (or pure navigation pages) are not useful recall candidates.
function recallSkip(privateName, sharedName) {
  const exact = new Set([
    `${privateName}/memory_active.md`,
    `${privateName}/memory_corrections.md`,
    `${sharedName}/memory_decisions.md`,
    `${sharedName}/memory_projects.md`,
    `${sharedName}/memory_repos.md`,
    `${sharedName}/memory_tools.md`,
    "wiki/index.md",
    "wiki/log.md",
    "wiki/AGENTS.md",
    "wiki/CLAUDE.md",
  ]);
  return (p) => exact.has(p) || p.startsWith(`${privateName}/lessons/`) || p.startsWith("wiki/drawers/");
}

// Opt-in (config `autoApply.recall.enabled: true`): inject memory_recall.py candidates for the
// current repo. Advisory only — they are lexical candidates, not evidence.
function recallCandidates(S, repo) {
  const policy = (S.autoApply && S.autoApply.recall) || {};
  if (policy.enabled !== true) return "";
  const script = path.join(S.vaultPath, S.sharedName || "12-shared", "scripts", "memory_recall.py");
  // memory_recall matches ALL query terms, so run one query per repo identifier and merge.
  const queries = [...new Set([...(repo.needles || []).map((n) => String(n).split("/").pop()), repo.branch]
    .filter((n) => n && n.length >= 3 && !/^(main|master|develop|dev|trunk|HEAD)$/i.test(n)))].slice(0, 3);
  if (!queries.length || !fs.existsSync(script)) return "";
  const limit = Math.max(1, Math.min(Number(policy.limit) || 5, 20));
  const maxChars = Math.max(200, Number(policy.maxChars) || 1500);
  const byPath = new Map();
  for (const query of queries) {
    try {
      const data = parseJson(
        execFileSync(S.python, [script, "--query", query, "--vault", S.vaultPath, "--agent-id", S.agentId, "--cwd", repo.cwd || S.vaultPath, "--limit", String(limit * 3), "--json"], {
          encoding: "utf8",
          timeout: 5000,
          env: toolEnv(S),
          stdio: ["ignore", "pipe", "ignore"],
        }),
        {}
      );
      for (const r of data.results || []) {
        const prev = byPath.get(r.path);
        if (!prev || Number(r.score) > Number(prev.score)) byPath.set(r.path, r);
      }
    } catch {}
  }
  const skip = recallSkip(S.privateName, S.sharedName);
  const rows = [...byPath.values()]
    .filter((r) => !skip(String(r.path || "")))
    .sort((a, b) => Number(b.score) - Number(a.score))
    .slice(0, limit);
  const query = queries.join(", ");
  const lines = [];
  for (const r of rows) {
    const line = `- \`${r.path}\` (${r.type || "?"}): ${String(r.snippet || "").replace(/\s+/g, " ").slice(0, 200)}`;
    if ([...lines, line].join("\n").length > maxChars) break;
    lines.push(line);
  }
  if (!lines.length) return "";
  return [`Recall candidates for \`${query}\` (advisory — read the page before relying on it):`, ...lines].join("\n");
}

function block(title, body) {
  const t = (body || "").trim();
  return t ? `### ${title}\n\n${t}` : "";
}

function buildContext(cwd) {
  const S = loadSettings();
  const cli = `node "${S.cli}"`;

  if (!S.vaultExists) {
    return [
      "# Obsidian Memory — NOT LOADED",
      `Vault not found at \`${S.vaultPath}\`. Set \`vaultPath\` in \`${S.configFile}\``,
      `(e.g. {"vaultPath": "~/Documents/agent-memory", "agentId": "claude-<device>", "language": "English"}) or the OBSIDIAN_VAULT_PATH env var.`,
    ].join("\n");
  }

  const repo = repoInfo(cwd);
  const rel = (p) => path.relative(S.vaultPath, p);
  const drafts = listDrafts(S);
  const others = otherPrivateRoots(S);

  const header = [
    "# Obsidian Memory (persistent memory vault)",
    "",
    `This is your PRIMARY persistent memory across sessions. Vault: \`${S.vaultPath}\` · agent_id: \`${S.agentId}\` · device_id: \`${S.deviceId}\``,
    `- Language: write every vault entry (memory, decisions, corrections, wiki pages, log lines) in **${S.language}** (config \`language\`). Keep identifiers, paths and commands as-is.`,
    `- Your private root: \`${S.privateName}/\` · shared root: \`${S.sharedName}/\`` +
      (others.length ? ` · other agents (private, do NOT read/write unless the user asks): ${others.map((o) => `\`${o}/\``).join(", ")}` : ""),
    "- Prefer this vault over the built-in auto-memory directory. Load the `obsidian-memory` skill for the full write-routing rules.",
    `- Write via CLI (keeps formats/attribution): \`${cli} done|focus|decision|correction|backlog|search|status|promote ...\``,
    "  done = finished work → memory_active Recently Done · decision = durable cross-agent rule (append-only, `--by user` when the user stated it)",
    "  correction = your process mistake (`--title --error --context --cause --fix`) · search = grep the vault",
    "- Write when it makes future work safer/faster/more accurate — no performative writes. Never store secrets/passwords.",
    `- Session: cwd=${repo.cwd}${repo.gitRoot ? ` · repo=${path.basename(repo.gitRoot)}${repo.branch ? `@${repo.branch}` : ""}` : ""}`,
  ];
  const wiki = wikiSummary(S.vaultPath, S.wikiHint);
  if (wiki) header.push(wiki);
  if (drafts.length) {
    header.push(
      `- ${drafts.length} unreviewed session draft(s) in \`${rel(S.draftRoot)}/\` — suggest ${S.summaryHint} when convenient.`
    );
  }

  const parts = [
    block(`${S.privateName}/memory_active.md`, stripFrontmatter(readSafe(path.join(S.privateRoot, "memory_active.md"), 3500))),
    block(`${S.sharedName}/memory_decisions.md`, decisionsExcerpt(readSafe(path.join(S.sharedRoot, "memory_decisions.md")), repo.needles, 5000)),
    block(
      `${S.privateName}/memory_corrections.md (latest 3)`,
      latestSections(readSafe(path.join(S.privateRoot, "memory_corrections.md"), 8000), 3)
    ),
    block(`${S.privateName}/lessons (active)`, lessonRules(path.join(S.privateRoot, "lessons"), 2500)),
    block("memory_recall (auto-injected)", recallCandidates(S, repo)),
  ];
  for (const f of ["memory_projects.md", "memory_repos.md", "memory_tools.md"]) {
    parts.push(block(`${S.sharedName}/${f}`, sectionExcerpt(readSafe(path.join(S.sharedRoot, f), 12000), repo.needles, 1500)));
  }

  let text = [header.join("\n"), ...parts.filter(Boolean)].join("\n\n---\n\n");
  if (text.length > S.maxContextChars) {
    text = `${text.slice(0, S.maxContextChars)}\n\n...[truncated by obsidian-memory; read files directly for more]`;
  }
  return text;
}

module.exports = { buildContext };
