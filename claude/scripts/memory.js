#!/usr/bin/env node
"use strict";

// obsidian-memory CLI — safe, format-preserving writes into the Obsidian memory vault.
//
//   node memory.js status
//   node memory.js init
//   node memory.js done "<text>" [--no-promote]         # memory_active.md → Recently Done
//   node memory.js focus "<text>"                      # memory_active.md → Current Focus (append)
//   node memory.js decision "<text>" [--by user|agent|source] [--no-promote]
//   node memory.js correction --title T --error E --context C --cause R --fix F [--no-promote]
//   node memory.js backlog "<idea>" [--impact H|M|L] [--effort H|M|L] [--source user|session]
//   node memory.js search "<regex>" [--all]           # --all also searches other agents' private roots
//   node memory.js drafts                              # list unreviewed session drafts
//   node memory.js context [--cwd DIR]                 # print the SessionStart context block
//   --- wiki / graph / operator (vault tools in 12-shared/) ---
//   node memory.js setup [--apply] [--update-tools]   # install wiki/raw-sources/templates + shared tools
//   node memory.js lint [--json] [--stale-days N] [--no-graph]  # wiki LINT + derived graph refresh
//   node memory.js intake [PATH ...] [--apply]        # RAW intake → provenance manifest (dry-run default)
//   node memory.js record --sha H [--converted P] [--summary P]   # update manifest after INGEST
//   node memory.js graph                              # rebuild derived graph + GRAPH_READY review queue
//   node memory.js retrieve "<query>" [--limit N] [--json]  # graph-expanded wiki/source candidates
//   node memory.js recall "<query>" [--cwd DIR] [--type T] [--limit N] [--json]  # approved memory recall
//   node memory.js op <name> [args...]                # run operator script (bridge_health, lesson_lint, ...)
//   node memory.js promote [candidates|propose|mark] [args...]  # memory -> LLM Wiki promotion
//   node memory.js gates [--no-hash] [--json]          # memory_gates check-all (read-only release gates)
//   node memory.js auto-apply [plan|run|audit|rollback --proposal-id P]  # opt-in policy (config autoApply)

const crypto = require("crypto");
const fs = require("fs");
const path = require("path");
const { execFileSync, spawnSync } = require("child_process");
const { ensureFile, isInside, loadSettings, parseJson, readExisting, readSafe, runtimeRoot, today, toolEnv, writeAtomic } = require("./lib");

const S = loadSettings();

const BOOL_FLAGS = new Set(["all", "no-promote", "apply", "update-tools", "json", "no-graph", "no-hash"]);

function parseArgs(argv) {
  const positional = [];
  const flags = {};
  let stopFlags = false;
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (stopFlags) {
      positional.push(a);
      continue;
    }
    if (a === "--") {
      stopFlags = true;
      continue;
    }
    if (a.startsWith("--")) {
      const eq = a.indexOf("=");
      if (eq !== -1) {
        const key = a.slice(2, eq);
        const val = a.slice(eq + 1);
        flags[key] = BOOL_FLAGS.has(key) ? !/^(false|0|no)$/i.test(val) : val;
      } else {
        const key = a.slice(2);
        if (BOOL_FLAGS.has(key)) {
          flags[key] = true;
        } else {
          const next = argv[i + 1];
          if (next === undefined || next.startsWith("--")) fail(`flag --${key} requires a value`);
          flags[key] = next;
          i += 1;
        }
      }
    } else positional.push(a);
  }
  return { positional, flags };
}

function fail(msg) {
  process.stderr.write(`obsidian-memory: ${msg}\n`);
  process.exit(1);
}

function requireVault() {
  if (!S.vaultExists) fail(`vault not found: ${S.vaultPath}`);
}

// --- templates (no H1: the vault uses the filename as the title) ---

