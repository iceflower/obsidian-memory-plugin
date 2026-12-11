"use strict";

// Shared helpers for the obsidian-memory Claude Code plugin.
// Port of https://github.com/kkonstvol-lab/obsidian-memory (MIT) for Claude Code.

const fs = require("fs");
const os = require("os");
const path = require("path");
const crypto = require("crypto");
const { execFileSync } = require("child_process");

// Host runtime. This core is shared by the Claude Code, Antigravity, Codex, Hermes and OMO plugins;
// the Antigravity/Codex/Hermes/OMO wrappers set OBSIDIAN_RUNTIME before loading it.
const RUNTIMES = {
  claude: {
    configDir: () => process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), ".claude"),
    agentPrefix: "claude",
    label: "Claude Code plugin (obsidian-memory)",
    summaryHint: "`/obsidian-memory:session-summary`",
    wikiHint: "the `wiki` skill",
  },
  antigravity: {
    configDir: () => path.join(os.homedir(), ".gemini"),
    agentPrefix: "antigravity",
    label: "Antigravity plugin (obsidian-memory)",
    summaryHint: "the `session-summary` skill",
    wikiHint: "the `wiki` skill",
  },
  codex: {
    configDir: () => process.env.CODEX_HOME || path.join(os.homedir(), ".codex"),
    agentPrefix: "codex",
    label: "Codex plugin (obsidian-memory)",
    summaryHint: "the `obsidian-memory:session-summary` skill",
    wikiHint: "the `obsidian-memory:wiki` skill",
  },
  hermes: {
    configDir: () => process.env.HERMES_HOME || path.join(os.homedir(), ".hermes"),
    agentPrefix: "hermes",
    label: "Hermes Agent plugin (obsidian-memory)",
    summaryHint: "the `obsidian-memory:session-summary` skill",
    wikiHint: "the `obsidian-memory:wiki` skill",
  },
  omo: {
    configDir: () => process.env.OMO_HOME || path.join(os.homedir(), ".omo"),
    agentPrefix: "omo",
    label: "OMO plugin (obsidian-memory)",
    summaryHint: "the `obsidian-memory-session-summary` skill (`$obsidian-memory-session-summary` or `/skill:obsidian-memory-session-summary`)",
    wikiHint: "the `obsidian-memory-wiki` skill (`$obsidian-memory-wiki` or `/skill:obsidian-memory-wiki`)",
  },
};
const RUNTIME_NAME = RUNTIMES[process.env.OBSIDIAN_RUNTIME] ? process.env.OBSIDIAN_RUNTIME : "claude";
const RUNTIME = RUNTIMES[RUNTIME_NAME];

// Config file: $OBSIDIAN_MEMORY_CONFIG > <runtime config dir>/obsidian-memory.json
// (Claude: ${CLAUDE_CONFIG_DIR:-~/.claude}, Antigravity: ~/.gemini, Codex: ${CODEX_HOME:-~/.codex}, Hermes: ${HERMES_HOME:-~/.hermes}, OMO: ${OMO_HOME:-~/.omo})
function resolveConfigFile() {
  return process.env.OBSIDIAN_MEMORY_CONFIG || path.join(RUNTIME.configDir(), "obsidian-memory.json");
}
const CONFIG_FILE = resolveConfigFile();

// The memory CLI the agent should call (the Antigravity/Codex wrappers set OBSIDIAN_CLI to themselves).
const CLI_PATH = process.env.OBSIDIAN_CLI || path.join(__dirname, "memory.js");

// "MacBook-Pro.local" → "macbook-pro"
function hostSlug() {
  return (
    os
      .hostname()
      .replace(/\.(local|lan|home)$/i, "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "") || "device"
  );
}

// The OS "Documents" folder, honoring XDG user dirs on Linux (e.g. ~/문서 on a Korean locale).
function documentsDir() {
  if (process.env.XDG_DOCUMENTS_DIR) return expandHome(process.env.XDG_DOCUMENTS_DIR.replace(/^\$HOME/, "~"));
  try {
    const dirs = fs.readFileSync(path.join(process.env.XDG_CONFIG_HOME || path.join(os.homedir(), ".config"), "user-dirs.dirs"), "utf8");
    const m = dirs.match(/^XDG_DOCUMENTS_DIR="?([^"\n]+)"?/m);
    if (m) return expandHome(m[1].replace(/^\$HOME/, "~"));
  } catch {}
  return path.join(os.homedir(), "Documents");
}

