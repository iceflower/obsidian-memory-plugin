#!/usr/bin/env node
// obsidian-memory installer for Claude Code, OpenCode, Google Antigravity, OpenAI Codex, Hermes Agent and/or OMO native.
//
//   node install.mjs                                            # interactive; installs for every tool found on this machine
//   node install.mjs claude|opencode|antigravity|codex|hermes|omo|all  # pick targets (several allowed)
//   node install.mjs --yes --vault ~/Documents/agent-memory --language Korean --device macbook
//
// Options
//   --vault PATH            Obsidian vault folder (default: existing config, else <Documents>/agent-memory)
//   --language NAME         language for vault entries / replies (default: existing config, else from $LANG)
//   --device ID             short device id, used in agent ids and RAW provenance (default: hostname)
//   --claude-agent-id ID    default claude-<device>
//   --opencode-agent-id ID  default opencode-<device>
//   --antigravity-agent-id ID  default antigravity-<device>
//   --codex-agent-id ID     default codex-<device>
//   --hermes-agent-id ID    default hermes-<device>
//   --omo-agent-id ID       default omo-<device>
//   --codex-writable-vault  add the vault to Codex sandbox writable_roots (~/.codex/config.toml)
//   --python CMD            python executable for vault tools (default python3)
//   --setup-vault           install vault structure + shared tools into the vault after installing
//   --update-tools          when --setup-vault is set, also overwrite differing shared *.py tools
//   --create-vault          create the vault folder if it does not exist
//   --force-config          overwrite existing config values with the given/derived ones
//   --dry-run               show what would happen, change nothing
//   --yes, -y               no prompts; accept defaults
//
// Re-running is safe: existing installs are backed up, configs are only filled in (never overwritten
// unless --force-config), and existing vault notes are never touched.

import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import readline from "node:readline/promises"
import { createRequire } from "node:module"
import { spawnSync } from "node:child_process"
import { fileURLToPath } from "node:url"

const REPO = path.dirname(fileURLToPath(import.meta.url))
const require = createRequire(import.meta.url)
const lib = require("./claude/scripts/lib.js")
const { runSetup } = require("./claude/scripts/setup.js")

// ---------------------------------------------------------------------------
// args
// ---------------------------------------------------------------------------