const T = {
  active: () =>
    `---\nupdated: ${today()}\ntype: memory-active\nagent: ${S.agentId}\n---\n\n## Current Focus\n- none\n\n## Blockers\n- none\n\n## Recently Done\n`,
  corrections: () =>
    `---\ntype: memory-corrections\nagent: ${S.agentId}\n---\n\nPrepend-only log of logic/process mistakes (newest first). Not for style preferences.\n\n<!-- entries below -->\n`,
  backlog: () =>
    `---\ntype: memory-backlog\nagent: ${S.agentId}\n---\n\n## Active\n\n## In Progress\n\n## Done\n`,
  decisions: () => `---\ntype: memory-decisions\nupdated: ${today()}\n---\n\nAppend-only log of durable decisions.\n\n`,
};

const P = {
  active: () => path.join(S.privateRoot, "memory_active.md"),
  corrections: () => path.join(S.privateRoot, "memory_corrections.md"),
  backlog: () => path.join(S.privateRoot, "memory_improvements_backlog.md"),
  decisions: () => path.join(S.sharedRoot, "memory_decisions.md"),
};

function init() {
  requireVault();
  const created = [];
  for (const key of ["active", "corrections", "backlog", "decisions"]) {
    if (ensureFile(P[key](), T[key]())) created.push(path.relative(S.vaultPath, P[key]()));
  }
  fs.mkdirSync(S.draftRoot, { recursive: true });
  return created;
}

function oneLine(text) {
  return String(text || "").replace(/\s*\n\s*/g, " ").trim();
}

function bumpUpdated(md) {
  return md.replace(/^(---\r?\n[\s\S]*?\r?\n---(?=\r?\n|$))/, (fm) =>
    /^updated:[ \t]*.*$/m.test(fm) ? fm.replace(/^updated:[ \t]*.*$/m, `updated: ${today()}`) : fm
  );
}

// Insert `line` at the end of the `## heading` section (before the next ## or EOF).
function appendToSection(md, heading, line) {
  const lines = md.split("\n");
  const start = lines.findIndex((l) => l.trim().toLowerCase() === `## ${heading}`.toLowerCase());
  if (start === -1) {
    return `${md.replace(/\s*$/, "")}\n\n## ${heading}\n${line}\n`;
  }
  let end = lines.length;
  for (let i = start + 1; i < lines.length; i += 1) {
    if (/^##\s+/.test(lines[i])) {
      end = i;
      break;
    }
  }
  // drop placeholder "- none" and trailing blanks inside the section
  let body = lines.slice(start + 1, end).filter((l) => l.trim() !== "- none");
  while (body.length && !body[body.length - 1].trim()) body.pop();
  body.push(line);
  const after = lines.slice(end);
  return [...lines.slice(0, start + 1), ...body, ...(after.length ? ["", ...after] : [""])].join("\n");
}

function normalizePromoteKey(text) {
  return String(text || "").trim().replace(/\s+/g, " ").replace(/\.+$/, "").toLowerCase();
}

function makeCandidateId(sourceKind, origin, keyText) {
  const seed = `${sourceKind}|${origin}|${normalizePromoteKey(keyText)}`;
  return `wp-${crypto.createHash("sha1").update(seed, "utf8").digest("hex").slice(0, 12)}`;
}

function enqueuePromote(kind, sourceRel, date, title, text, flags = {}) {
  if (flags["no-promote"]) return;
  const origin = kind === "decision" ? "12-shared" : S.agentId;
  const keyText = kind === "decision" ? text : date ? `${date}|${kind === "correction" ? title : text}` : kind === "correction" ? title : text;
  const candidateId = makeCandidateId(kind, origin, keyText);
  const queueFile = path.join(S.privateRoot, "wiki-promote-queue.jsonl");
  const existing = readSafe(queueFile);
  if (existing && existing.split("\n").some((ln) => parseJson(ln, {}).candidate_id === candidateId)) return;
  const row = {
    candidate_id: candidateId,
    source_kind: kind,
    source_path: sourceRel,
    date,
    title: oneLine(title),
    text: oneLine(text),
    queued_at: new Date().toISOString(),
    agent_id: S.agentId,
  };
  fs.mkdirSync(path.dirname(queueFile), { recursive: true });
  fs.appendFileSync(queueFile, `${JSON.stringify(row)}\n`, "utf8");
}