const DEFAULT_VAULT = path.join(documentsDir(), "agent-memory");

function expandHome(p) {
  return String(p || "").replace(/^~(?=$|\/)/, os.homedir());
}

function parseJson(raw, fallback = {}) {
  try {
    return raw && raw.trim() ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}

function readStdin() {
  try {
    return fs.readFileSync(0, "utf8");
  } catch {
    return "";
  }
}

function readSafe(filePath, maxChars = Infinity) {
  try {
    if (!filePath || !fs.existsSync(filePath)) return "";
    const text = fs.readFileSync(filePath, "utf8").replace(/\r\n/g, "\n");
    return text.length > maxChars ? `${text.slice(0, maxChars)}\n...[truncated]` : text;
  } catch {
    return "";
  }
}

function readExisting(filePath) {
  if (!filePath) return "";
  try {
    return fs.readFileSync(filePath, "utf8").replace(/\r\n/g, "\n");
  } catch (err) {
    if (err && err.code === "ENOENT") return "";
    throw err;
  }
}

function writeAtomic(filePath, content) {
  let mode;
  try {
    const st = fs.lstatSync(filePath);
    if (st.isSymbolicLink()) throw new Error(`refusing atomic write to symlink: ${filePath}`);
    mode = st.mode;
  } catch (err) {
    if (!err || err.code !== "ENOENT") throw err;
  }
  const dir = path.dirname(filePath);
  fs.mkdirSync(dir, { recursive: true });
  const tmp = path.join(dir, `.${path.basename(filePath)}.tmp-${process.pid}-${Date.now()}-${Math.random().toString(16).slice(2)}`);
  try {
    fs.writeFileSync(tmp, content, "utf8");
    if (mode !== undefined) fs.chmodSync(tmp, mode);
    fs.renameSync(tmp, filePath);
  } catch (err) {
    try {
      fs.unlinkSync(tmp);
    } catch {}
    throw err;
  }
}

// Priority: env (OBSIDIAN_*) > plugin userConfig (CLAUDE_PLUGIN_OPTION_*) > config file > defaults.
// Every machine-specific value lives here, never in skills/docs.
function loadSettings() {
  const configFile = resolveConfigFile();
  const file = parseJson(readSafe(configFile));
  const env = process.env;
  const pick = (envKeys, fileKey, fallback) => {
    for (const k of envKeys) if (env[k]) return env[k];
    return file[fileKey] !== undefined && file[fileKey] !== "" ? file[fileKey] : fallback;
  };
  const vaultPath = path.resolve(expandHome(pick(["OBSIDIAN_VAULT_PATH", "CLAUDE_PLUGIN_OPTION_VAULT_PATH"], "vaultPath", DEFAULT_VAULT)));
  const deviceId = String(pick(["OBSIDIAN_DEVICE_ID"], "deviceId", hostSlug()));
  const agentId = String(pick(["OBSIDIAN_AGENT_ID", "CLAUDE_PLUGIN_OPTION_AGENT_ID"], "agentId", `${RUNTIME.agentPrefix}-${deviceId}`));
  const sharedName = String(pick(["OBSIDIAN_SHARED_ROOT"], "sharedRoot", "12-shared"));
  const privateName = String(pick(["OBSIDIAN_PRIVATE_ROOT"], "privateRoot", `12-${agentId}`));
  return {
    runtimeName: RUNTIME_NAME,
    runtime: RUNTIME.label,
    summaryHint: RUNTIME.summaryHint,
    wikiHint: RUNTIME.wikiHint,
    cli: CLI_PATH,
    configFile,
    vaultPath,
    agentId,
    deviceId,
    language: String(pick(["OBSIDIAN_LANGUAGE"], "language", "English")),
    python: String(pick(["OBSIDIAN_PYTHON"], "python", process.platform === "win32" ? "python" : "python3")),
    sharedName,
    privateName,
    sharedRoot: path.join(vaultPath, sharedName),
    privateRoot: path.join(vaultPath, privateName),
    draftRoot: path.join(vaultPath, privateName, "session-drafts"),
    maxContextChars: Number(pick(["OBSIDIAN_CONTEXT_MAX_CHARS"], "maxContextChars", 20000)),
    autoApply: autoApplyPolicy(env.OBSIDIAN_AUTO_APPLY, file.autoApply),
    vaultExists: fs.existsSync(vaultPath),
  };
}

// Opt-in auto-apply policy (config key `autoApply`, env OBSIDIAN_AUTO_APPLY as JSON overrides it).
// Off unless `enabled: true`; the Python side (12-shared/scripts/auto_apply.py) enforces every limit.
function autoApplyPolicy(envValue, fileValue) {
  if (envValue) {
    const parsed = parseJson(envValue, null);
    if (parsed && typeof parsed === "object") return parsed;
  }
  return fileValue && typeof fileValue === "object" ? fileValue : {};
}

// Same location as promotion.py default_runtime_root(): outside the vault, keyed by the vault path.
function runtimeRoot(vaultPath) {
  if (process.env.OBSIDIAN_MEMORY_RUNTIME_ROOT) return path.resolve(expandHome(process.env.OBSIDIAN_MEMORY_RUNTIME_ROOT));
  let real = path.resolve(vaultPath);
  try {
    real = fs.realpathSync(real);
  } catch {}
  const key = crypto.createHash("sha256").update(real).digest("hex").slice(0, 16);
  return path.join(os.homedir(), ".obsidian-memory", "runtime", key);
}

// Env passed to the vault's Python tools so they record the right agent/device.
function toolEnv(S) {
  return {
    ...process.env,
    OBSIDIAN_AGENT_ID: S.agentId,
    OBSIDIAN_PRIVATE_ROOT: S.privateName,
    OBSIDIAN_SHARED_ROOT: S.sharedName || "12-shared",
    OBSIDIAN_DEVICE_ID: S.deviceId,
    OBSIDIAN_AUTO_APPLY: JSON.stringify(S.autoApply || {}),
    PYTHONDONTWRITEBYTECODE: "1",
  };
}

function today() {
  // Local date (YYYY-MM-DD), not UTC, so entries match the user's calendar.
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function shortHash(...parts) {
  return crypto.createHash("sha1").update(parts.join("␟")).digest("hex").slice(0, 10);
}

function gitValue(cwd, args) {
  try {
    return execFileSync("git", ["-C", cwd, ...args], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
      timeout: 2000,
    }).trim();
  } catch {
    return "";
  }
}

function repoInfo(cwd) {
  const root = gitValue(cwd, ["rev-parse", "--show-toplevel"]);
  if (!root) return { cwd, gitRoot: "", branch: "", remote: "", needles: [path.basename(cwd || "")].filter(Boolean) };
  const branch = gitValue(root, ["branch", "--show-current"]);
  const remote = gitValue(root, ["remote", "get-url", "origin"]);
  const remoteSlug = remote
    .replace(/^git@[^:]+:/, "")
    .replace(/^https?:\/\/[^/]+\//, "")
    .replace(/\.git$/, "");
  return { cwd, gitRoot: root, branch, remote, needles: [path.basename(root), remoteSlug].filter(Boolean) };
}

// Is `target` inside `dir` (or equal to it)?
function isInside(target, dir) {
  const rel = path.relative(path.resolve(dir), path.resolve(target));
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
}

function ensureFile(filePath, initial) {
  try {
    const st = fs.lstatSync(filePath);
    if (st.isSymbolicLink()) throw new Error(`refusing to initialize symlink: ${filePath}`);
    return false;
  } catch (err) {
    if (!err || err.code !== "ENOENT") throw err;
  }
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  try {
    fs.writeFileSync(filePath, initial, { encoding: "utf8", flag: "wx" });
    return true;
  } catch (err) {
    if (err && err.code === "EEXIST") return false;
    throw err;
  }
}

module.exports = {
  CLI_PATH,
  CONFIG_FILE,
  DEFAULT_VAULT,
  documentsDir,
  hostSlug,
  toolEnv,
  ensureFile,
  expandHome,
  isInside,
  loadSettings,
  parseJson,
  readExisting,
  readSafe,
  readStdin,
  repoInfo,
  runtimeRoot,
  shortHash,
  today,
  writeAtomic,
};