const BOOL_FLAGS = new Set([
  "yes",
  "dry-run",
  "setup-vault",
  "update-tools",
  "create-vault",
  "force-config",
  "codex-writable-vault",
  "help",
  "h",
])
const argv = process.argv.slice(2)
const flags = {}
const targets = []
let stopFlags = false
for (let i = 0; i < argv.length; i += 1) {
  const a = argv[i]
  if (stopFlags) {
    targets.push(a)
    continue
  }
  if (a === "--") {
    stopFlags = true
    continue
  }
  if (a === "-y") flags.yes = true
  else if (a === "-h") flags.h = true
  else if (a.startsWith("--")) {
    const eq = a.indexOf("=")
    if (eq !== -1) {
      const key = a.slice(2, eq)
      const val = a.slice(eq + 1)
      flags[key] = BOOL_FLAGS.has(key) ? !/^(false|0|no)$/i.test(val) : val
    } else {
      const key = a.slice(2)
      if (BOOL_FLAGS.has(key)) {
        flags[key] = true
      } else {
        const next = argv[i + 1]
        if (next === undefined) {
          console.error(`flag --${key} requires a value`)
          process.exit(2)
        }
        flags[key] = next
        i += 1
      }
    }
  } else targets.push(a)
}
if (flags.help || flags.h) {
  console.log(fs.readFileSync(fileURLToPath(import.meta.url), "utf8").split("\n").slice(1, 29).map((l) => l.replace(/^\/\/ ?/, "")).join("\n"))
  process.exit(0)
}
const DRY = Boolean(flags["dry-run"])
const home = os.homedir()
const CLAUDE_DIR = process.env.CLAUDE_CONFIG_DIR || path.join(home, ".claude")
const OPENCODE_DIR = path.join(process.env.XDG_CONFIG_HOME || path.join(home, ".config"), "opencode")
const CLAUDE_CONFIG = path.join(CLAUDE_DIR, "obsidian-memory.json")
const OPENCODE_CONFIG = path.join(OPENCODE_DIR, "obsidian-memory.json")
const GEMINI_DIR = path.join(home, ".gemini")
const ANTIGRAVITY_PLUGINS = path.join(GEMINI_DIR, "config", "plugins")
const ANTIGRAVITY_CONFIG = path.join(GEMINI_DIR, "obsidian-memory.json")
const CODEX_DIR = process.env.CODEX_HOME || path.join(home, ".codex")
const CODEX_CONFIG = path.join(CODEX_DIR, "obsidian-memory.json")
const CODEX_MARKETPLACE = path.join(home, ".agents", "plugins", "marketplace.json") // personal marketplace; root = home
const HERMES_DIR = process.env.HERMES_HOME || path.join(home, ".hermes")
const HERMES_CONFIG = path.join(HERMES_DIR, "obsidian-memory.json")
const OMO_DIR = process.env.OMO_HOME || path.join(home, ".omo")
const OMO_CONFIG = path.join(OMO_DIR, "obsidian-memory.json")
function resolveOmoAgentDir() {
  for (const k of ["OMO_CODING_AGENT_DIR", "SENPI_CODING_AGENT_DIR", "PI_CODING_AGENT_DIR"]) {
    if (process.env[k] && process.env[k].trim()) return path.resolve(lib.expandHome(process.env[k].trim()))
  }
  const canonical = path.join(OMO_DIR, "agent")
  if (fs.existsSync(path.join(canonical, "settings.json"))) return canonical
  if (fs.existsSync(path.join(OMO_DIR, "settings.json"))) return OMO_DIR
  return canonical
}
const OMO_AGENT_DIR = resolveOmoAgentDir()
const TOOLS = ["claude", "opencode", "antigravity", "codex", "hermes", "omo"]
// core modules the Antigravity/Codex/Hermes/OMO plugins reuse from the Claude plugin
const CORE_FILES = ["lib.js", "memory.js", "context.js", "setup.js", "guard.js", "post-tool-use.js", "autosave.js"]
const stamp = (() => {
  const d = new Date()
  const p = (n) => String(n).padStart(2, "0")
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`
})()

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

const log = (...a) => console.log(...a)
const readJson = (f) => {
  try {
    return JSON.parse(fs.readFileSync(f, "utf8"))
  } catch {
    return null
  }
}
const expand = (p) => lib.expandHome(String(p || ""))

function copyDir(src, dest, skip = () => false) {
  fs.mkdirSync(dest, { recursive: true })
  for (const e of fs.readdirSync(src, { withFileTypes: true })) {
    if (e.name === ".DS_Store" || e.name === "__pycache__" || skip(e.name)) continue
    const s = path.join(src, e.name)
    const d = path.join(dest, e.name)
    if (e.isDirectory()) copyDir(s, d)
    else fs.copyFileSync(s, d)
  }
}

function backup(target, backupRoot) {
  if (!fs.existsSync(target)) return ""
  const dest = path.join(backupRoot, `${path.basename(target)}-${stamp}`)
  if (!DRY) {
    fs.mkdirSync(backupRoot, { recursive: true })
    fs.cpSync(target, dest, { recursive: true, dereference: false })
  }
  return dest
}

// OpenCode v2 loads commands from flat files under commands/. The command name is the file
// name without .md, so "obsidian-memory:wiki.md" registers /obsidian-memory:wiki (the colon
// form Claude Code uses). Nested directories load with "/" in the name, which the TUI slash
// parser cannot handle — never install into commands/obsidian-memory/.
function installOpenCodeCommands(backups) {
  if (DRY) return
  const srcDir = path.join(REPO, "opencode", "commands")
  const destDir = path.join(OPENCODE_DIR, "commands")
  fs.mkdirSync(destDir, { recursive: true })
  for (const e of fs.readdirSync(srcDir, { withFileTypes: true })) {
    if (!e.isFile() || !e.name.endsWith(".md")) continue
    fs.copyFileSync(path.join(srcDir, e.name), path.join(destDir, e.name))
  }
  // remove legacy installs from earlier plugin versions
  const legacyDir = path.join(destDir, "obsidian-memory")
  if (fs.existsSync(legacyDir)) {
    backup(legacyDir, backups)
    fs.rmSync(legacyDir, { recursive: true, force: true })
  }
  for (const prefix of ["obsidian-memory-", "obsidian-memory:"]) {
    for (const f of fs.readdirSync(destDir)) {
      // stale command from a previous naming scheme of this plugin
      if (f.startsWith(prefix) && f.endsWith(".md") && !fs.existsSync(path.join(srcDir, f))) {
        const target = path.join(destDir, f)
        backup(target, backups)
        fs.rmSync(target, { force: true })
      }
    }
  }
}

function replaceDir(src, dest, backupRoot, skip) {
  const b = backup(dest, backupRoot)
  if (!DRY) {
    fs.rmSync(dest, { recursive: true, force: true })
    copyDir(src, dest, skip)
  }
  return b
}

function languageFromLocale() {
  const loc = (process.env.LC_ALL || process.env.LC_MESSAGES || process.env.LANG || Intl.DateTimeFormat().resolvedOptions().locale || "").toLowerCase()
  const map = { ko: "Korean", ja: "Japanese", zh: "Chinese", de: "German", fr: "French", es: "Spanish", ru: "Russian", pt: "Portuguese", it: "Italian", vi: "Vietnamese" }
  return map[loc.slice(0, 2)] || "English"
}

function writeConfig(file, wanted, explicitKeys = new Set()) {
  const current = readJson(file) || {}
  const next = { ...current }
  const changed = []
  for (const [k, v] of Object.entries(wanted)) {
    if (v === undefined || v === "") continue
    const shouldUpdate = current[k] === undefined || flags["force-config"] || explicitKeys.has(k)
    if (shouldUpdate && current[k] !== v) {
      next[k] = v
      changed.push(`${k}=${JSON.stringify(v)}`)
    }
  }
  if (changed.length && !DRY) {
    fs.mkdirSync(path.dirname(file), { recursive: true })
    fs.writeFileSync(file, `${JSON.stringify(next, null, 2)}\n`, "utf8")
  }
  return { config: next, changed }
}

function stripTomlComment(line) {
  let quote = "";
  let escaped = false;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (quote === '"') {
      if (escaped) {
        escaped = false;
        continue;
      }
      if (ch === "\\") {
        escaped = true;
        continue;
      }
      if (ch === '"') quote = "";
    } else if (quote === "'") {
      if (ch === "'") quote = "";
    } else {
      if (ch === '"' || ch === "'") quote = ch;
      else if (ch === "#") return line.slice(0, i);
    }
  }
  return line;
}

// Add the vault to [sandbox_workspace_write].writable_roots in Codex config.toml (minimal TOML edit).
function codexWritableVault(vault) {
  const file = path.join(CODEX_DIR, "config.toml")
  let toml = ""
  try {
    toml = fs.readFileSync(file, "utf8")
  } catch {}
  const lines = toml.split(/\r?\n/)
  const secStart = lines.findIndex((ln) => /^\s*\[sandbox_workspace_write\]\s*(?:#.*)?$/.test(ln))
  let next
  if (secStart === -1) {
    next = `${toml.replace(/\s*$/, "\n")}\n[sandbox_workspace_write]\nwritable_roots = [${JSON.stringify(vault)}]\n`
  } else {
    let secEnd = lines.length
    let bracketDepth = 0
    for (let i = secStart + 1; i < lines.length; i += 1) {
      const stripped = stripTomlComment(lines[i])
      if (bracketDepth === 0 && /^\s*\[/.test(stripped)) {
        secEnd = i
        break
      }
      let inQuote = ""
      let esc = false
      for (const ch of stripped) {
        if (inQuote === '"') {
          if (esc) esc = false
          else if (ch === "\\") esc = true
          else if (ch === '"') inQuote = ""
          continue
        }
        if (inQuote === "'") {
          if (ch === "'") inQuote = ""
          continue
        }
        if (ch === '"' || ch === "'") inQuote = ch
        else if (ch === "[") bracketDepth += 1
        else if (ch === "]" && bracketDepth > 0) bracketDepth -= 1
      }
    }
    const sectionLines = lines.slice(secStart, secEnd)
    const sectionClean = sectionLines.map((ln) => stripTomlComment(ln)).join("\n")
    const rootsMatch = sectionClean.match(/(?:^|\n)\s*writable_roots\s*=\s*(\[[\s\S]*?\])/)
    if (rootsMatch) {
      const arrayBody = rootsMatch[1]
      const sqVault = `'${String(vault).replace(/'/g, "")}'`
      if (arrayBody.includes(JSON.stringify(vault)) || (!String(vault).includes("'") && arrayBody.includes(sqVault))) {
        return "vault already in writable_roots"
      }
      return `writable_roots already set in ${file} — add ${JSON.stringify(vault)} to it by hand`
    }
    if (sectionLines.some((ln) => /^\s*writable_roots\s*=/.test(stripTomlComment(ln)))) {
      return `writable_roots already set in ${file} — add ${JSON.stringify(vault)} to it by hand`
    }
    const before = [...lines.slice(0, secStart), ...sectionLines]
    while (before.length && !before[before.length - 1].trim()) before.pop()
    const after = lines.slice(secEnd)
    next = [...before, `writable_roots = [${JSON.stringify(vault)}]`, "", ...after].join("\n").replace(/\n*$/, "\n")
  }
  if (!DRY) {
    if (fs.existsSync(file)) fs.copyFileSync(file, `${file}.bak-obsidian-memory-${stamp}`)
    fs.writeFileSync(file, next, "utf8")
  }
  return `${DRY ? "would add" : "added"} ${vault} to writable_roots in ${file}`
}

