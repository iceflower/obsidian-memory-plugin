// obsidian-memory.js
// OpenCode V2 plugin port of https://github.com/kkonstvol-lab/obsidian-memory (MIT)
// Fully standalone: does not need the Claude Code plugin. Other agents may share the same vault,
// each with its own 12-<agentId>/ private folder.
//
// Architecture:
//   session.hook("context")     — inject bounded memory context (active → decisions → corrections → registries + wiki pointer)
//                                 and keep a session draft current (no session-end hook in OpenCode)
//   session.hook("compaction")  — auto-save a non-canonical session draft before compaction
//   permission.hook("evaluate") — memory isolation / append-only decisions / RAW originals / shared tool scripts → ask
//   tool.transform              — memory_* tools (memory, wiki, graph, operator)
//   storage                     — persist vault path across restarts
//
// Vault rules for wiki/graph/operator work live in <vault>/wiki/AGENTS.md (shared by every agent using the vault).
// Vault structure + Python tools are installed by this plugin's own memory_setup tool from
// ~/.config/opencode/obsidian-memory/assets/vault (override: OBSIDIAN_ASSETS_DIR).
// Claude Code plugin skills (OpenCode also scans ~/.claude/skills) are hidden via experimental.policies in opencode.jsonc.
// Config (every machine-specific value; nothing is hardcoded in commands/docs):
//   $OBSIDIAN_MEMORY_CONFIG > ${XDG_CONFIG_HOME:-~/.config}/opencode/obsidian-memory.json
//   keys: vaultPath, agentId, deviceId, language, python, maxContextChars (env OBSIDIAN_* overrides each key)
// v1 backup: obsidian-memory.js.v1.bak

import { readFileSync, writeFileSync, existsSync, lstatSync, chmodSync, renameSync, unlinkSync, mkdirSync, appendFileSync, readdirSync, realpathSync, statSync } from "fs"
import { join, resolve, relative, isAbsolute, sep, dirname, basename } from "path"
import { homedir, hostname } from "os"
import { createHash } from "crypto"
import { execFileSync, spawnSync } from "child_process"
import { fileURLToPath } from "url"

// ---------------------------------------------------------------------------
// Settings
// ---------------------------------------------------------------------------

function expandHome(p) {
  return String(p || "").replace(/^~(?=$|\/)/, homedir())
}

const CONFIG_FILE =
  process.env.OBSIDIAN_MEMORY_CONFIG ||
  join(process.env.XDG_CONFIG_HOME || join(homedir(), ".config"), "opencode", "obsidian-memory.json")

// "MacBook-Pro.local" → "macbook-pro"
function hostSlug() {
  return (
    hostname()
      .replace(/\.(local|lan|home)$/i, "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "") || "device"
  )
}

// The OS "Documents" folder, honoring XDG user dirs on Linux (e.g. ~/문서 on a Korean locale).
function documentsDir() {
  if (process.env.XDG_DOCUMENTS_DIR) return expandHome(process.env.XDG_DOCUMENTS_DIR.replace(/^\$HOME/, "~"))
  try {
    const dirs = readFileSync(join(process.env.XDG_CONFIG_HOME || join(homedir(), ".config"), "user-dirs.dirs"), "utf8")
    const m = dirs.match(/^XDG_DOCUMENTS_DIR="?([^"\n]+)"?/m)
    if (m) return expandHome(m[1].replace(/^\$HOME/, "~"))
  } catch {}
  return join(homedir(), "Documents")
}

function readConfigFile() {
  try {
    return JSON.parse(readFileSync(CONFIG_FILE, "utf8")) || {}
  } catch {
    return {}
  }
}

function loadSettings() {
  const file = readConfigFile()
  const env = process.env
  const pick = (envKey, key, fallback) => env[envKey] || (file[key] !== undefined && file[key] !== "" ? file[key] : fallback)
  const deviceId = String(pick("OBSIDIAN_DEVICE_ID", "deviceId", hostSlug()))
  const agentId = String(pick("OBSIDIAN_AGENT_ID", "agentId", `opencode-${deviceId}`))
  return {
    file,
    vaultPath: pick("OBSIDIAN_VAULT_PATH", "vaultPath", ""), // "" → plugin storage (legacy) → default
    agentId,
    deviceId,
    language: String(pick("OBSIDIAN_LANGUAGE", "language", "English")),
    python: String(pick("OBSIDIAN_PYTHON", "python", process.platform === "win32" ? "python" : "python3")),
    sharedName: String(pick("OBSIDIAN_SHARED_ROOT", "sharedRoot", "12-shared")),
    privateName: String(pick("OBSIDIAN_PRIVATE_ROOT", "privateRoot", `12-${agentId}`)),
    maxContextChars: Number(pick("OBSIDIAN_CONTEXT_MAX_CHARS", "maxContextChars", 20000)),
    autoApply: autoApplyPolicy(env.OBSIDIAN_AUTO_APPLY, file.autoApply),
  }
}

// Opt-in auto-apply policy (config key `autoApply`; env OBSIDIAN_AUTO_APPLY JSON overrides).
// Same contract as the Claude core (lib.js): off unless `enabled: true`; auto_apply.py enforces limits.
function autoApplyPolicy(envValue, fileValue) {
  if (envValue) {
    try {
      const parsed = JSON.parse(envValue)
      if (parsed && typeof parsed === "object") return parsed
    } catch {}
  }
  return fileValue && typeof fileValue === "object" ? fileValue : {}
}

// Same location as promotion.py default_runtime_root(): outside the vault, keyed by the vault path.
function runtimeRoot(vaultPath) {
  if (process.env.OBSIDIAN_MEMORY_RUNTIME_ROOT) return resolve(expandHome(process.env.OBSIDIAN_MEMORY_RUNTIME_ROOT))
  let real = resolve(vaultPath)
  try {
    real = realpathSync(real)
  } catch {}
  return join(homedir(), ".obsidian-memory", "runtime", createHash("sha256").update(real).digest("hex").slice(0, 16))
}

const CFG = loadSettings()
const AGENT_ID = CFG.agentId
const PRIVATE_NAME = CFG.privateName
const SHARED_NAME = CFG.sharedName || "12-shared"
const DEFAULT_VAULT = join(documentsDir(), "agent-memory")
const MAX_CONTEXT_CHARS = CFG.maxContextChars

function readExisting(filePath) {
  if (!filePath) return ""
  try {
    return readFileSync(filePath, "utf8").replace(/\r\n/g, "\n")
  } catch (err) {
    if (err && err.code === "ENOENT") return ""
    throw err
  }
}

function writeAtomic(filePath, content) {
  let mode
  try {
    const st = lstatSync(filePath)
    if (st.isSymbolicLink()) throw new Error(`refusing atomic write to symlink: ${filePath}`)
    mode = st.mode
  } catch (err) {
    if (!err || err.code !== "ENOENT") throw err
  }
  const dir = dirname(filePath)
  mkdirSync(dir, { recursive: true })
  const tmp = join(dir, `.${basename(filePath)}.tmp-${process.pid}-${Date.now()}-${Math.random().toString(16).slice(2)}`)
  try {
    writeFileSync(tmp, content, "utf8")
    if (mode !== undefined) chmodSync(tmp, mode)
    renameSync(tmp, filePath)
  } catch (err) {
    try {
      unlinkSync(tmp)
    } catch {}
    throw err
  }
}