function writeActive(heading, text, flags = {}) {
  init();
  const file = P.active();
  const day = today();
  const clean = oneLine(text);
  const line = heading === "Recently Done" ? `- ${day}: ${clean}` : `- ${clean}`;
  writeAtomic(file, bumpUpdated(appendToSection(readExisting(file), heading, line)));
  const relFile = path.relative(S.vaultPath, file).replace(/\\/g, "/");
  if (heading === "Recently Done") enqueuePromote("done", relFile, day, clean.slice(0, 80), clean, flags);
  return `${path.relative(S.vaultPath, file)} [${heading}] ← ${line}`;
}

function decision(text, by, flags = {}) {
  init();
  if (by !== undefined && (typeof by !== "string" || !by.trim())) fail("flag --by requires a string value (user|agent|source)");
  const attribution = ["user", "agent", "source"].includes(by) ? by : "agent";
  const day = today();
  const clean = oneLine(text);
  const body = clean.replace(/\s*\.?$/, ".");
  const line = `- ${day}: ${body} Attribution: ${attribution} (${S.agentId}). Status: active.`;
  const file = P.decisions();
  const current = readExisting(file);
  writeAtomic(file, `${bumpUpdated(current)}${current.endsWith("\n") ? "" : "\n"}${line}\n`);
  const relFile = path.relative(S.vaultPath, file).replace(/\\/g, "/");
  enqueuePromote("decision", relFile, day, clean.slice(0, 80), clean, flags);
  return `${path.relative(S.vaultPath, file)} ← ${line}`;
}