// ---------------------------------------------------------------------------
// main
// ---------------------------------------------------------------------------

async function main() {
  let want = targets.includes("all") ? [...TOOLS] : targets.filter((t) => TOOLS.includes(t))
  if (!want.length) {
    if (fs.existsSync(CLAUDE_DIR)) want.push("claude")
    if (fs.existsSync(OPENCODE_DIR)) want.push("opencode")
    if (fs.existsSync(path.join(GEMINI_DIR, "config")) || fs.existsSync(path.join(GEMINI_DIR, "antigravity-cli")) || fs.existsSync(path.join(GEMINI_DIR, "antigravity")))
      want.push("antigravity")
    if (fs.existsSync(CODEX_DIR)) want.push("codex")
    if (fs.existsSync(HERMES_DIR)) want.push("hermes")
    if (fs.existsSync(OMO_DIR) || Boolean(process.env.OMO_CODING_AGENT_DIR)) want.push("omo")
  }
  if (!want.length) {
    log(`No Claude Code, OpenCode, Antigravity, Codex, Hermes Agent or OMO config found. Pass a target explicitly: node install.mjs ${TOOLS.join("|")}|all`)
    process.exit(1)
  }

  // defaults: CLI flag > existing config (any tool) > derived
  const existing = { ...(readJson(OMO_CONFIG) || {}), ...(readJson(HERMES_CONFIG) || {}), ...(readJson(CODEX_CONFIG) || {}), ...(readJson(ANTIGRAVITY_CONFIG) || {}), ...(readJson(OPENCODE_CONFIG) || {}), ...(readJson(CLAUDE_CONFIG) || {}) }
  const defaults = {
    vault: flags.vault || existing.vaultPath || path.join(lib.documentsDir(), "agent-memory").replace(home, "~"),
    language: flags.language || existing.language || languageFromLocale(),
    device: flags.device || existing.deviceId || lib.hostSlug(),
  }

  const interactive = !flags.yes && process.stdin.isTTY
  const rl = interactive ? readline.createInterface({ input: process.stdin, output: process.stdout }) : null
  const ask = async (q, d) => (rl ? (await rl.question(`${q} [${d}]: `)).trim() || d : d)

  log(`obsidian-memory installer — targets: ${want.join(", ")}${DRY ? "  (dry-run)" : ""}\n`)
  const vault = await ask("Vault path", defaults.vault)
  const language = await ask("Language for vault entries", defaults.language)
  const rawDevice = await ask("Device id (short, e.g. macbook, work-laptop)", defaults.device)
  const device = rawDevice.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "") || "device"
  const explicitCommon = new Set()
  if (flags.vault || vault !== defaults.vault) explicitCommon.add("vaultPath")
  if (flags.language || language !== defaults.language) explicitCommon.add("language")
  if (flags.device || rawDevice !== defaults.device) explicitCommon.add("deviceId")
  if (flags.python) explicitCommon.add("python")
  const explicitFor = (flagName) => {
    const keys = new Set(explicitCommon)
    if (flags[flagName]) keys.add("agentId")
    return keys
  }
  const claudeAgent = flags["claude-agent-id"] || (readJson(CLAUDE_CONFIG) || {}).agentId || `claude-${device}`
  const opencodeAgent = flags["opencode-agent-id"] || (readJson(OPENCODE_CONFIG) || {}).agentId || `opencode-${device}`
  const antigravityAgent = flags["antigravity-agent-id"] || (readJson(ANTIGRAVITY_CONFIG) || {}).agentId || `antigravity-${device}`
  const codexAgent = flags["codex-agent-id"] || (readJson(CODEX_CONFIG) || {}).agentId || `codex-${device}`
  const hermesAgent = flags["hermes-agent-id"] || (readJson(HERMES_CONFIG) || {}).agentId || `hermes-${device}`
  const omoAgent = flags["omo-agent-id"] || (readJson(OMO_CONFIG) || {}).agentId || `omo-${device}`
  const vaultAbs = path.resolve(expand(vault))

  if (!fs.existsSync(vaultAbs)) {
    const create = flags["create-vault"] || (rl && /^y/i.test(await ask(`Vault ${vaultAbs} does not exist. Create it? (y/n)`, "y")))
    if (create) {
      if (!DRY) fs.mkdirSync(vaultAbs, { recursive: true })
      log(`${DRY ? "would create" : "created"} vault folder ${vaultAbs}`)
    } else log(`! vault ${vaultAbs} does not exist yet — create it (or open it in Obsidian) before using the plugin`)
  }
  rl?.close()

  const common = { vaultPath: vault, deviceId: device, language, ...(flags.python ? { python: flags.python } : {}) }
  const installed = []

  if (want.includes("claude")) {
    const dest = path.join(CLAUDE_DIR, "skills", "obsidian-memory")
    const b = replaceDir(path.join(REPO, "claude"), dest, path.join(CLAUDE_DIR, "backups"))
    if (!DRY) {
      copyDir(path.join(REPO, "shared", "vault"), path.join(dest, "assets", "vault"))
      fs.copyFileSync(path.join(REPO, "LICENSE.upstream"), path.join(dest, "LICENSE.upstream"))
    }
    const { config, changed } = writeConfig(CLAUDE_CONFIG, { ...common, agentId: claudeAgent }, explicitFor("claude-agent-id"))
    log(`✓ Claude Code plugin → ${dest}${b ? `\n    previous install backed up to ${b}` : ""}`)
    log(`  config ${CLAUDE_CONFIG}: ${changed.length ? changed.join(", ") : "unchanged"}`)
    installed.push({ tool: "claude", agentId: config.agentId || claudeAgent, configFile: CLAUDE_CONFIG, cfg: config })
  }

  if (want.includes("opencode")) {
    const backups = path.join(OPENCODE_DIR, "backups-obsidian-memory")
    const pluginFile = path.join(OPENCODE_DIR, "plugins", "obsidian-memory.js")
    const b1 = backup(pluginFile, backups)
    if (!DRY) {
      fs.mkdirSync(path.dirname(pluginFile), { recursive: true })
      fs.copyFileSync(path.join(REPO, "opencode", "plugins", "obsidian-memory.js"), pluginFile)
    }
    installOpenCodeCommands(backups)
    replaceDir(path.join(REPO, "shared", "vault"), path.join(OPENCODE_DIR, "obsidian-memory", "assets", "vault"), backups)
    if (!DRY) {
      copyDir(path.join(REPO, "claude", "skills", "obsidian-memory", "references"), path.join(OPENCODE_DIR, "obsidian-memory", "references"))
    }
    const { config, changed } = writeConfig(OPENCODE_CONFIG, { ...common, agentId: opencodeAgent }, explicitFor("opencode-agent-id"))
    log(`✓ OpenCode plugin → ${pluginFile} (+ commands/obsidian-memory:*.md, obsidian-memory/assets, obsidian-memory/references)${b1 ? `\n    previous install backed up under ${backups}` : ""}`)
    log(`  config ${OPENCODE_CONFIG}: ${changed.length ? changed.join(", ") : "unchanged"}`)
    installed.push({ tool: "opencode", agentId: config.agentId || opencodeAgent, configFile: OPENCODE_CONFIG, cfg: config })

    // OpenCode also scans ~/.claude/skills; the Claude plugin's skills would write under the Claude agent id.
    const claudeSkills = path.join(CLAUDE_DIR, "skills", "obsidian-memory")
    const ocConfig = ["opencode.jsonc", "opencode.json"].map((f) => path.join(OPENCODE_DIR, f)).find((f) => fs.existsSync(f))
    const ocText = ocConfig ? fs.readFileSync(ocConfig, "utf8") : ""
    const requiredPolicies = ["obsidian-memory", "remember", "session-summary", "vault-ops", "wiki", "wiki-ingest", "wiki-lint", "wiki-promote"]
    const hasAllPolicies = ocConfig && requiredPolicies.every((s) => ocText.includes(`skill:${s}`))
    if ((fs.existsSync(claudeSkills) || want.includes("claude")) && !hasAllPolicies) {
      log(`\n! Both plugins are on this machine. Hide the Claude plugin's skills from OpenCode by adding to ${ocConfig || path.join(OPENCODE_DIR, "opencode.jsonc")}:`)
      log(fs.readFileSync(path.join(REPO, "opencode", "opencode.policies.jsonc"), "utf8").replace(/^/gm, "    "))
    }
  }

  if (want.includes("antigravity")) {
    const dest = path.join(ANTIGRAVITY_PLUGINS, "obsidian-memory")
    const isNew = !fs.existsSync(dest)
    const b = replaceDir(path.join(REPO, "antigravity"), dest, path.join(GEMINI_DIR, "backups-obsidian-memory"))
    if (!DRY) {
      fs.mkdirSync(path.join(dest, "core"), { recursive: true })
      for (const f of CORE_FILES) fs.copyFileSync(path.join(REPO, "claude", "scripts", f), path.join(dest, "core", f))
      copyDir(path.join(REPO, "shared", "vault"), path.join(dest, "assets", "vault"))
      copyDir(path.join(REPO, "claude", "skills", "obsidian-memory", "references"), path.join(dest, "skills", "obsidian-memory", "references"))
      fs.copyFileSync(path.join(REPO, "LICENSE.upstream"), path.join(dest, "LICENSE.upstream"))
    }
    const { config, changed } = writeConfig(ANTIGRAVITY_CONFIG, { ...common, agentId: antigravityAgent }, explicitFor("antigravity-agent-id"))
    log(`✓ Antigravity plugin → ${dest}${b ? `\n    previous install backed up to ${b}` : ""}${isNew ? "\n    new plugin directory: restart Antigravity to load it" : ""}`)
    log(`  config ${ANTIGRAVITY_CONFIG}: ${changed.length ? changed.join(", ") : "unchanged"}`)
    installed.push({ tool: "antigravity", agentId: config.agentId || antigravityAgent, configFile: ANTIGRAVITY_CONFIG, cfg: config })
  }

  if (want.includes("codex")) {
    // 1) stage the full plugin (codex/ + shared core, vault assets, skill references)
    const staged = path.join(CODEX_DIR, "plugins", "obsidian-memory")
    const b = replaceDir(path.join(REPO, "codex"), staged, path.join(CODEX_DIR, "backups-obsidian-memory"))
    if (!DRY) {
      fs.mkdirSync(path.join(staged, "core"), { recursive: true })
      for (const f of CORE_FILES) fs.copyFileSync(path.join(REPO, "claude", "scripts", f), path.join(staged, "core", f))
      copyDir(path.join(REPO, "shared", "vault"), path.join(staged, "assets", "vault"))
      copyDir(path.join(REPO, "claude", "skills", "obsidian-memory", "references"), path.join(staged, "skills", "obsidian-memory", "references"))
      fs.copyFileSync(path.join(REPO, "LICENSE.upstream"), path.join(staged, "LICENSE.upstream"))
    }
    // 2) register it in the personal marketplace (~/.agents/plugins/marketplace.json, paths relative to home)
    const market = readJson(CODEX_MARKETPLACE) || { name: "personal", interface: { displayName: "Personal plugins" }, plugins: [] }
    market.plugins = (market.plugins || []).filter((p) => p.name !== "obsidian-memory")
    let rel = path.relative(home, staged).split(path.sep).join("/")
    if (!rel.startsWith("./") && !rel.startsWith("../")) rel = `./${rel}`
    market.plugins.push({ name: "obsidian-memory", source: { source: "local", path: rel }, policy: { installation: "AVAILABLE", authentication: "ON_INSTALL" }, category: "Productivity" })
    if (!DRY) {
      fs.mkdirSync(path.dirname(CODEX_MARKETPLACE), { recursive: true })
      fs.writeFileSync(CODEX_MARKETPLACE, `${JSON.stringify(market, null, 2)}\n`, "utf8")
    }
    // 3) install (re-install refreshes the cached copy)
    let installMsg = "skipped (dry-run)"
    if (!DRY) {
      const sel = `obsidian-memory@${market.name}`
      const run = (args) => spawnSync("codex", args, { encoding: "utf8" })
      run(["plugin", "remove", sel])
      const r = run(["plugin", "add", sel])
      if (r.error) installMsg = `codex CLI not found — install later with: codex plugin add ${sel}`
      else if (r.status !== 0) {
        const detail = `${r.stderr || ""} ${r.stdout || ""}`.trim().split("\n").pop() || `exit ${r.status}`
        installMsg = `WARNING: codex plugin add failed (exit ${r.status}): ${detail}`
      } else {
        installMsg = `${(r.stdout || r.stderr || "").trim().split("\n").pop() || "ok"}`
      }
    }
    const { config, changed } = writeConfig(CODEX_CONFIG, { ...common, agentId: codexAgent }, explicitFor("codex-agent-id"))
    log(`✓ Codex plugin staged → ${staged}${b ? `\n    previous staging backed up to ${b}` : ""}`)
    log(`  marketplace ${CODEX_MARKETPLACE} (${market.name}); codex plugin add: ${installMsg}`)
    log(`  config ${CODEX_CONFIG}: ${changed.length ? changed.join(", ") : "unchanged"}`)
    if (flags["codex-writable-vault"]) log(`  sandbox: ${codexWritableVault(vaultAbs)}`)
    installed.push({ tool: "codex", agentId: config.agentId || codexAgent, configFile: CODEX_CONFIG, cfg: config })
  }

  if (want.includes("hermes")) {
    // Python plugin (hooks, skills, /vault command) + the shared Node core it calls
    const dest = path.join(HERMES_DIR, "plugins", "obsidian-memory")
    const b = replaceDir(path.join(REPO, "hermes"), dest, path.join(HERMES_DIR, "backups-obsidian-memory"))
    if (!DRY) {
      fs.mkdirSync(path.join(dest, "core"), { recursive: true })
      for (const f of CORE_FILES) fs.copyFileSync(path.join(REPO, "claude", "scripts", f), path.join(dest, "core", f))
      copyDir(path.join(REPO, "shared", "vault"), path.join(dest, "assets", "vault"))
      copyDir(path.join(REPO, "claude", "skills", "obsidian-memory", "references"), path.join(dest, "skills", "obsidian-memory", "references"))
      fs.copyFileSync(path.join(REPO, "LICENSE.upstream"), path.join(dest, "LICENSE.upstream"))
    }
    // user plugins are off until listed in plugins.enabled
    let enableMsg = "skipped (dry-run)"
    if (!DRY) {
      const r = spawnSync("hermes", ["plugins", "enable", "obsidian-memory"], { encoding: "utf8", env: { ...process.env, HERMES_HOME: HERMES_DIR } })
      if (r.error) enableMsg = "hermes CLI not found — enable later with: hermes plugins enable obsidian-memory"
      else if (r.status !== 0) {
        const detail = `${r.stderr || ""} ${r.stdout || ""}`.trim().split("\n").pop() || `exit ${r.status}`
        enableMsg = `WARNING: hermes plugins enable failed (exit ${r.status}): ${detail}`
      } else {
        enableMsg = `${(r.stdout || r.stderr || "").trim().split("\n").pop() || "ok"}`
      }
    }
    const { config, changed } = writeConfig(HERMES_CONFIG, { ...common, agentId: hermesAgent }, explicitFor("hermes-agent-id"))
    log(`✓ Hermes Agent plugin → ${dest}${b ? `\n    previous install backed up to ${b}` : ""}`)
    log(`  hermes plugins enable: ${enableMsg}`)
    log(`  config ${HERMES_CONFIG}: ${changed.length ? changed.join(", ") : "unchanged"}`)
    installed.push({ tool: "hermes", agentId: config.agentId || hermesAgent, configFile: HERMES_CONFIG, cfg: config })
  }

  if (want.includes("omo")) {
    const dest = path.join(OMO_AGENT_DIR, "extensions", "obsidian-memory")
    const b = replaceDir(path.join(REPO, "omo"), dest, path.join(OMO_DIR, "backups-obsidian-memory"))
    if (!DRY) {
      fs.mkdirSync(path.join(dest, "core"), { recursive: true })
      fs.writeFileSync(path.join(dest, "core", "package.json"), '{\n  "type": "commonjs"\n}\n', "utf8")
      for (const f of CORE_FILES) fs.copyFileSync(path.join(REPO, "claude", "scripts", f), path.join(dest, "core", f))
      copyDir(path.join(REPO, "shared", "vault"), path.join(dest, "assets", "vault"))
      copyDir(path.join(REPO, "claude", "skills", "obsidian-memory", "references"), path.join(dest, "skills", "obsidian-memory", "references"))
      fs.copyFileSync(path.join(REPO, "LICENSE.upstream"), path.join(dest, "LICENSE.upstream"))
    }
    const { config, changed } = writeConfig(OMO_CONFIG, { ...common, agentId: omoAgent }, explicitFor("omo-agent-id"))
    log(`✓ OMO extension → ${dest}${b ? `\n    previous install backed up to ${b}` : ""}`)
    log(`  config ${OMO_CONFIG}: ${changed.length ? changed.join(", ") : "unchanged"}`)
    installed.push({ tool: "omo", agentId: config.agentId || omoAgent, configFile: OMO_CONFIG, cfg: config })
  }

  // vault structure + shared tools (one setup per vault is enough; each agent registers itself)
  if (fs.existsSync(vaultAbs) || (DRY && flags["create-vault"])) {
    const todayIso = lib.today()
    for (const it of installed) {
      const toolCfg = it.cfg || readJson(it.configFile) || {}
      const privRel = toolCfg.privateRoot || `12-${it.agentId}`
      const sharedRel = toolCfg.sharedRoot || "12-shared"
      const baseSettings = lib.loadSettings()
      const S = {
        ...baseSettings,
        configFile: it.configFile,
        vaultPath: vaultAbs,
        vaultExists: true,
        agentId: it.agentId,
        deviceId: toolCfg.deviceId || device,
        language: toolCfg.language || language,
        python: toolCfg.python || baseSettings.python,
        privateName: privRel,
        sharedName: sharedRel,
        privateRoot: path.join(vaultAbs, privRel),
        sharedRoot: path.join(vaultAbs, sharedRel),
        draftRoot: path.join(vaultAbs, privRel, "session-drafts"),
        runtime: { claude: "Claude Code plugin (obsidian-memory)", opencode: "OpenCode plugin (obsidian-memory)", antigravity: "Antigravity plugin (obsidian-memory)", codex: "Codex plugin (obsidian-memory)", hermes: "Hermes Agent plugin (obsidian-memory)", omo: "OMO plugin (obsidian-memory)" }[it.tool],
      }
      const apply = Boolean(flags["setup-vault"]) && !DRY
      const updateTools = Boolean(flags["update-tools"])
      log(`\n[vault setup for ${it.agentId}]`)
      log(runSetup(S, { apply, updateTools }).replace(/^/gm, "  "))
      const initFiles = [
        [path.join(S.privateRoot, "memory_active.md"), `---\nupdated: ${todayIso}\ntype: memory-active\nagent: ${S.agentId}\n---\n\n## Current Focus\n- none\n\n## Blockers\n- none\n\n## Recently Done\n`],
        [path.join(S.privateRoot, "memory_corrections.md"), `---\ntype: memory-corrections\nagent: ${S.agentId}\n---\n\nPrepend-only log of logic/process mistakes (newest first). Not for style preferences.\n\n<!-- entries below -->\n`],
        [path.join(S.privateRoot, "memory_improvements_backlog.md"), `---\ntype: memory-backlog\nagent: ${S.agentId}\n---\n\n## Active\n\n## In Progress\n\n## Done\n`],
        [path.join(S.sharedRoot, "memory_decisions.md"), `---\ntype: memory-decisions\nupdated: ${todayIso}\n---\n\nAppend-only log of durable decisions.\n\n`],
      ]
      for (const [file, content] of initFiles) {
        if (!fs.existsSync(file)) {
          log(`  ${apply ? "create" : "would create"}  ${path.relative(vaultAbs, file)}`)
          if (apply) lib.ensureFile(file, content)
        }
      }
      if (!fs.existsSync(S.draftRoot)) {
        log(`  ${apply ? "mkdir" : "would mkdir"}   ${path.relative(vaultAbs, S.draftRoot)}/`)
        if (apply) fs.mkdirSync(S.draftRoot, { recursive: true })
      }
    }
    if (!flags["setup-vault"]) log("\n(dry-run only — re-run with --setup-vault to write, or run setup from inside the tool)")
    else if (DRY) log("\n(dry-run — no vault changes written)")
  }

  log("\nNext:")
  if (want.includes("claude")) log("  • Claude Code: restart or run /reload-plugins, then `node ~/.claude/skills/obsidian-memory/scripts/memory.js status`")
  if (want.includes("opencode")) log("  • OpenCode: restart, then call memory_configure / memory_setup")
  if (want.includes("antigravity")) log("  • Antigravity: restart (agy / IDE), then `node ~/.gemini/config/plugins/obsidian-memory/scripts/memory.js status`")
  if (want.includes("codex")) {
    log("  • Codex: start codex and open /hooks → review and trust the obsidian-memory hooks (they are skipped until trusted)")
    if (!flags["codex-writable-vault"]) log("    vault writes from Codex's sandbox may ask for approval; re-run with --codex-writable-vault to add the vault to writable_roots")
  }
  if (want.includes("hermes")) log(`  • Hermes Agent: start a new session (gateway: restart it), then /vault status — or \`node ${path.join(HERMES_DIR, "plugins", "obsidian-memory", "scripts", "memory.js")} status\``)
  if (want.includes("omo")) log(`  • OMO: restart omo or run /reload, then /obsidian-memory-vault status — or \`node ${path.join(OMO_AGENT_DIR, "extensions", "obsidian-memory", "scripts", "memory.js")} status\``)
}

main().catch((e) => {
  console.error(`install failed: ${e.message}`)
  process.exit(1)
})