function saveConfigFile(patch) {
  const next = { ...readConfigFile(), ...patch }
  writeAtomic(CONFIG_FILE, `${JSON.stringify(next, null, 2)}\n`)
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function sha1(...parts) {
  return createHash("sha1").update(parts.join("␟")).digest("hex").slice(0, 10)
}

function today() {
  const d = new Date()
  const pad = (n) => String(n).padStart(2, "0")
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function readSafe(filePath, maxChars = Infinity) {
  try {
    if (!filePath || !existsSync(filePath)) return ""
    const text = readFileSync(filePath, "utf8").replace(/\r\n/g, "\n")
    return text.length > maxChars ? `${text.slice(0, maxChars)}\n...[truncated]` : text
  } catch {
    return ""
  }
}

function isInside(target, dir) {
  const rel = relative(resolve(dir), resolve(target))
  return rel === "" || (!rel.startsWith("..") && !isAbsolute(rel))
}

function realish(p) {
  let cur = resolve(p)
  const tail = []
  while (!existsSync(cur) && dirname(cur) !== cur) {
    tail.unshift(basename(cur))
    cur = dirname(cur)
  }
  try {
    cur = realpathSync(cur)
  } catch {}
  return join(cur, ...tail)
}

function realishParent(p) {
  const abs = resolve(p)
  const parent = dirname(abs)
  if (parent === abs) return abs
  return join(realish(parent), basename(abs))
}

function escapeRegExp(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
}

function oneLine(text) {
  return String(text || "").replace(/\s*\n\s*/g, " ").trim()
}

function stripFrontmatter(md) {
  return md.replace(/^---\n[\s\S]*?\n---\n*/, "")
}

function resolveMemoryRoots(vaultPath) {
  if (!vaultPath) return null
  const vp = resolve(expandHome(vaultPath))
  if (!existsSync(vp)) return null
  return {
    vaultPath: vp,
    privateRoot: join(vp, PRIVATE_NAME),
    sharedRoot: join(vp, SHARED_NAME),
    draftRoot: join(vp, PRIVATE_NAME, "session-drafts"),
  }
}

function otherPrivateRoots(roots) {
  const out = new Set()
  const privateNorm = PRIVATE_NAME.replace(/\\/g, "/").replace(/^\/+|\/+$/g, "")
  try {
    for (const d of readdirSync(roots.vaultPath, { withFileTypes: true })) {
      let isDir = d.isDirectory()
      if (!isDir && d.isSymbolicLink()) {
        try {
          isDir = statSync(join(roots.vaultPath, d.name)).isDirectory()
        } catch {}
      }
      if (isDir && /^12-/.test(d.name) && d.name !== SHARED_NAME && d.name !== privateNorm) out.add(d.name)
    }
  } catch {}
  const canonicalTop = new Set(["12-shared", "wiki", "raw-sources", "templates", SHARED_NAME.toLowerCase()])
  try {
    const routing = JSON.parse(readFileSync(join(roots.sharedRoot, "memory_routing.json"), "utf8"))
    if (routing && typeof routing.agents === "object") {
      for (const [aid, info] of Object.entries(routing.agents)) {
        if (aid === AGENT_ID || !info || typeof info.vault_private_root !== "string") continue
        const raw = info.vault_private_root.trim()
        if (!raw || isAbsolute(raw) || /^[A-Za-z]:[\\/]/.test(raw) || raw.includes("\\")) continue
        const clean = raw.replace(/^\/+|\/+$/g, "")
        const parts = clean.split("/").filter(Boolean)
        const top = (parts[0] || "").toLowerCase()
        if (clean && parts.length && !parts.includes(".") && !parts.includes("..") && !canonicalTop.has(top) && clean.toLowerCase() !== privateNorm.toLowerCase()) {
          out.add(clean)
        }
      }
    }
  } catch {}
  return [...out]
}

// --- format-preserving writers (same formats as the Claude Code CLI) ---

const TEMPLATES = {
  "memory_active.md": () =>
    `---\nupdated: ${today()}\ntype: memory-active\nagent: ${AGENT_ID}\n---\n\n## Current Focus\n- none\n\n## Blockers\n- none\n\n## Recently Done\n`,
  "memory_corrections.md": () =>
    `---\ntype: memory-corrections\nagent: ${AGENT_ID}\n---\n\nPrepend-only log of logic/process mistakes (newest first). Not for style preferences.\n\n<!-- entries below -->\n`,
  "memory_improvements_backlog.md": () =>
    `---\ntype: memory-backlog\nagent: ${AGENT_ID}\n---\n\n## Active\n\n## In Progress\n\n## Done\n`,
}

function ensurePrivate(roots, name) {
  const file = join(roots.privateRoot, name)
  try {
    const st = lstatSync(file)
    if (st.isSymbolicLink()) throw new Error(`refusing to initialize symlink: ${file}`)
    return file
  } catch (err) {
    if (!err || err.code !== "ENOENT") throw err
  }
  mkdirSync(roots.privateRoot, { recursive: true })
  try {
    writeFileSync(file, TEMPLATES[name] ? TEMPLATES[name]() : "", { encoding: "utf8", flag: "wx" })
  } catch (err) {
    if (!err || err.code !== "EEXIST") throw err
  }
  return file
}

function appendToSection(md, heading, line) {
  const lines = md.split("\n")
  const start = lines.findIndex((l) => l.trim().toLowerCase() === `## ${heading}`.toLowerCase())
  if (start === -1) return `${md.replace(/\s*$/, "")}\n\n## ${heading}\n${line}\n`
  let end = lines.length
  for (let i = start + 1; i < lines.length; i += 1) {
    if (/^##\s+/.test(lines[i])) {
      end = i
      break
    }
  }
  const body = lines.slice(start + 1, end).filter((l) => l.trim() !== "- none")
  while (body.length && !body[body.length - 1].trim()) body.pop()
  body.push(line)
  const after = lines.slice(end)
  return [...lines.slice(0, start + 1), ...body, ...(after.length ? ["", ...after] : [""])].join("\n")
}

function bumpUpdated(md) {
  return md.replace(/^(---\r?\n[\s\S]*?\r?\n---(?=\r?\n|$))/, (fm) =>
    /^updated:[ \t]*.*$/m.test(fm) ? fm.replace(/^updated:[ \t]*.*$/m, `updated: ${today()}`) : fm
  )
}

// --- context builder ---

function latestSections(markdown, maxSections) {
  const out = []
  let sections = 0
  for (const line of markdown.split("\n")) {
    if (/^##\s+/.test(line)) sections += 1
    if (sections > maxSections) break
    if (sections > 0) out.push(line)
  }
  return out.join("\n").trim()
}

// Same selection rules as the Claude Code plugin's context.js, so both agents see the same decisions.
function gitValue(cwd, args) {
  try {
    return execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"], timeout: 3000 }).trim()
  } catch {
    return ""
  }
}

function repoInfo(cwd) {
  const root = gitValue(cwd, ["rev-parse", "--show-toplevel"])
  if (!root) return { cwd, gitRoot: "", branch: "", needles: [cwd ? cwd.split(sep).pop() : ""].filter(Boolean) }
  const branch = gitValue(root, ["branch", "--show-current"])
  const remoteSlug = gitValue(root, ["remote", "get-url", "origin"])
    .replace(/^git@[^:]+:/, "")
    .replace(/^https?:\/\/[^/]+\//, "")
    .replace(/\.git$/, "")
  return { cwd, gitRoot: root, branch, needles: [root.split(sep).pop(), remoteSlug].filter(Boolean) }
}

function isInactiveDecision(line) {
  return /\bStatus:\s*(?:superseded|review|archived)\b/i.test(line)
}

// Decisions are a line-based log. Exclude superseded/review/archived lines even for small files.
function decisionsExcerpt(md, needles, maxChars) {
  const body = stripFrontmatter(md).trim()
  if (!body) return ""
  const allLines = body.split("\n").filter((l) => /^-\s/.test(l))
  if (!allLines.length) return body.length <= maxChars ? body : `${body.slice(0, maxChars)}\n...[truncated]`
  const activeLines = allLines.filter((l) => !isInactiveDecision(l))
  if (!activeLines.length) return ""
  const activeText = activeLines.join("\n")
  if (activeText.length <= maxChars) return activeText
  const lower = needles.map((n) => n.toLowerCase()).filter((n) => n.length >= 3)
  const relevant = activeLines.filter((l) => lower.some((n) => l.toLowerCase().includes(n)))
  const picked = [...new Set([...relevant, ...activeLines.slice(-20)])]
  while (picked.length > 1 && picked.join("\n").length > maxChars) picked.shift() // keep newest
  return `(${activeLines.length} active decisions total — showing repo-relevant + newest; use memory_search for more)\n${picked.join("\n")}`
}

// Section-based registries (memory_projects/tools/repos): repo-matching sections, else the first two.
function sectionExcerpt(md, needles, maxChars) {
  const body = stripFrontmatter(md)
  if (!body.trim()) return ""
  const lower = needles.map((n) => n.toLowerCase()).filter((n) => n.length >= 3)
  const sections = body.split(/(?=^#{2,3}\s+)/m)
  const matches = sections.filter((s) => lower.some((n) => s.toLowerCase().includes(n)))
  const text = (matches.length ? matches : sections.slice(0, 2)).join("\n").trim()
  return text.length > maxChars ? `${text.slice(0, maxChars)}\n...[truncated]` : text
}

function wikiSummary(vaultPath) {
  const wikiDir = join(vaultPath, "wiki")
  if (!existsSync(wikiDir)) return ""
  const counts = []
  for (const d of ["summaries", "entities", "concepts", "synthesis", "domains"]) {
    try {
      counts.push(`${d} ${readdirSync(join(wikiDir, d)).filter((f) => f.endsWith(".md")).length}`)
    } catch {}
  }
  for (const d of ["wings", "drawers"]) {
    const dir = join(wikiDir, d)
    if (existsSync(dir)) {
      try {
        counts.push(`${d} ${readdirSync(dir).filter((f) => f.endsWith(".md")).length}`)
      } catch {}
    }
  }
  return `- LLM Wiki: ${counts.join(" · ")} — before any INGEST/QUERY/LINT/graph work read \`wiki/AGENTS.md\` (memory_read path "wiki/AGENTS.md"); workflows: /obsidian-memory:wiki, /obsidian-memory:wiki-ingest, /obsidian-memory:wiki-lint, /obsidian-memory:wiki-promote, /obsidian-memory:vault-ops`
}

// Same rules as context.js lessonRules: active + (human_reviewed or auto_activated) lessons, `rule` line,
// highest impact first; auto-activated ones are marked "(auto)".
function lessonRules(lessonsDir, maxChars) {
  let files = []
  try {
    files = readdirSync(lessonsDir).filter((f) => f.endsWith(".md") && f.toLowerCase() !== "readme.md")
  } catch {
    return ""
  }
  const field = (fm, key) => {
    const m = fm.match(new RegExp(`^${key}:[ \\t]*(.*)$`, "m"))
    if (!m) return ""
    const v = m[1].trim()
    if (/^".*"$/.test(v)) return v.slice(1, -1).replace(/\\"/g, '"')
    if (/^'.*'$/.test(v)) return v.slice(1, -1).replace(/''/g, "'")
    return v
  }
  const rows = []
  for (const f of files) {
    const m = readSafe(join(lessonsDir, f), 20000).match(/^---\n([\s\S]*?)\n---/)
    if (!m) continue
    const fm = m[1]
    const reviewed = field(fm, "human_reviewed") === "true"
    const auto = field(fm, "auto_activated") === "true"
    if (field(fm, "status") !== "active" || (!reviewed && !auto)) continue
    const rule = field(fm, "rule")
    if (!rule) continue
    rows.push({
      id: field(fm, "id") || f.replace(/\.md$/, ""),
      auto: !reviewed,
      rule,
      impact: Number(field(fm, "impact_1_5")) || 0,
      confirmed: Number(field(fm, "confirmed_count")) || 0,
    })
  }
  rows.sort((a, b) => b.impact - a.impact || b.confirmed - a.confirmed || a.id.localeCompare(b.id))
  const picked = []
  for (const r of rows) {
    const line = `- \`${r.id}\`${r.auto ? " (auto)" : ""}: ${r.rule}`
    if (picked.length && [...picked, line].join("\n").length > maxChars) break
    picked.push(line)
  }
  if (!picked.length) return ""
  const more = rows.length - picked.length
  return [
    "Rules from your own repeated mistakes — apply them before acting in the matching situation. (auto) = activated by the auto-apply policy, not yet human-reviewed.",
    ...picked,
    ...(more ? [`(${more} more active lesson(s) not shown — read the lessons/ files directly)`] : []),
  ].join("\n")
}

// Opt-in (config `autoApply.recall.enabled: true`): memory_recall.py candidates for the current repo.
function recallCandidates(roots, repo) {
  const policy = (CFG.autoApply && CFG.autoApply.recall) || {}
  if (policy.enabled !== true) return ""
  const script = join(roots.sharedRoot, "scripts", "memory_recall.py")
  // memory_recall matches ALL query terms, so run one query per repo identifier and merge.
  const queries = [...new Set([...(repo.needles || []).map((n) => String(n).split("/").pop()), repo.branch]
    .filter((n) => n && n.length >= 3 && !/^(main|master|develop|dev|trunk|HEAD)$/i.test(n)))].slice(0, 3)
  if (!queries.length || !existsSync(script)) return ""
  const limit = Math.max(1, Math.min(Number(policy.limit) || 5, 20))
  const maxChars = Math.max(200, Number(policy.maxChars) || 1500)
  const byPath = new Map()
  for (const query of queries) {
    try {
      const out = execFileSync(CFG.python, [script, "--query", query, "--vault", roots.vaultPath, "--agent-id", AGENT_ID, "--cwd", repo.cwd || roots.vaultPath, "--limit", String(limit * 3), "--json"], {
        encoding: "utf8",
        timeout: 5000,
        env: toolEnv(),
        stdio: ["ignore", "pipe", "ignore"],
      })
      for (const r of JSON.parse(out).results || []) {
        const prev = byPath.get(r.path)
        if (!prev || Number(r.score) > Number(prev.score)) byPath.set(r.path, r)
      }
    } catch {}
  }
  // Files the context already injects (or pure navigation pages) are not useful recall candidates.
  const skipExact = new Set([
    `${PRIVATE_NAME}/memory_active.md`,
    `${PRIVATE_NAME}/memory_corrections.md`,
    `${SHARED_NAME}/memory_decisions.md`,
    `${SHARED_NAME}/memory_projects.md`,
    `${SHARED_NAME}/memory_repos.md`,
    `${SHARED_NAME}/memory_tools.md`,
    "wiki/index.md",
    "wiki/log.md",
    "wiki/AGENTS.md",
    "wiki/CLAUDE.md",
  ])
  const rows = [...byPath.values()]
    .filter((r) => {
      const p = String(r.path || "")
      return !skipExact.has(p) && !p.startsWith(`${PRIVATE_NAME}/lessons/`) && !p.startsWith("wiki/drawers/")
    })
    .sort((a, b) => Number(b.score) - Number(a.score))
    .slice(0, limit)
  const query = queries.join(", ")
  const lines = []
  for (const r of rows) {
    const line = `- \`${r.path}\` (${r.type || "?"}): ${String(r.snippet || "").replace(/\s+/g, " ").slice(0, 200)}`
    if ([...lines, line].join("\n").length > maxChars) break
    lines.push(line)
  }
  if (!lines.length) return ""
  return [`Recall candidates for \`${query}\` (advisory — read the page before relying on it):`, ...lines].join("\n")
}

function toolEnv() {
  return {
    ...process.env,
    OBSIDIAN_AGENT_ID: AGENT_ID,
    OBSIDIAN_PRIVATE_ROOT: PRIVATE_NAME,
    OBSIDIAN_SHARED_ROOT: SHARED_NAME,
    OBSIDIAN_DEVICE_ID: CFG.deviceId,
    OBSIDIAN_AUTO_APPLY: JSON.stringify(CFG.autoApply || {}),
    PYTHONDONTWRITEBYTECODE: "1",
  }
}

// Opt-in (config `autoApply.enabled: true`): after a draft save, apply policy-eligible proposals and
// lesson activations via auto_apply.py. Throttled (10 min) and never throws.
const AUTO_APPLY_INTERVAL_MS = 10 * 60 * 1000
function maybeAutoApply(roots) {
  if (!CFG.autoApply || CFG.autoApply.enabled !== true) return
  const script = join(roots.sharedRoot, "scripts", "auto_apply.py")
  if (!existsSync(script)) return
  const marker = join(runtimeRoot(roots.vaultPath), "auto-apply", `last-run-${AGENT_ID}`)
  try {
    if (Date.now() - statSync(marker).mtimeMs < AUTO_APPLY_INTERVAL_MS) return
  } catch {}
  try {
    mkdirSync(dirname(marker), { recursive: true })
    writeFileSync(marker, new Date().toISOString(), "utf8")
    execFileSync(CFG.python, [script, "--vault", roots.vaultPath, "--agent-id", AGENT_ID, "run", "--json"], {
      cwd: roots.vaultPath,
      encoding: "utf8",
      timeout: 15000,
      env: toolEnv(),
      stdio: ["ignore", "pipe", "ignore"],
    })
  } catch {}
}

function buildContext(roots, repo) {
  const others = otherPrivateRoots(roots)
  const drafts = listDrafts(roots)
  const header = [
    `## Obsidian Memory (persistent memory vault)`,
    `Vault: \`${roots.vaultPath}\` · agent_id: \`${AGENT_ID}\` · device_id: \`${CFG.deviceId}\` · private: \`${PRIVATE_NAME}/\` · shared: \`${SHARED_NAME}/\`` +
      (others.length ? ` · other agents (private — do NOT read/write unless the user asks): ${others.map((o) => `\`${o}/\``).join(", ")}` : ""),
    `- Language: write every vault entry (memory, decisions, corrections, wiki pages, log lines) and reply to the user in **${CFG.language}** (config \`language\`). Keep identifiers, paths and commands as-is.`,
    "- Memory tools: memory_done (finished work), memory_focus, memory_decision (durable shared rule, append-only; attribution 'user' when the user stated it), memory_correction (your process mistake), memory_backlog, memory_search, memory_recall (approved scoped candidates), memory_read, memory_append (private file; path = file name only, e.g. 'memory_active.md').",
    "- Wiki/graph/operator tools: memory_wiki_lint, memory_wiki_promote, memory_raw_intake, memory_raw_record, memory_graph, memory_retrieve, memory_op. Vault install/repair/tool update: memory_setup.",
    "- Write only when it makes future work safer/faster/more accurate. Never store secrets. No H1 duplicating the file name in vault notes.",
    "- Always use the memory_* tools; never run another agent's memory CLI/scripts (e.g. the Claude Code plugin's memory.js), which would write under that agent's id.",
    `- Session: cwd=${repo.cwd}${repo.gitRoot ? ` · repo=${repo.gitRoot.split(sep).pop()}${repo.branch ? `@${repo.branch}` : ""}` : ""}`,
  ]
  const wiki = wikiSummary(roots.vaultPath)
  if (wiki) header.push(wiki)
  if (drafts.length) header.push(`- ${drafts.length} unreviewed session draft(s) in \`${PRIVATE_NAME}/session-drafts/\` — suggest \`/obsidian-memory:session-summary\` when convenient.`)

  const parts = []
  const add = (title, body) => body && body.trim() && parts.push(`### ${title}\n${body.trim()}`)
  add(`${PRIVATE_NAME}/memory_active.md`, stripFrontmatter(readSafe(join(roots.privateRoot, "memory_active.md"), 3500)))
  add(`${SHARED_NAME}/memory_decisions.md`, decisionsExcerpt(readSafe(join(roots.sharedRoot, "memory_decisions.md")), repo.needles, 5000))
  add(`${PRIVATE_NAME}/memory_corrections.md (latest 3)`, latestSections(readSafe(join(roots.privateRoot, "memory_corrections.md"), 8000), 3))
  add(`${PRIVATE_NAME}/lessons (active)`, lessonRules(join(roots.privateRoot, "lessons"), 2500))
  add("memory_recall (auto-injected)", recallCandidates(roots, repo))
  for (const f of ["memory_projects.md", "memory_repos.md", "memory_tools.md"]) {
    add(`${SHARED_NAME}/${f}`, sectionExcerpt(readSafe(join(roots.sharedRoot, f), 12000), repo.needles, 1500))
  }
  let text = [header.join("\n"), ...parts].join("\n\n")
  if (text.length > MAX_CONTEXT_CHARS) text = `${text.slice(0, MAX_CONTEXT_CHARS)}\n...[truncated; read files directly]`
  return text
}

function listDrafts(roots) {
  try {
    return readdirSync(roots.draftRoot)
      .filter((f) => f.endsWith(".md"))
      .filter((f) => /^status:\s*draft\s*$/m.test(readSafe(join(roots.draftRoot, f), 2000)))
      .sort()
  } catch {
    return []
  }
}

// --- session drafts (mirrors the Claude Code plugin's autosave.js) ---

// Claude saves a draft at SessionEnd; OpenCode has no session-end hook, so the draft is
// refreshed on every request instead (latest state wins). Same threshold as Claude's SessionEnd.
const MIN_PROMPTS_FOR_SESSION_END = 3

function partsOf(content) {
  if (typeof content === "string") return [{ type: "text", text: content }]
  return Array.isArray(content) ? content.filter(Boolean) : []
}

function textOf(content) {
  return partsOf(content)
    .filter((p) => p.type === "text" && typeof p.text === "string")
    .map((p) => p.text)
    .join("\n")
}

function clip(text, max) {
  const t = String(text || "").replace(/<system-reminder>[\s\S]*?<\/system-reminder>/g, "").replace(/\s+/g, " ").trim()
  return t.length > max ? `${t.slice(0, max)}…` : t
}

function parseMessages(messages) {
  const result = { prompts: [], files: new Set(), commands: [], lastAssistant: "" }
  for (const m of messages || []) {
    if (m.role === "user") {
      const text = textOf(m.content).trim()
      if (text && !/^<(system-reminder|command-)/.test(text)) result.prompts.push(clip(text, 400))
      continue
    }
    if (m.role !== "assistant") continue
    const text = textOf(m.content).trim()
    if (text) result.lastAssistant = text
    for (const p of partsOf(m.content)) {
      if (!/tool/.test(String(p.type))) continue
      const input = p.input || p.args || {}
      const name = String(p.toolName || p.name || p.tool || "").toLowerCase()
      const file = input.filePath || input.file_path || input.path
      if (file && /write|edit|patch/.test(name)) result.files.add(String(file))
      if (input.command && /bash|shell/.test(name)) result.commands.push(clip(input.command, 200))
    }
  }
  return result
}

function saveDraft(roots, repo, { sessionID, messages, trigger, minPrompts = 1 }) {
  const t = parseMessages(messages)
  if (!t.prompts.length) return
  if (t.prompts.length < minPrompts && t.files.size === 0) return
  const day = today()
  mkdirSync(roots.draftRoot, { recursive: true })
  const draftPath = join(roots.draftRoot, `draft-${day}-${AGENT_ID}-${sha1(AGENT_ID, sessionID || "unknown", day)}.md`)
  // One draft per session per day; refresh it unless it was already reviewed.
  if (existsSync(draftPath) && !/^status:\s*draft\s*$/m.test(readSafe(draftPath, 2000))) return
  const prompts = t.prompts.slice(-12)
  const list = (items, fmt) => (items.length ? items.map(fmt).join("\n") : "- (none)")
  const draft = [
    "---",
    "type: session-draft",
    "status: draft",
    "canonical: false",
    `agent_id: ${JSON.stringify(String(AGENT_ID))}`,
    `session_id: ${JSON.stringify(String(sessionID || "unknown"))}`,
    `session_date: ${day}`,
    `updated: ${new Date().toISOString()}`,
    `trigger: ${JSON.stringify(String(trigger || ""))}`,
    `cwd: ${JSON.stringify(String(repo.cwd || ""))}`,
    repo.branch ? `branch: ${JSON.stringify(String(repo.branch))}` : null,
    "tags:",
    "  - memory",
    "  - session-draft",
    "---",
    "",
    "> Autosaved draft — not canonical memory until reviewed with /obsidian-memory:session-summary.",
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
    .join("\n")
  writeAtomic(draftPath, draft)
  maybeAutoApply(roots)
}

// --- vault setup (own copy of the vault assets; idempotent and non-destructive) ---
//   - existing notes are never overwritten
//   - tool scripts (*.py) are only replaced with updateTools (they are plugin-owned code)

function assetsDir() {
  const candidates = [
    process.env.OBSIDIAN_ASSETS_DIR,
    (() => {
      try {
        return fileURLToPath(new URL("../obsidian-memory/assets/vault", import.meta.url))
      } catch {
        return ""
      }
    })(),
    (() => {
      try {
        return fileURLToPath(new URL("../../shared/vault", import.meta.url)) // running from the repo checkout
      } catch {
        return ""
      }
    })(),
    join(process.env.XDG_CONFIG_HOME || join(homedir(), ".config"), "opencode", "obsidian-memory", "assets", "vault"),
  ]
  return candidates.find((p) => p && existsSync(join(p, "wiki", "AGENTS.md"))) || ""
}

const SETUP_DIRS = [
  "wiki/summaries", "wiki/entities", "wiki/concepts", "wiki/synthesis", "wiki/domains", "wiki/wings", "wiki/drawers",
  "raw-sources/converted", "raw-sources/provenance", "raw-sources/pdfs", "raw-sources/00 RAW INBOX", "raw-sources/quarantine",
  "templates", `${SHARED_NAME}/scripts`, `${SHARED_NAME}/graph`,
]

function setupPlan(assets, vaultPath) {
  const items = [] // { src, dest, kind: note|tool|state, render }
  const add = (src, dest, kind, render = false) => items.push({ src: join(assets, src), dest: join(vaultPath, dest), kind, render })
  const ls = (d) => {
    try {
      return readdirSync(join(assets, d))
    } catch {
      return []
    }
  }
  add("wiki/AGENTS.md", "wiki/AGENTS.md", "note", true)
  add("wiki/index.md", "wiki/index.md", "note", true)
  add("wiki/log.md", "wiki/log.md", "note", true)
  for (const f of ls("templates")) if (f.endsWith(".md")) add(`templates/${f}`, `templates/${f}`, "note")
  for (const f of ls("scripts")) if (f.endsWith(".py")) add(`scripts/${f}`, `${SHARED_NAME}/scripts/${f}`, "tool")
  for (const f of ls("graph")) if (f.endsWith(".py") || f === "requirements.txt") add(`graph/${f}`, `${SHARED_NAME}/graph/${f}`, "tool")
  add("graph/review-state.jsonl", `${SHARED_NAME}/graph/review-state.jsonl`, "state")
  add("memory_routing.json", `${SHARED_NAME}/memory_routing.json`, "note")
  add("gitignore", ".gitignore", "note")
  return items.filter((it) => existsSync(it.src))
}

// Register this agent in 12-shared/memory_routing.json (other agents are kept). "" when nothing to do.
function routingUpdate(text) {
  let data
  try {
    data = JSON.parse(text)
  } catch {
    return ""
  }
  data.agents = data.agents || {}
  if (data.agents[AGENT_ID]) return ""
  data.agents[AGENT_ID] = {
    runtime: "OpenCode plugin (obsidian-memory)",
    device: CFG.deviceId,
    vault_private_root: PRIVATE_NAME,
    vault_private_files: Object.keys(TEMPLATES),
    drafts: `${PRIVATE_NAME}/session-drafts`,
  }
  return `${JSON.stringify(data, null, 2)}\n`
}

function runSetup(roots, { apply = false, updateTools = false } = {}) {
  const assets = assetsDir()
  if (!assets) return "vault assets not found. Expected ~/.config/opencode/obsidian-memory/assets/vault (or set OBSIDIAN_ASSETS_DIR)."
  const rel = (p) => relative(roots.vaultPath, p)
  const lines = []
  for (const d of SETUP_DIRS) {
    const full = join(roots.vaultPath, d)
    if (!existsSync(full)) {
      lines.push(`mkdir   ${d}/`)
      if (apply) mkdirSync(full, { recursive: true })
    }
  }
  for (const it of setupPlan(assets, roots.vaultPath)) {
    let content = readFileSync(it.src, "utf8")
    if (it.render) content = content.replace(/\{\{date\}\}/g, today()).replace(/\{\{language\}\}/g, CFG.language)
    if (it.src.endsWith("memory_routing.json")) {
      const next = routingUpdate(existsSync(it.dest) ? readFileSync(it.dest, "utf8") : content)
      if (next) {
        lines.push(`${existsSync(it.dest) ? "update " : "create "} ${rel(it.dest)}  (register agent ${AGENT_ID})`)
        if (apply) {
          mkdirSync(dirname(it.dest), { recursive: true })
          writeFileSync(it.dest, next, "utf8")
        }
        continue
      }
    }
    if (!existsSync(it.dest)) {
      lines.push(`create  ${rel(it.dest)}`)
      if (apply) {
        mkdirSync(dirname(it.dest), { recursive: true })
        writeFileSync(it.dest, content, "utf8")
      }
    } else if (it.kind === "tool" && readFileSync(it.dest, "utf8") !== content) {
      if (updateTools) {
        lines.push(`update  ${rel(it.dest)}`)
        if (apply) writeFileSync(it.dest, content, "utf8")
      } else {
        lines.push(`differs ${rel(it.dest)}  (kept; use updateTools=true to replace)`)
      }
    }
  }
  // private & shared decisions files + drafts folder (same as the CLI's `init`)
  for (const name of Object.keys(TEMPLATES)) {
    if (!existsSync(join(roots.privateRoot, name))) {
      lines.push(`create  ${PRIVATE_NAME}/${name}`)
      if (apply) ensurePrivate(roots, name)
    }
  }
  const decisionsFile = join(roots.sharedRoot, "memory_decisions.md")
  if (!existsSync(decisionsFile)) {
    lines.push(`create  ${SHARED_NAME}/memory_decisions.md`)
    if (apply) {
      mkdirSync(roots.sharedRoot, { recursive: true })
      writeFileSync(decisionsFile, `---\ntype: memory-decisions\nupdated: ${today()}\n---\n\nAppend-only log of durable decisions.\n\n`, "utf8")
    }
  }
  if (!existsSync(roots.draftRoot)) {
    lines.push(`mkdir   ${PRIVATE_NAME}/session-drafts/`)
    if (apply) mkdirSync(roots.draftRoot, { recursive: true })
  }
  if (!lines.length) return `vault already set up — nothing to do (assets: ${assets})`
  return `${apply ? "SETUP applied" : "SETUP dry-run (call again with apply=true to write)"} — ${roots.vaultPath}\n${lines.map((l) => `  ${l}`).join("\n")}`
}

// --- vault tools (Python, installed into 12-shared/ by memory_setup) ---

const OPS = [
  "bridge_health", "branch_close_pack", "decision_review_board", "lesson_lint", "lesson_review_board",
  "operation_registry", "release_status", "release_surface_check", "retrieval_eval", "skill_repo_audit",
  "wiki_lint", "raw_intake", "wiki_review", "promotion", "wiki_reconcile", "wiki_promote", "memory_consolidate", "memory_recall", "memory_activity", "multimodal_ingest",
  "inbox_triage", "raw_inbox_import", "pdf_conversion_plan", "raw_provenance", "git_raw_guard",
  "compile_drawers", "graph_review", "session_registry", "operator_readiness", "script_auditor",
  "memory_gates", "next_best_tests", "vault_lock", "auto_apply",
]
const AGENT_OPS = ["branch_close_pack", "bridge_health", "decision_review_board", "lesson_lint", "lesson_review_board"]

function runPy(roots, script, args = [], cwd, { throwOnError = false, extraEnv = {} } = {}) {
  const full = join(roots.vaultPath, script)
  if (!existsSync(full)) {
    const msg = `${script} not installed. Run the memory_setup tool (apply=true) first.`
    if (throwOnError) throw new Error(msg)
    return msg
  }
  try {
    return execFileSync(CFG.python, [full, ...args], {
      cwd: cwd || roots.vaultPath,
      encoding: "utf8",
      maxBuffer: 32 * 1024 * 1024,
      timeout: 120000,
      env: { ...toolEnv(), ...extraEnv },
    }).trimEnd()
  } catch (e) {
    const stdoutText = (e.stdout || "").trimEnd()
    const stderrText = (e.stderr || "").trimEnd()
    if (throwOnError) {
      throw new Error([stderrText, stdoutText].filter(Boolean).join("\n") || `exit ${e.status ?? 1}`)
    }
    return `${stdoutText}\n${stderrText}\n(exit ${e.status})`.trim()
  }
}

function splitArgs(raw) {
  const s = String(raw || "")
  const out = []
  let cur = ""
  let inToken = false
  let quote = ""
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i]
    if (quote === "'") {
      if (ch === "'") quote = ""
      else cur += ch
      continue
    }
    if (quote === '"') {
      if (ch === "\\") {
        const next = s[i + 1]
        if (next === '"' || next === "\\" || next === "$" || next === "`") {
          cur += next
          i += 1
        } else {
          cur += ch
        }
      } else if (ch === '"') {
        quote = ""
      } else {
        cur += ch
      }
      continue
    }
    if (/\s/.test(ch)) {
      if (inToken) {
        out.push(cur)
        cur = ""
        inToken = false
      }
      continue
    }
    if (ch === "'" || ch === '"') {
      quote = ch
      inToken = true
    } else if (ch === "\\" && i + 1 < s.length) {
      cur += s[i + 1]
      i += 1
      inToken = true
    } else {
      cur += ch
      inToken = true
    }
  }
  if (inToken) out.push(cur)
  return out
}

// --- permission policy (mirrors the Claude Code guard hook) ---

function permissionReasonForTarget(roots, target) {
  if (target === realish(CONFIG_FILE) || target === realishParent(CONFIG_FILE)) {
    return "The obsidian-memory config holds the opt-in autoApply policy (automatic canonical writes). Change it only on an explicit user request."
  }
  const vault = realish(roots.vaultPath)
  const lexVault = resolve(expandHome(roots.vaultPath))
  const root = isInside(target, vault) ? vault : isInside(target, lexVault) ? lexVault : null
  if (!root) return null
  const privReal = realish(roots.privateRoot)
  const privLex = resolve(expandHome(roots.privateRoot))
  if (!isInside(target, privReal) && !isInside(target, privLex)) {
    for (const relPriv of otherPrivateRoots(roots)) {
      if (isInside(target, realish(resolve(vault, relPriv))) || isInside(target, resolve(lexVault, relPriv))) {
        return `\`${relPriv}/\` is another agent's private memory (memory isolation). Only with explicit user request.`
      }
    }
  }
  const parts = relative(root, target).split(sep)
  if ((parts[0] === "12-shared" || parts[0] === SHARED_NAME) && parts[1] === "locks") {
    return `${parts[0]}/locks/ holds cross-device lease records — change them only through vault_lock.py / memory_activity claim/complete.`
  }
  if (/^12-/.test(parts[0]) && parts[0] !== SHARED_NAME && parts[0] !== PRIVATE_NAME && !isInside(target, privReal)) {
    return `\`${parts[0]}/\` is another agent's private memory (memory isolation). Only with explicit user request.`
  }
  if ((parts[0] === "12-shared" || parts[0] === SHARED_NAME) && parts[1] === "memory_decisions.md") {
    return "memory_decisions.md is an append-only shared log — use memory_decision. Superseding entries needs user approval."
  }
  if ((parts[0] === "12-shared" || parts[0] === SHARED_NAME) && parts[1] === "wiki_promote_state.jsonl") {
    return "wiki_promote_state.jsonl tracks memory-to-wiki promotion state — change it only through wiki_promote.py or promotion.py."
  }
  if (parts[0] === "raw-sources" && ["pdfs", "00 RAW INBOX"].includes(parts[1]) && existsSync(target)) {
    return "RAW originals are never overwritten (same name + different hash → quarantine/report)."
  }
  if ((parts[0] === "12-shared" || parts[0] === SHARED_NAME) && ["scripts", "graph"].includes(parts[1]) && target.endsWith(".py")) {
    return "Shared tool scripts are plugin-managed (memory_setup with updateTools=true); editing affects every agent."
  }
  return null
}

function permissionReason(roots, resource, baseDir) {
  if (!roots || typeof resource !== "string") return null
  const expanded = expandHome(resource)
  const abs = resolve(baseDir || process.cwd(), expanded)
  for (const cand of [...new Set([realishParent(abs), realish(abs), abs])]) {
    const reason = permissionReasonForTarget(roots, cand)
    if (reason) return reason
  }
  return null
}

function readIsolationReason(roots, resource, baseDir) {
  if (!roots || typeof resource !== "string") return null
  const abs = resolve(baseDir || process.cwd(), expandHome(resource))
  const vault = realish(roots.vaultPath)
  const lexVault = resolve(expandHome(roots.vaultPath))
  const privReal = realish(roots.privateRoot)
  const privLex = resolve(expandHome(roots.privateRoot))
  for (const cand of [...new Set([realishParent(abs), realish(abs), abs])]) {
    const root = isInside(cand, vault) ? vault : isInside(cand, lexVault) ? lexVault : null
    if (!root) continue
    if (isInside(cand, privReal) || isInside(cand, privLex)) continue
    for (const relPriv of otherPrivateRoots(roots)) {
      if (isInside(cand, realish(resolve(vault, relPriv))) || isInside(cand, resolve(lexVault, relPriv))) {
        return `\`${relPriv}/\` is another agent's private memory (memory isolation). Read it only on an explicit user request.`
      }
    }
    const parts = relative(root, cand).split(sep)
    if (/^12-/.test(parts[0]) && parts[0] !== SHARED_NAME && parts[0] !== PRIVATE_NAME) {
      return `\`${parts[0]}/\` is another agent's private memory (memory isolation). Read it only on an explicit user request.`
    }
  }
  return null
}

function hasCrossAgentFlags(args) {
  for (let i = 0; i < args.length; i += 1) {
    const tok = String(args[i] || "")
    if (tok === "--private-root" || tok.startsWith("--private-root=")) {
      return "Direct `--private-root` overrides are blocked by memory isolation."
    }
    if (tok === "--agent" || tok === "--agent-id") {
      const val = String(args[i + 1] || "").trim()
      if (val && val !== AGENT_ID) return `Cross-agent flag \`${tok} ${val}\` is blocked by memory isolation.`
    } else if (tok.startsWith("--agent=") || tok.startsWith("--agent-id=")) {
      const val = tok.slice(tok.indexOf("=") + 1).trim()
      if (val && val !== AGENT_ID) return `Cross-agent flag \`${tok}\` is blocked by memory isolation.`
    }
  }
  return null
}

function shellPermissionReason(roots, command, baseDir) {
  const cmd = String(command || "")
  if (!cmd.trim() || !roots) return null
  if (/\b(?:OBSIDIAN_(?:AGENT_ID|PRIVATE_ROOT|SHARED_ROOT|MEMORY_CONFIG|AUTO_APPLY|RUNTIME|VAULT_PATH)|CLAUDE_PLUGIN_OPTION_(?:AGENT_ID|VAULT_PATH))\s*=/.test(cmd)) {
    return "Overriding OBSIDIAN_* agent/root environment variables requires explicit user approval."
  }
  if (/\b(?:memory\.js|(?:wiki_promote|promotion|auto_apply|memory_recall|memory_activity|vault_lock|decision_review_board|retrieval_eval|memory_consolidate|bridge_health|compile_drawers|graph_review|memory_gates|operator_readiness|session_registry|lesson_lint|lesson_review_board)\.py)\b/.test(cmd)) {
    for (const m of cmd.matchAll(/--agent(?:-id)?(?:=|\s+)(?:"([^"]+)"|'([^']+)'|([^\s'"`;|&]+))/g)) {
      const id = (m[1] || m[2] || m[3] || "").trim()
      if (id && id !== AGENT_ID) return "Running vault tools as another agent requires explicit user approval."
    }
    if (/--private-root(?:=|\s+)/.test(cmd)) return "Using `--private-root` overrides requires explicit user approval."
  }
  if (/\bMEMORY_OPERATOR_APPROVED\s*=\s*["']?1["']?/.test(cmd) || /\b(?:promotion\.py["']?\s+(?:approve|apply|reject)|auto_apply\.py["']?\s+(?:run|rollback))\b/.test(cmd) || /\b(?:decision_review_board|vault_lock|memory_consolidate|wiki_reconcile|raw_intake|compile_drawers|memory_activity|multimodal_ingest|raw_inbox_import|retrieval_eval)\.py["']?[^;\n|&]*\s--(?:apply|mark)(?:=|\b)/.test(cmd) || /\bgraph_review\.py["']?[^;\n|&]*\smark\b/.test(cmd)) {
    return "Approval-gated canonical apply or auto-apply commands require explicit user approval."
  }
  const writeRe = /(^|[^<>&0-9])>>?(?!&)|\btee\b|\b(sed|perl|ruby)\b[^|;&]*\s-[a-zA-Z]*i|\b(rm|rmdir|mv|cp|touch|truncate|dd|ln|rsync|install|unlink|chmod|chown|patch|shred)\b|\bgit\s+(?:rm|mv|restore|clean|apply|checkout\s+--)\b|write_text|writeFile|writeFileSync/
  if (writeRe.test(cmd)) {
    const raw = []
    for (const m of cmd.matchAll(/"([^"]+)"|'([^']+)'/g)) raw.push(m[1] || m[2])
    raw.push(...(cmd.match(/[^\s'"`;|&<>()=]+/g) || []))
    for (const c of raw) {
      if (!c.includes("/") && !/^12-|memory_decisions\.md|wiki_promote_state\.jsonl|obsidian-memory\.json|^raw-sources/.test(c)) continue
      const reason = permissionReason(roots, c.replace(/\\/g, "").trim(), baseDir)
      if (reason) return reason
    }
  }
  return null
}

function walkDataFiles(rootDir, prefix = "") {
  const out = []
  for (const entry of readdirSync(rootDir, { withFileTypes: true })) {
    if (entry.isSymbolicLink()) continue
    const relPath = prefix ? `${prefix}/${entry.name}` : entry.name
    if (entry.isDirectory()) {
      out.push(...walkDataFiles(join(rootDir, entry.name), relPath))
    } else if (entry.isFile() && (entry.name.endsWith(".md") || entry.name.endsWith(".json"))) {
      out.push(relPath)
    }
  }
  return out.sort()
}

// ---------------------------------------------------------------------------
// Plugin
// ---------------------------------------------------------------------------

export default {
  id: "obsidian-memory",

  async setup(ctx) {
    const stored = await ctx.storage.get("config").catch(() => ({}))
    // env/config file > plugin storage (legacy) > OS Documents/agent-memory
    let vaultPath = CFG.vaultPath || stored?.vaultPath || DEFAULT_VAULT
    let roots = resolveMemoryRoots(vaultPath)

    async function setVaultPath(p) {
      const nextRoots = resolveMemoryRoots(p)
      if (!nextRoots) return false
      vaultPath = p
      roots = nextRoots
      saveConfigFile({ vaultPath: p })
      return true
    }

    const noVault = { content: "No vault configured. Call memory_configure with a vaultPath." }

    // -----------------------------------------------------------------------
    // Hook: inject memory context into the system prompt
    // -----------------------------------------------------------------------
    const cwd = ctx.location?.directory || process.cwd()
    const draftSeen = new Map() // sessionID → message count at last draft write

    const contextReg = await ctx.session.hook("context", async (event) => {
      if (!roots) return
      const repo = repoInfo(cwd)
      try {
        event.system.push({ type: "text", text: buildContext(roots, repo) })
      } catch {}
      // Session-end equivalent: keep the draft current while the session runs.
      try {
        const count = (event.messages || []).length
        if (draftSeen.get(event.sessionID) === count) return
        draftSeen.set(event.sessionID, count)
        saveDraft(roots, repo, { sessionID: event.sessionID, messages: event.messages, trigger: "session-activity", minPrompts: MIN_PROMPTS_FOR_SESSION_END })
      } catch {}
    })

    // -----------------------------------------------------------------------
    // Hook: auto-save a non-canonical draft before compaction
    // -----------------------------------------------------------------------
    const compactionReg = await ctx.session.hook("compaction", async (event) => {
      if (!roots) return
      try {
        saveDraft(roots, repoInfo(cwd), { sessionID: event.sessionID, messages: event.messages, trigger: "compaction" })
      } catch {}
    })

    // -----------------------------------------------------------------------
    // Hook: memory isolation / append-only / RAW protection
    // -----------------------------------------------------------------------
    const GUARDED_ACTIONS = new Set(["write", "edit", "multiedit", "patch", "apply_patch", "delete", "remove", "unlink", "rename", "move"])
    const permReg = await ctx.permission.hook("evaluate", async (event) => {
      const action = String(event.action || "").toLowerCase()
      const baseDir = event.cwd || cwd
      if (action === "read") {
        for (const r of event.resources || []) {
          const reason = readIsolationReason(roots, r, baseDir)
          if (reason) {
            event.effect = "ask"
            event.message = reason
            return
          }
        }
        return
      }
      if (action === "shell") {
        const cmd = event.command || event.input?.command || (event.resources || []).join(" ")
        const reason = shellPermissionReason(roots, cmd, baseDir)
        if (reason) {
          event.effect = "ask"
          event.message = reason
        }
        return
      }
      if (!GUARDED_ACTIONS.has(action)) return
      for (const r of event.resources || []) {
        const reason = permissionReason(roots, r, baseDir)
        if (reason) {
          event.effect = "ask"
          event.message = reason
          return
        }
      }
    })

    async function assertUserPermission(action, resource, reason, toolCtx) {
      if (typeof ctx.permission?.assert === "function") {
        await ctx.permission.assert({ action, resource, reason }, toolCtx)
      }
    }

    // -----------------------------------------------------------------------
    // Tools
    // -----------------------------------------------------------------------
    const toolReg = await ctx.tool.transform((editor) => {
      editor.namespace({ name: "memory", description: "Obsidian vault memory, wiki, graph and operator tools" })
      const add = (name, description, properties, required, execute) =>
        editor.add({
          name,
          description,
          input: { type: "object", properties, ...(required.length ? { required } : {}), additionalProperties: false },
          options: { namespace: "memory" },
          execute: async (input, toolCtx) => {
            if (!roots && name !== "configure") return noVault
            try {
              return { content: await execute(input || {}, toolCtx) }
            } catch (e) {
              return { content: `error: ${e.message}`, isError: true }
            }
          },
        })

      // --- config / read ---

      add("configure", "Show or set the Obsidian vault path for memory operations.",
        { vaultPath: { type: "string", description: "Absolute path to the Obsidian vault (saved to the config file). Omit to show current config." } }, [],
        async (input) => {
          if (input.vaultPath) {
            const ok = await setVaultPath(input.vaultPath)
            return ok ? `Vault set to ${roots.vaultPath}` : `Path not found: ${input.vaultPath} (config unchanged)`
          }
          return roots
            ? `config: ${CONFIG_FILE}\nvaultPath: ${roots.vaultPath}\nagent: ${AGENT_ID}\ndevice: ${CFG.deviceId}\nlanguage: ${CFG.language}\npython: ${CFG.python}\nprivateRoot: ${roots.privateRoot}\nsharedRoot: ${roots.sharedRoot}\nother agents: ${otherPrivateRoots(roots).join(", ") || "(none)"}`
            : noVault.content
        })

      add("setup", "Install/repair the vault structure (wiki/, raw-sources/, templates/), the shared Python tools (12-shared/scripts, 12-shared/graph) and this agent's private memory files. Dry-run by default; existing notes are never overwritten. updateTools=true replaces outdated *.py tools (affects every agent — ask the user first).",
        { apply: { type: "boolean", description: "Actually write (default false = dry-run)." }, updateTools: { type: "boolean", description: "Replace tool scripts that differ from the bundled version." } }, [],
        async (input, toolCtx) => {
          if (input.apply && input.updateTools) {
            await assertUserPermission("edit", roots.sharedRoot, "Updating shared Python tools affects every agent in this vault.", toolCtx)
          }
          return runSetup(roots, { apply: !!input.apply, updateTools: !!input.updateTools })
        })

      add("read", `Read a file from the vault. Paths are vault-relative, e.g. '${PRIVATE_NAME}/memory_active.md', '12-shared/memory_decisions.md', 'wiki/AGENTS.md', 'wiki/index.md'.`,
        { path: { type: "string", description: "Vault-relative path." }, maxChars: { type: "integer", description: "Max characters (default 20000)." } }, ["path"],
        async (input) => {
          const full = resolve(roots.vaultPath, input.path)
          const vaultReal = realish(roots.vaultPath)
          const real = realish(full)
          if (!isInside(full, roots.vaultPath) || !isInside(real, vaultReal)) return "Path escapes vault boundary."
          const privReal = realish(roots.privateRoot)
          if (!isInside(real, privReal)) {
            for (const relPriv of otherPrivateRoots(roots)) {
              if (isInside(real, realish(resolve(vaultReal, relPriv)))) {
                return `\`${relPriv}/\` is another agent's private memory (memory isolation). Read it directly only on an explicit user request.`
              }
            }
            const relParts = relative(vaultReal, real).split(sep)
            const lexParts = relative(resolve(roots.vaultPath), full).split(sep)
            for (const top of [relParts[0], lexParts[0]]) {
              if (/^12-/.test(top) && top !== SHARED_NAME && top !== PRIVATE_NAME) {
                return `\`${top}/\` is another agent's private memory (memory isolation). Read it directly only on an explicit user request.`
              }
            }
          }
          return readSafe(real, input.maxChars || 20000) || `(file not found or empty: ${input.path})`
        })

      add("search", "Grep (case-insensitive regex) all *.md in the vault. Other agents' private folders are excluded unless all=true.",
        { query: { type: "string" }, all: { type: "boolean", description: "Include other agents' private roots (only on explicit user request)." } }, ["query"],
        async (input) => {
          const check = spawnSync("grep", ["-iE", "-e", String(input.query || "")], { input: "", encoding: "utf8" })
          if (check.error) throw check.error
          if (check.status !== 0 && check.status !== 1) {
            throw new Error((check.stderr || `invalid search regex: ${input.query}`).trim())
          }
          const exclude = ["--exclude-dir=.obsidian", "--exclude-dir=.git", "--exclude-dir=.trash", "--exclude-dir=graphify-out"]
          if (!input.all) {
            for (const d of otherPrivateRoots(roots)) {
              exclude.push(`--exclude-dir=${d}`)
              if (d.includes("/")) exclude.push(`--exclude-dir=./${d}`)
            }
          }
          // Cap output at the SOURCE (cut + head in the pipeline), not after buffering:
          // broad queries can match tens of MB and overflow execFileSync maxBuffer (ENOBUFS).
          // Pattern goes through an env var; exclude dirs are single-quoted.
          const shq = (s) => `'${String(s).replace(/'/g, `'\\''`)}'`
          const script = `grep -rniE '--include=*.md' ${exclude.map(shq).join(" ")} -e "$OBSIDIAN_SEARCH_QUERY" . | cut -c1-400 | head -n 200`
          try {
            const out = execFileSync("sh", ["-c", script], { cwd: roots.vaultPath, encoding: "utf8", maxBuffer: 8 << 20, env: { ...process.env, OBSIDIAN_SEARCH_QUERY: input.query } })
            return out.trimEnd() || "(no matches)"
          } catch (e) {
            if (e.status === 1) return "(no matches)"
            throw e
          }
        })

      add("list", "List memory files (private root, shared root, unreviewed drafts).", {}, [], async () => {
        const out = [`Vault: ${roots.vaultPath}`, ""]
        for (const [label, root] of [["Private", roots.privateRoot], ["Shared", roots.sharedRoot]]) {
          out.push(`## ${label} (${root})`)
          try {
            const files = walkDataFiles(root)
            out.push(...files.map((f) => `  ${f}`))
          } catch {
            out.push("  (directory not found)")
          }
          out.push("")
        }
        out.push(`Unreviewed drafts: ${listDrafts(roots).length}`)
        const queueLines = readSafe(join(roots.privateRoot, "wiki-promote-queue.jsonl")).split("\n").filter((l) => l.trim()).length
        out.push(`Promote queue: ${queueLines}`)
        return out.join("\n")
      })

      // --- memory writes ---

      const normalizePromoteKey = (text) => String(text || "").trim().replace(/\s+/g, " ").replace(/\.+$/, "").toLowerCase()
      const makeCandidateId = (sourceKind, origin, keyText) => {
        const seed = `${sourceKind}|${origin}|${normalizePromoteKey(keyText)}`
        return `wp-${createHash("sha1").update(seed, "utf8").digest("hex").slice(0, 12)}`
      }
      const enqueuePromote = (roots, kind, sourceRel, date, title, text, noPromote) => {
        if (noPromote) return
        const origin = kind === "decision" ? SHARED_NAME : AGENT_ID
        const keyText = kind === "decision" ? text : date ? `${date}|${kind === "correction" ? title : text}` : kind === "correction" ? title : text
        const candidateId = makeCandidateId(kind, origin, keyText)
        const queueFile = join(roots.privateRoot, "wiki-promote-queue.jsonl")
        const existing = readSafe(queueFile)
        if (existing && existing.split("\n").some((ln) => { try { return JSON.parse(ln).candidate_id === candidateId } catch { return false } })) return
        const row = {
          candidate_id: candidateId,
          source_kind: kind,
          source_path: sourceRel,
          date,
          title: oneLine(title),
          text: oneLine(text),
          queued_at: new Date().toISOString(),
          agent_id: AGENT_ID,
        }
        mkdirSync(dirname(queueFile), { recursive: true })
        appendFileSync(queueFile, `${JSON.stringify(row)}\n`, "utf8")
      }

      add("append", `Append markdown to a private memory file in ${PRIVATE_NAME}/. path is the FILE NAME relative to the private root (e.g. 'memory_active.md'), never prefixed with '${PRIVATE_NAME}/'.`,
        { path: { type: "string" }, content: { type: "string" } }, ["path", "content"],
        async (input) => {
          // tolerate the old mistake of prefixing the private root (caused 12-opencode/12-opencode/ before)
          const relPath = String(input.path).replace(new RegExp(`^(\\./)?${escapeRegExp(PRIVATE_NAME)}/`), "")
          const full = resolve(roots.privateRoot, relPath)
          const privReal = realish(roots.privateRoot)
          const real = realish(full)
          if (!isInside(full, roots.privateRoot) || !isInside(real, privReal)) {
            return "Path escapes private root. Only private agent files are writable via this tool."
          }
          try {
            if (lstatSync(full).isSymbolicLink()) return "Refusing to append through a symlink inside private root."
          } catch {}
          if (TEMPLATES[relPath]) ensurePrivate(roots, relPath)
          mkdirSync(dirname(real), { recursive: true })
          appendFileSync(real, `\n${input.content.trim()}\n`, "utf8")
          return `Appended to ${PRIVATE_NAME}/${relPath}`
        })

      add("done", "Record finished, meaningful work in memory_active.md → Recently Done (dated automatically).",
        { text: { type: "string", description: "What was done, where, result/location." }, noPromote: { type: "boolean", description: "Skip queueing for wiki promotion." } }, ["text"],
        async (input) => {
          const file = ensurePrivate(roots, "memory_active.md")
          const day = today()
          const clean = oneLine(input.text)
          const line = `- ${day}: ${clean}`
          writeAtomic(file, bumpUpdated(appendToSection(readExisting(file), "Recently Done", line)))
          enqueuePromote(roots, "done", `${PRIVATE_NAME}/memory_active.md`, day, clean.slice(0, 80), clean, input.noPromote)
          return `${PRIVATE_NAME}/memory_active.md [Recently Done] ← ${line}`
        })

      add("focus", "Add an item to memory_active.md → Current Focus.",
        { text: { type: "string" } }, ["text"],
        async (input) => {
          const file = ensurePrivate(roots, "memory_active.md")
          const line = `- ${oneLine(input.text)}`
          writeAtomic(file, bumpUpdated(appendToSection(readExisting(file), "Current Focus", line)))
          return `${PRIVATE_NAME}/memory_active.md [Current Focus] ← ${line}`
        })

      add("decision", "Record a durable decision in the shared, append-only decisions log (12-shared/memory_decisions.md). Use for architecture contracts, routing decisions, recurring workflow rules, user preferences.",
        { text: { type: "string" }, attribution: { type: "string", enum: ["user", "agent", "source"], description: "Who made the decision (default: agent)." }, noPromote: { type: "boolean", description: "Skip queueing for wiki promotion." } }, ["text"],
        async (input) => {
          const file = join(roots.sharedRoot, "memory_decisions.md")
          mkdirSync(roots.sharedRoot, { recursive: true })
          const day = today()
          if (!existsSync(file)) writeAtomic(file, `---\ntype: memory-decisions\nupdated: ${day}\n---\n\nAppend-only log of durable decisions.\n\n`)
          const attr = ["user", "agent", "source"].includes(input.attribution) ? input.attribution : "agent"
          const clean = oneLine(input.text)
          const line = `- ${day}: ${clean.replace(/\s*\.?$/, ".")} Attribution: ${attr} (${AGENT_ID}). Status: active.`
          const cur = readExisting(file)
          writeAtomic(file, `${bumpUpdated(cur)}${cur.endsWith("\n") ? "" : "\n"}${line}\n`)
          enqueuePromote(roots, "decision", `${SHARED_NAME}/memory_decisions.md`, day, clean.slice(0, 80), clean, input.noPromote)
          return `Decision recorded: ${line}`
        })

      add("correction", "Prepend a process/logic mistake you made to memory_corrections.md (newest first).",
        { title: { type: "string" }, error: { type: "string" }, context: { type: "string" }, cause: { type: "string" }, fix: { type: "string", description: "Concrete future behavior." }, noPromote: { type: "boolean", description: "Skip queueing for wiki promotion." } },
        ["title", "error", "fix"],
        async (input) => {
          const file = ensurePrivate(roots, "memory_corrections.md")
          const day = today()
          const title = oneLine(input.title)
          const entry = [`## ${day} — ${title}`, `- Error: ${oneLine(input.error)}`, `- Context: ${oneLine(input.context || "-")}`,
            `- Root cause: ${oneLine(input.cause || "-")}`, `- Fix: ${oneLine(input.fix)}`, ""].join("\n")
          const md = readExisting(file)
          const marker = "<!-- entries below -->\n"
          let next
          if (md.includes(marker)) next = md.replace(marker, `${marker}\n${entry}`)
          else {
            const idx = md.search(/^##\s+/m)
            next = idx === -1 ? `${md.replace(/\s*$/, "")}\n\n${entry}` : `${md.slice(0, idx)}${entry}\n${md.slice(idx)}`
          }
          writeAtomic(file, next)
          enqueuePromote(roots, "correction", `${PRIVATE_NAME}/memory_corrections.md`, day, title, `${title} | Error: ${oneLine(input.error)} | Fix: ${oneLine(input.fix)}`, input.noPromote)
          return `${PRIVATE_NAME}/memory_corrections.md ← prepended "${title}"`
        })

      add("backlog", "Add an improvement idea to memory_improvements_backlog.md → Active.",
        { idea: { type: "string" }, impact: { type: "string", enum: ["H", "M", "L"] }, effort: { type: "string", enum: ["H", "M", "L"] } }, ["idea"],
        async (input) => {
          const file = ensurePrivate(roots, "memory_improvements_backlog.md")
          const line = `- [ ] ${oneLine(input.idea)} — Impact: ${input.impact || "M"} | Effort: ${input.effort || "M"} | Source: session | Added: ${today()}`
          writeAtomic(file, appendToSection(readExisting(file), "Active", line))
          return `${PRIVATE_NAME}/memory_improvements_backlog.md [Active] ← ${line}`
        })

      // --- wiki / graph / operator (read wiki/AGENTS.md first) ---

      add("wiki_lint", "Wiki LINT (canonical-read-only; also refreshes derived 12-shared/graph/graphify-out/ unless noGraph=true): broken wikilinks, orphans, frontmatter, stale pages, converted-without-summary, index drift, duplicate entities, provenance gaps.",
        { json: { type: "boolean" }, staleDays: { type: "integer" }, noGraph: { type: "boolean", description: "Skip rebuilding derived 12-shared/graph/graphify-out/." } }, [],
        async (input) => runPy(roots, `${SHARED_NAME}/scripts/wiki_lint.py`, [...(input.json ? ["--json"] : []), ...(input.staleDays ? ["--stale-days", String(input.staleDays)] : []), ...(input.noGraph ? ["--no-graph"] : [])]))

      add("wiki_promote", "Discover unpromoted memory candidates or build/mark Memory -> Wiki promotion proposals (read-only candidates by default; canonical apply only after user approval).",
        {
          action: { type: "string", enum: ["candidates", "propose", "mark"], description: "Subcommand (default: candidates)." },
          allAgents: { type: "boolean", description: "For candidates: scan all 12-*/ agent folders read-only." },
          includeDrafts: { type: "boolean", description: "For candidates: include unreviewed session drafts." },
          limit: { type: "integer", description: "Max candidates to return." },
          json: { type: "boolean", description: "Emit JSON output (default true for candidates)." },
          args: { type: "string", description: "Extra CLI args for propose/mark/candidates." },
          approved: { type: "boolean", description: "Set true ONLY after explicit user approval in this turn to pass MEMORY_OPERATOR_APPROVED=1 for canonical mark --apply." },
        }, [],
        async (input, toolCtx) => {
          const action = input.action || "candidates"
          const extra = splitArgs(input.args)
          const crossAgentErr = hasCrossAgentFlags(extra)
          if (crossAgentErr) throw new Error(crossAgentErr)
          const args = [action, ...extra]
          if (!args.some((a) => a === "--vault" || a === "--root" || a.startsWith("--vault=") || a.startsWith("--root="))) args.push("--vault", roots.vaultPath)
          if (!args.some((a) => a === "--agent-id" || a.startsWith("--agent-id="))) args.push("--agent-id", AGENT_ID)
          if (["candidates", "propose", "mark"].includes(action) && !args.some((a) => a === "--runtime-root" || a.startsWith("--runtime-root="))) {
            args.push("--runtime-root", runtimeRoot(roots.vaultPath))
          }
          if (action === "candidates") {
            if (input.allAgents && !args.includes("--all-agents")) args.push("--all-agents")
            if (input.includeDrafts && !args.includes("--include-drafts")) args.push("--include-drafts")
            if (input.limit !== undefined && !args.includes("--limit")) args.push("--limit", String(input.limit))
            if (input.json !== false && !args.includes("--json")) args.push("--json")
          } else if (input.json && !args.includes("--json")) {
            args.push("--json")
          }
          if (input.approved === true) {
            await assertUserPermission("edit", join(roots.sharedRoot, "wiki_promote_state.jsonl"), "Canonical wiki_promote write requires explicit user approval.", toolCtx)
          }
          const extraEnv = input.approved === true ? { MEMORY_OPERATOR_APPROVED: "1" } : {}
          return runPy(roots, `${SHARED_NAME}/scripts/wiki_promote.py`, args, undefined, { throwOnError: true, extraEnv })
        })

      add("raw_intake", "INGEST step 1-3: hash RAW files in 'raw-sources/00 RAW INBOX' and 'raw-sources/pdfs' (or given vault-relative paths) and classify new/known/conflict/blocked_zero_byte. apply=true appends manifest rows for NEW files only. Never ingest conflict/zero-byte files.",
        { paths: { type: "array", items: { type: "string" } }, apply: { type: "boolean" } }, [],
        async (input) => runPy(roots, `${SHARED_NAME}/scripts/raw_intake.py`, ["scan", ...(input.paths || []), ...(input.apply ? ["--apply"] : [])]))

      add("raw_record", "After INGEST: update the provenance manifest row (by sha256) with converted/summary paths.",
        { sha: { type: "string" }, converted: { type: "string" }, summary: { type: "string" } }, ["sha"],
        async (input) => runPy(roots, `${SHARED_NAME}/scripts/raw_intake.py`, ["record", "--sha", input.sha,
          ...(input.converted ? ["--converted", input.converted] : []), ...(input.summary ? ["--summary", input.summary] : [])], undefined, { throwOnError: true }))

      add("graph", "Rebuild the derived knowledge graph and the GRAPH_READY review queue (12-shared/graph/graphify-out/). Suggestions are review candidates, never canonical.", {}, [],
        async () => {
          const dir = join(roots.vaultPath, `${SHARED_NAME}/graph`)
          return [runPy(roots, `${SHARED_NAME}/graph/extract_vault.py`, [], dir), runPy(roots, `${SHARED_NAME}/graph/suggest_wikilinks.py`, [], dir),
            `→ review queue: ${SHARED_NAME}/graph/graphify-out/GRAPH_READY.md`].join("\n")
        })

      add("recall", "Read-only lexical and metadata recall over this agent's approved memory, shared active decisions, and Wiki. Other private roots, drafts, RAW, review, superseded, and archived entries are excluded. Returns JSON candidates; read the actual pages before durable claims.",
        { query: { type: "string" }, cwd: { type: "string" }, type: { type: "string", enum: ["active", "corrections", "decisions", "lessons", "wiki"] }, limit: { type: "integer" } }, ["query"],
        async (input) => runPy(roots, `${SHARED_NAME}/scripts/memory_recall.py`, [
          "--query", input.query, "--vault", roots.vaultPath, "--agent-id", AGENT_ID,
          "--cwd", input.cwd || cwd, "--json",
          ...(input.type ? ["--type", input.type] : []), ...(input.limit ? ["--limit", String(input.limit)] : []),
        ]))

      add("retrieve", "Graph-expanded hybrid retrieval over wiki/ and raw-sources/ (lexical seeds + 1-hop backlinks, outlinks, derived_from, shares_tag, and supersession ranking; auto-builds graph.json if missing). Candidates are advisory — read the actual pages before answering.",
        { query: { type: "string" }, limit: { type: "integer", description: "Max candidates to return (default 15)." }, json: { type: "boolean" } }, ["query"],
        async (input) => {
          const dir = join(roots.vaultPath, `${SHARED_NAME}/graph`)
          if (!existsSync(join(dir, "graphify-out/graph.json")) && existsSync(join(dir, "extract_vault.py"))) {
            runPy(roots, `${SHARED_NAME}/graph/extract_vault.py`, [], dir)
            runPy(roots, `${SHARED_NAME}/graph/suggest_wikilinks.py`, [], dir)
          }
          return runPy(roots, `${SHARED_NAME}/graph/hybrid_retrieval.py`, [
            input.query,
            ...(input.limit ? ["--limit", String(input.limit)] : []),
            ...(input.json ? ["--json"] : []),
          ], dir)
        })

      add("op", `Run an operator script from 12-shared/scripts (read-only/dry-run or runtime proposal by default; canonical apply only after explicit user approval). Available: ${OPS.join(", ")}.`,
        {
          name: { type: "string", enum: OPS },
          args: { type: "string", description: "Extra CLI args, e.g. '--status' or 'query --query \"x\"'." },
          approved: { type: "boolean", description: "Set true ONLY after explicit user approval in this turn to pass MEMORY_OPERATOR_APPROVED=1 for canonical apply/approve/rollback." },
        }, ["name"],
        async (input, toolCtx) => {
          if (!OPS.includes(input.name)) return `unknown op: ${input.name}`
          const args = splitArgs(input.args)
          const crossAgentErr = hasCrossAgentFlags(args)
          if (crossAgentErr) throw new Error(crossAgentErr)
          if (AGENT_OPS.includes(input.name) && !args.some((a) => a === "--agent" || a.startsWith("--agent="))) args.push("--agent", AGENT_ID)
          if (input.approved === true) {
            await assertUserPermission("edit", roots.sharedRoot, `Operator script '${input.name}' with approved=true requires explicit user approval.`, toolCtx)
          }
          const exitOps = ["wiki_promote", "promotion", "lesson_lint", "git_raw_guard", "raw_provenance", "release_status", "release_surface_check", "memory_gates"]
          const throwOnError = args.includes("--json") || args.includes("--apply") || exitOps.includes(input.name)
          const extraEnv = input.approved === true ? { MEMORY_OPERATOR_APPROVED: "1" } : {}
          return runPy(roots, `${SHARED_NAME}/scripts/${input.name}.py`, args, undefined, { throwOnError, extraEnv })
        })
    })

    // -----------------------------------------------------------------------
    // Cleanup
    // -----------------------------------------------------------------------
    return async () => {
      await Promise.allSettled([contextReg?.dispose?.(), compactionReg?.dispose?.(), permReg?.dispose?.(), toolReg?.dispose?.()])
    }
  },
}