function correction(f) {
  if (typeof f.title !== "string" || !f.title.trim() || typeof f.error !== "string" || !f.error.trim() || typeof f.fix !== "string" || !f.fix.trim()) {
    fail("correction needs string values for --title, --error and --fix (plus optional --context, --cause)");
  }
  init();
  const day = today();
  const title = oneLine(f.title);
  const entry = [
    `## ${day} — ${title}`,
    `- Error: ${oneLine(f.error)}`,
    `- Context: ${oneLine(typeof f.context === "string" ? f.context : "-")}`,
    `- Root cause: ${oneLine(typeof f.cause === "string" ? f.cause : "-")}`,
    `- Fix: ${oneLine(f.fix)}`,
    "",
  ].join("\n");
  const file = P.corrections();
  const md = readExisting(file);
  const marker = "<!-- entries below -->\n";
  let next;
  if (md.includes(marker)) next = md.replace(marker, `${marker}\n${entry}`);
  else {
    const idx = md.search(/^##\s+/m);
    next = idx === -1 ? `${md.replace(/\s*$/, "")}\n\n${entry}` : `${md.slice(0, idx)}${entry}\n${md.slice(idx)}`;
  }
  writeAtomic(file, next);
  const relFile = path.relative(S.vaultPath, file).replace(/\\/g, "/");
  enqueuePromote("correction", relFile, day, title, `${title} | Error: ${oneLine(f.error)} | Fix: ${oneLine(f.fix)}`, f);
  return `${path.relative(S.vaultPath, file)} ← prepended "${title}"`;
}

function backlog(text, f) {
  init();
  const imp = typeof f.impact === "string" ? f.impact : "M";
  const eff = typeof f.effort === "string" ? f.effort : "M";
  const src = typeof f.source === "string" ? f.source : "session";
  const line = `- [ ] ${oneLine(text)} — Impact: ${imp} | Effort: ${eff} | Source: ${src} | Added: ${today()}`;
  const file = P.backlog();
  writeAtomic(file, appendToSection(readExisting(file), "Active", line));
  return `${path.relative(S.vaultPath, file)} [Active] ← ${line}`;
}

function otherPrivateRoots(settings = S) {
  const out = new Set();
  const sharedName = settings.sharedName || "12-shared";
  const privateNorm = String(settings.privateName || "").replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
  try {
    for (const d of fs.readdirSync(settings.vaultPath, { withFileTypes: true })) {
      let isDir = d.isDirectory();
      if (!isDir && d.isSymbolicLink()) {
        try {
          isDir = fs.statSync(path.join(settings.vaultPath, d.name)).isDirectory();
        } catch {}
      }
      if (isDir && /^12-/.test(d.name) && d.name !== sharedName && d.name !== privateNorm) {
        out.add(d.name);
      }
    }
  } catch {}
  const canonicalTop = new Set(["12-shared", "wiki", "raw-sources", "templates", sharedName.toLowerCase()]);
  const routing = parseJson(readSafe(path.join(settings.sharedRoot, "memory_routing.json")), {});
  if (routing && typeof routing.agents === "object") {
    for (const [aid, info] of Object.entries(routing.agents)) {
      if (aid === settings.agentId || !info || typeof info.vault_private_root !== "string") continue;
      const raw = info.vault_private_root.trim();
      if (!raw || path.isAbsolute(raw) || /^[A-Za-z]:[\\/]/.test(raw) || raw.includes("\\")) continue;
      const relPriv = raw.replace(/^\/+|\/+$/g, "");
      const parts = relPriv.split("/").filter(Boolean);
      const top = (parts[0] || "").toLowerCase();
      if (
        relPriv &&
        parts.length &&
        !parts.includes(".") &&
        !parts.includes("..") &&
        !canonicalTop.has(top) &&
        relPriv.toLowerCase() !== privateNorm.toLowerCase()
      ) {
        out.add(relPriv);
      }
    }
  }
  return [...out];
}

function search(query, all) {
  requireVault();
  if (!query) fail("search needs a query");
  const exclude = ["--exclude-dir=.obsidian", "--exclude-dir=.git", "--exclude-dir=.trash", "--exclude-dir=graphify-out"];
  if (!all) {
    for (const d of otherPrivateRoots()) {
      exclude.push(`--exclude-dir=${d}`);
      if (d.includes("/")) exclude.push(`--exclude-dir=./${d}`);
    }
  }
  const check = spawnSync("grep", ["-iE", "-e", query], { input: "", encoding: "utf8" });
  if (check.error) throw check.error;
  if (check.status !== 0 && check.status !== 1) {
    fail((check.stderr || `invalid search regex: ${query}`).trim());
  }
  // Limit the output at the SOURCE (cut + head in the pipeline), not after buffering it:
  // broad queries (e.g. "Java") can match tens of MB, which overflows execFileSync maxBuffer
  // (ENOBUFS). Pass the pattern via a shell variable and single-quote exclude dirs to avoid
  // quoting/injection issues.
  const shq = (s) => `'${String(s).replace(/'/g, `'\\''`)}'`;
  const script = `grep -rniE '--include=*.md' ${exclude.map((d) => shq(d)).join(" ")} -e "$OBSIDIAN_SEARCH_QUERY" . | cut -c1-400 | head -n 200`;
  try {
    const out = execFileSync("sh", ["-c", script], {
      cwd: S.vaultPath,
      encoding: "utf8",
      maxBuffer: 8 * 1024 * 1024,
      env: { ...process.env, OBSIDIAN_SEARCH_QUERY: query },
    });
    return out.trimEnd() || "(no matches)";
  } catch (e) {
    // grep exits 1 on no matches; sh returns grep's status. Also treat empty output as no matches.
    if (e.status === 1) return "(no matches)";
    throw e;
  }
}

function listDrafts(settings = S) {
  try {
    return fs
      .readdirSync(settings.draftRoot)
      .filter((f) => f.endsWith(".md"))
      .filter((f) => /^status:\s*draft\s*$/m.test(readSafe(path.join(settings.draftRoot, f), 2000)))
      .sort();
  } catch {
    return [];
  }
}

// --- vault tools (Python, installed into 12-shared/ by `setup`) ---

const OPS = [
  "bridge_health", "branch_close_pack", "decision_review_board", "lesson_lint", "lesson_review_board",
  "operation_registry", "release_status", "release_surface_check", "retrieval_eval", "skill_repo_audit",
  "wiki_lint", "raw_intake", "wiki_review", "promotion", "wiki_reconcile", "wiki_promote",
  "memory_consolidate", "memory_recall", "memory_activity", "multimodal_ingest",
  "inbox_triage", "raw_inbox_import", "pdf_conversion_plan", "raw_provenance", "git_raw_guard",
  "compile_drawers", "graph_review", "session_registry", "operator_readiness", "script_auditor",
  "memory_gates", "next_best_tests", "vault_lock", "auto_apply",
];

function py(script, args, cwd, { propagateExit = false } = {}) {
  const full = path.join(S.vaultPath, script);
  if (!fs.existsSync(full)) fail(`${script} not installed — run: node memory.js setup --apply`);
  try {
    return execFileSync(S.python, [full, ...args], {
      cwd: cwd || S.vaultPath,
      encoding: "utf8",
      maxBuffer: 32 * 1024 * 1024,
      timeout: 120000,
      env: toolEnv(S),
    }).trimEnd();
  } catch (e) {
    if (propagateExit) {
      const outText = (e.stdout || "").trimEnd();
      const errText = (e.stderr || "").trimEnd();
      if (outText) process.stdout.write(`${outText}\n`);
      if (errText) process.stderr.write(`${errText}\n`);
      process.exit(typeof e.status === "number" && e.status !== 0 ? e.status : 1);
    }
    return `${(e.stdout || "").trimEnd()}\n${(e.stderr || "").trimEnd()}\n(exit ${e.status})`.trim();
  }
}

function passthroughArgs() {
  // everything after the subcommand, verbatim (flags included)
  return process.argv.slice(3);
}

function status() {
  const lines = [
    `config:       ${S.configFile}`,
    `vault:        ${S.vaultPath}${S.vaultExists ? "" : "  (MISSING)"}`,
    `agent_id:     ${S.agentId}`,
    `device_id:    ${S.deviceId}`,
    `language:     ${S.language}`,
    `python:       ${S.python}`,
    `private_root: ${S.privateRoot}`,
    `shared_root:  ${S.sharedRoot}`,
    `drafts:       ${listDrafts().length} unreviewed in ${path.relative(S.vaultPath, S.draftRoot)}/`,
    `other agents: ${otherPrivateRoots().join(", ") || "(none)"}  — private, do not read/write without explicit request`,
  ];
  for (const key of ["active", "corrections", "backlog", "decisions"]) {
    lines.push(`${key.padEnd(13)} ${fs.existsSync(P[key]()) ? "ok" : "missing"}  ${path.relative(S.vaultPath, P[key]())}`);
  }
  const queueFile = path.join(S.privateRoot, "wiki-promote-queue.jsonl");
  const queueLines = readSafe(queueFile).split("\n").filter((l) => l.trim()).length;
  lines.push(`promote_queue: ${queueLines} queued in ${path.relative(S.vaultPath, queueFile)}`);
  return lines.join("\n");
}

function findSubcommand(argv, subcommands, valueFlags = new Set()) {
  let stopFlags = false;
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (!stopFlags && a === "--") {
      stopFlags = true;
      continue;
    }
    if (!stopFlags && a.startsWith("-")) {
      const key = a.split("=", 1)[0];
      if (!a.includes("=") && valueFlags.has(key)) i += 1;
      continue;
    }
    return subcommands.includes(a) ? a : "";
  }
  return "";
}

const NODE_PARSED_CMDS = new Set([
  "status", "init", "done", "focus", "decision", "correction", "backlog",
  "search", "drafts", "setup", "graph", "retrieve", "recall", "context",
]);

function usageText() {
  return fs
    .readFileSync(__filename, "utf8")
    .split("\n")
    .slice(3)
    .filter((l, i, a) => a.slice(0, i + 1).every((x) => x.startsWith("//")))
    .map((l) => l.replace(/^\/\/ ?/, ""))
    .join("\n");
}

function main() {
  const [cmd, ...rest] = process.argv.slice(2);
  if (!cmd || cmd === "help" || cmd === "--help" || cmd === "-h") {
    process.stdout.write(`${usageText()}\n`);
    return;
  }
  const sharedName = S.sharedName || "12-shared";
  const { positional, flags } = NODE_PARSED_CMDS.has(cmd) ? parseArgs(rest) : { positional: [], flags: {} };
  const text = positional.join(" ");
  let out;
  switch (cmd) {
    case "status":
      out = status();
      break;
    case "init": {
      const created = init();
      out = created.length ? `created:\n${created.map((c) => `  ${c}`).join("\n")}` : "already initialized";
      break;
    }
    case "done":
      if (!text) fail("done needs text");
      out = writeActive("Recently Done", text, flags);
      break;
    case "focus":
      if (!text) fail("focus needs text");
      out = writeActive("Current Focus", text, flags);
      break;
    case "decision":
      if (!text) fail("decision needs text");
      out = decision(text, flags.by, flags);
      break;
    case "correction":
      out = correction(flags);
      break;
    case "backlog":
      if (!text) fail("backlog needs text");
      out = backlog(text, flags);
      break;
    case "search":
      out = search(text, Boolean(flags.all));
      break;
    case "drafts":
      out = listDrafts().map((f) => path.join(S.draftRoot, f)).join("\n") || "(no unreviewed drafts)";
      break;
    case "setup":
      out = require("./setup").runSetup(S, { apply: Boolean(flags.apply), updateTools: Boolean(flags["update-tools"]) });
      if (flags.apply) {
        const created = init();
        if (created.length) out += `\n  created ${created.join(", ")}`;
      }
      break;
    case "lint": {
      const lintArgs = passthroughArgs();
      out = py(`${sharedName}/scripts/wiki_lint.py`, lintArgs, undefined, {
        propagateExit: lintArgs.includes("--json") || lintArgs.includes("--strict"),
      });
      break;
    }
    case "intake": {
      const intakeRaw = passthroughArgs();
      const sub = findSubcommand(intakeRaw, ["scan", "record"], new Set(["--vault", "--root"]));
      const intakeArgs = sub ? intakeRaw : ["scan", ...intakeRaw];
      out = py(`${sharedName}/scripts/raw_intake.py`, intakeArgs, undefined, { propagateExit: true });
      break;
    }
    case "record": {
      const recordRaw = passthroughArgs();
      const sub = findSubcommand(recordRaw, ["record"], new Set(["--vault", "--root"]));
      const recordArgs = sub ? recordRaw : ["record", ...recordRaw];
      out = py(`${sharedName}/scripts/raw_intake.py`, recordArgs, undefined, { propagateExit: true });
      break;
    }
    case "graph": {
      const dir = path.join(S.vaultPath, `${sharedName}/graph`);
      out = [py(`${sharedName}/graph/extract_vault.py`, [], dir), py(`${sharedName}/graph/suggest_wikilinks.py`, [], dir)].join("\n")
        + `\n→ review queue: ${sharedName}/graph/graphify-out/GRAPH_READY.md`;
      break;
    }
    case "retrieve": {
      if (!text) fail("retrieve needs a query");
      const dir = path.join(S.vaultPath, `${sharedName}/graph`);
      if (!fs.existsSync(path.join(dir, "graphify-out/graph.json")) && fs.existsSync(path.join(dir, "extract_vault.py"))) {
        py(`${sharedName}/graph/extract_vault.py`, [], dir);
        py(`${sharedName}/graph/suggest_wikilinks.py`, [], dir);
      }
      const retrieveArgs = [text];
      if (flags.limit !== undefined) retrieveArgs.push("--limit", String(flags.limit));
      if (flags.json) retrieveArgs.push("--json");
      out = py(`${sharedName}/graph/hybrid_retrieval.py`, retrieveArgs, dir, { propagateExit: Boolean(flags.json) });
      break;
    }
    case "recall": {
      if (!text) fail("recall needs a query");
      if (flags.cwd !== undefined && typeof flags.cwd !== "string") fail("flag --cwd requires a path");
      if (flags.vault !== undefined && typeof flags.vault !== "string") fail("flag --vault requires a path");
      if (flags.type !== undefined && typeof flags.type !== "string") fail("flag --type requires a string value");
      if (flags.limit !== undefined && (typeof flags.limit !== "string" || !/^\d+$/.test(flags.limit))) {
        fail("flag --limit requires a positive integer");
      }
      const recallArgs = [
        "--query", text,
        "--vault", typeof flags.vault === "string" ? flags.vault : S.vaultPath,
        "--agent-id", S.agentId,
        "--cwd", typeof flags.cwd === "string" ? flags.cwd : process.cwd(),
      ];
      if (typeof flags.type === "string") recallArgs.push("--type", flags.type);
      if (flags.limit !== undefined) recallArgs.push("--limit", String(flags.limit));
      if (flags.json) recallArgs.push("--json");
      out = py(`${sharedName}/scripts/memory_recall.py`, recallArgs, undefined, { propagateExit: Boolean(flags.json) });
      break;
    }
    case "op": {
      const [name, ...opArgs] = passthroughArgs();
      if (!OPS.includes(name)) fail(`unknown op "${name}". available: ${OPS.join(", ")}`);
      const agentOps = ["branch_close_pack", "bridge_health", "decision_review_board", "lesson_lint", "lesson_review_board"];
      if (agentOps.includes(name) && !opArgs.some((a) => a === "--agent" || a.startsWith("--agent="))) opArgs.push("--agent", S.agentId);
      const exitOps = ["wiki_promote", "promotion", "lesson_lint", "git_raw_guard", "raw_provenance", "release_status", "release_surface_check", "memory_gates"];
      const propagateOp = opArgs.includes("--json") || opArgs.includes("--apply") || exitOps.includes(name);
      out = py(`${sharedName}/scripts/${name}.py`, opArgs, undefined, { propagateExit: propagateOp });
      break;
    }
    case "promote": {
      const rawArgs = passthroughArgs();
      const sub = !rawArgs.length || rawArgs[0].startsWith("--") ? "candidates" : rawArgs[0];
      const restArgs = !rawArgs.length || rawArgs[0].startsWith("--") ? rawArgs : rawArgs.slice(1);
      const args = [sub, ...restArgs];
      if (!args.some((a) => a === "--vault" || a === "--root" || a.startsWith("--vault=") || a.startsWith("--root="))) args.push("--vault", S.vaultPath);
      if (!args.some((a) => a === "--agent-id" || a.startsWith("--agent-id="))) args.push("--agent-id", S.agentId);
      if (["candidates", "propose", "mark"].includes(sub) && !args.some((a) => a === "--runtime-root" || a.startsWith("--runtime-root="))) {
        args.push("--runtime-root", runtimeRoot(S.vaultPath));
      }
      out = py(`${sharedName}/scripts/wiki_promote.py`, args, undefined, { propagateExit: true });
      break;
    }
    case "gates": {
      const gatesRaw = passthroughArgs();
      const sub = findSubcommand(gatesRaw, ["check-all", "list"], new Set(["--vault", "--root", "--agent", "--only", "--stale-days"]));
      const gatesArgs = sub ? gatesRaw : ["check-all", ...gatesRaw];
      out = py(`${sharedName}/scripts/memory_gates.py`, gatesArgs, undefined, { propagateExit: true });
      break;
    }
    case "auto-apply": {
      const autoRaw = passthroughArgs();
      const sub = findSubcommand(
        autoRaw,
        ["plan", "run", "rollback", "audit"],
        new Set(["--vault", "--root", "--runtime-root", "--agent-id", "--policy", "--proposal-id", "--limit"])
      );
      const autoArgs = sub ? autoRaw : ["plan", ...autoRaw];
      const finalArgs = [];
      if (!autoArgs.some((a) => a === "--vault" || a === "--root" || a.startsWith("--vault=") || a.startsWith("--root="))) finalArgs.push("--vault", S.vaultPath);
      if (!autoArgs.some((a) => a === "--agent-id" || a.startsWith("--agent-id="))) finalArgs.push("--agent-id", S.agentId);
      out = py(`${sharedName}/scripts/auto_apply.py`, [...finalArgs, ...autoArgs], undefined, { propagateExit: true });
      break;
    }
    case "context":
      out = require("./context").buildContext(typeof flags.cwd === "string" ? flags.cwd : process.cwd());
      break;
    default:
      out = usageText();
  }
  process.stdout.write(`${out}\n`);
}

module.exports = { appendToSection, isInside, listDrafts, main, otherPrivateRoots, init };

if (require.main === module) main();
