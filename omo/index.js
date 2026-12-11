import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const PLUGIN_DIR = dirname(fileURLToPath(import.meta.url));
const SKILLS_DIR = join(PLUGIN_DIR, "skills");
const require = createRequire(import.meta.url);
const { CLI, core } = require("./scripts/_runtime.js");

const MAX_PROMPTS = 50;
const MAX_COMMANDS = 50;
const MAX_FILES = 80;
const VAULT_SUBCOMMANDS = [
  "status",
  "search",
  "done",
  "focus",
  "decision",
  "correction",
  "backlog",
  "drafts",
  "init",
  "context",
  "setup",
  "lint",
  "intake",
  "record",
  "graph",
  "retrieve",
  "recall",
  "gates",
  "auto-apply",
  "op",
  "promote",
];

const FILE_TOOLS = new Set(["write", "edit", "Write", "Edit", "multiedit", "MultiEdit", "NotebookEdit"]);
const SHELL_TOOLS = new Set(["bash", "powershell"]);
const EVAL_WRITE_PATTERN =
  /\b(?:write|write_text|write_bytes|writeFile|writeFileSync|appendFile|appendFileSync|Bun\.write)\s*\(|\btool\.(?:write|edit|multiedit|apply_patch)\s*\(|\bshutil\.(?:copy|copy2|copytree|move|rmtree)\b|\bos\.(?:remove|unlink|rename|replace)\b|\bfs\.(?:rmSync|unlinkSync|copyFileSync|renameSync|promises\.(?:writeFile|appendFile|rm|unlink|rename|copyFile))\b/;

function isChildSession(pi, ctx) {
  if (pi?.sessionKind === "worker") return true;
  try {
    return Boolean(ctx?.sessionManager?.getHeader?.()?.spawnedBy);
  } catch {
    return false;
  }
}

function sessionKey(ctx) {
  try {
    return ctx?.sessionManager?.getSessionId?.() || "default";
  } catch {
    return "default";
  }
}

function isRealPromptText(text) {
  const s = String(text || "").trim();
  if (!s) return false;
  if (s.startsWith("/")) return false;
  return !/^<(command-|local-command|system-reminder|bash-|user-memory-input)/.test(s);
}

function extractMessageText(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .filter((b) => b && b.type === "text" && typeof b.text === "string")
    .map((b) => b.text)
    .join("\n");
}

function normalizePathArg(raw, cwd) {
  const clean = String(raw || "").replace(/^@/, "").trim();
  if (!clean) return "";
  return resolve(cwd, core("lib.js").expandHome(clean));
}

function extractPatchPaths(raw) {
  const paths = [];
  const text = String(raw || "");
  for (const m of text.matchAll(/^\*\*\* (?:Add File|Update File|Delete File|Move to):\s*(.+?)\s*$/gm)) {
    if (m[1]) paths.push(m[1]);
  }
  return paths;
}

function extractFileToolPaths(toolName, input, cwd) {
  const ti = input || {};
  if (toolName === "apply_patch") {
    const raw = [];
    if (typeof ti.path === "string" && ti.path) raw.push(ti.path);
    raw.push(...extractPatchPaths(ti.input ?? ti.patch ?? ti.command));
    return [...new Set(raw.map((p) => normalizePathArg(p, cwd)).filter(Boolean))];
  }
  if (!FILE_TOOLS.has(toolName)) return [];
  const raw = [];
  for (const key of ["path", "file_path", "notebook_path"]) {
    if (typeof ti[key] === "string" && ti[key]) raw.push(ti[key]);
  }
  if (Array.isArray(ti.edits)) {
    for (const e of ti.edits) {
      if (e && typeof e === "object") {
        if (typeof e.path === "string" && e.path) raw.push(e.path);
        if (typeof e.file_path === "string" && e.file_path) raw.push(e.file_path);
      }
    }
  }
  return [...new Set(raw.map((p) => normalizePathArg(p, cwd)).filter(Boolean))];
}

function extractEvalStringCandidates(code, cwd, vaultPath) {
  const { expandHome } = core("lib.js");
  const { realish } = core("guard.js");
  const raw = [];
  for (const m of String(code || "").matchAll(/"([^"\n]+)"|'([^'\n]+)'|`([^`\n]+)`/g)) {
    raw.push(m[1] || m[2] || m[3] || "");
  }
  const bases = vaultPath ? [cwd, expandHome(vaultPath)] : [cwd];
  const out = new Set();
  for (const c of raw) {
    if (!c.includes("/") && !/^12-|memory_decisions\.md|wiki_promote_state\.jsonl|^raw-sources|obsidian-memory\.json$/.test(c)) continue;
    const expanded = expandHome(c.replace(/^@/, "").trim());
    if (!expanded) continue;
    if (expanded.startsWith("/") || /^[A-Za-z]:[\\/]/.test(expanded)) {
      out.add(realish(expanded));
    } else {
      for (const b of bases) out.add(realish(resolve(b, expanded)));
    }
  }
  return [...out];
}

function unquoteEvalLiteral(lit) {
  if (!lit || lit.length < 2) return "";
  const inner = lit.slice(1, -1);
  return inner.replace(/\\([\\'"`nrt$])/g, (_, ch) => {
    if (ch === "n") return "\n";
    if (ch === "r") return "\r";
    if (ch === "t") return "\t";
    return ch;
  });
}

function extractEmbeddedShellCommands(code) {
  const cmds = [];
  const patterns = [
    /\btool\.(?:bash|powershell)\s*\(\s*\{[^}]*?\bcommand\s*:\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)/g,
    /\b(?:exec|execSync|execFileSync|spawn|spawnSync)\s*\(\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)/g,
  ];
  for (const re of patterns) {
    for (const m of String(code || "").matchAll(re)) {
      const unquoted = unquoteEvalLiteral(m[1]);
      if (unquoted.trim()) cmds.push(unquoted);
    }
  }
  return cmds;
}

function evalGuardReason(code, cwd, S) {
  const text = String(code || "");
  if (!text.trim()) return null;
  const { decide, pathReason } = core("guard.js");
  for (const innerCmd of extractEmbeddedShellCommands(text)) {
    const innerReason = decide({ tool_name: "Bash", tool_input: { command: innerCmd }, cwd }, S);
    if (innerReason) return `[eval] ${innerReason.replace(/^\[Bash\]\s*/, "")}`;
  }
  const bashReason = decide({ tool_name: "Bash", tool_input: { command: text }, cwd }, S);
  if (bashReason) return `[eval] ${bashReason.replace(/^\[Bash\]\s*/, "")}`;
  if (!EVAL_WRITE_PATTERN.test(text)) return null;
  for (const target of extractEvalStringCandidates(text, cwd, S.vaultPath)) {
    const reason = pathReason(target, S);
    if (reason) return `[eval] ${reason}`;
  }
  return null;
}

function isEvalGitPush(code) {
  const text = String(code || "");
  if (!text) return false;
  const { isGitPush } = core("post-tool-use.js");
  if (isGitPush(text)) return true;
  if (/`[^`]*\bgit\b[^`]*\bpush\b[^`]*`/.test(text)) return true;
  if (/\[\s*["'](?:[^"']*\/)?git["']\s*,[^\]]*["']push["']/.test(text)) return true;
  return false;
}

function splitArgs(raw) {
  const s = String(raw || "");
  const out = [];
  let cur = "";
  let inToken = false;
  let quote = "";
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i];
    if (quote === "'") {
      if (ch === "'") quote = "";
      else cur += ch;
      continue;
    }
    if (quote === '"') {
      if (ch === "\\") {
        const next = s[i + 1];
        if (next === '"' || next === "\\" || next === "$" || next === "`") {
          cur += next;
          i += 1;
        } else {
          cur += ch;
        }
      } else if (ch === '"') {
        quote = "";
      } else {
        cur += ch;
      }
      continue;
    }
    if (/\s/.test(ch)) {
      if (inToken) {
        out.push(cur);
        cur = "";
        inToken = false;
      }
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      inToken = true;
    } else if (ch === "\\" && i + 1 < s.length) {
      cur += s[i + 1];
      i += 1;
      inToken = true;
    } else {
      cur += ch;
      inToken = true;
    }
  }
  if (inToken) out.push(cur);
  return out;
}

export default function obsidianMemoryOmo(pi) {
  const sessions = new Map();

  function getSession(ctx) {
    const id = sessionKey(ctx);
    let state = sessions.get(id);
    if (!state) {
      state = {
        contextText: null,
        cwd: ctx?.cwd || pi?.cwd || process.cwd(),
        prompts: [],
        files: new Set(),
        commands: [],
        lastAssistant: "",
        pushRemindedInTurn: false,
      };
      sessions.set(id, state);
    }
    if (ctx?.cwd && ctx.cwd !== state.cwd) {
      state.cwd = ctx.cwd;
      state.contextText = null;
    }
    return state;
  }

  function recordPrompt(state, text) {
    const { clip } = core("autosave.js");
    state.prompts.push(clip(text, 400));
    if (state.prompts.length > MAX_PROMPTS) state.prompts = state.prompts.slice(-MAX_PROMPTS);
  }

  function recordCommand(state, cmd) {
    const { clip } = core("autosave.js");
    const clipped = clip(cmd, 200);
    if (!clipped) return;
    state.commands.push(clipped);
    if (state.commands.length > MAX_COMMANDS) state.commands = state.commands.slice(-MAX_COMMANDS);
  }

  function recordFiles(state, paths) {
    for (const p of paths) {
      if (!p) continue;
      state.files.add(p);
    }
    if (state.files.size > MAX_FILES) {
      state.files = new Set([...state.files].slice(-MAX_FILES));
    }
  }

  function flushDraft(ctx, trigger, { requireThreshold = true, skipAutoApply = false } = {}) {
    if (isChildSession(pi, ctx)) return "";
    const state = sessions.get(sessionKey(ctx));
    if (!state || !state.prompts.length) return "";
    const S = core("lib.js").loadSettings();
    if (!S.vaultExists) return "";
    const { MIN_PROMPTS_FOR_SESSION_END, saveDraft } = core("autosave.js");
    if (requireThreshold && state.prompts.length < MIN_PROMPTS_FOR_SESSION_END && state.files.size === 0) return "";
    const cwd = ctx?.cwd || state.cwd || pi?.cwd || process.cwd();
    const sessionFile = ctx?.sessionManager?.getSessionFile?.() || "";
    const t = {
      prompts: state.prompts,
      files: state.files,
      commands: state.commands,
      lastAssistant: state.lastAssistant,
      cwd,
      branch: "",
    };
    return saveDraft(S, { sessionId: sessionKey(ctx), trigger, cwd, transcript: sessionFile }, t, { skipAutoApply });
  }

  async function hydrateFromBranch(state, ctx) {
    try {
      const count = ctx?.sessionManager?.getEntryCount?.();
      if (!count || typeof ctx?.sessionManager?.getBranch !== "function") return;
      const branch = await ctx.sessionManager.getBranch();
      if (!Array.isArray(branch)) return;
      const cwd = ctx?.cwd || state.cwd || process.cwd();
      for (const entry of branch) {
        if (!entry || entry.type !== "message" || !entry.message) continue;
        const msg = entry.message;
        if (msg.role === "user") {
          const text = extractMessageText(msg.content);
          if (isRealPromptText(text)) recordPrompt(state, text);
        } else if (msg.role === "assistant" && Array.isArray(msg.content)) {
          const text = extractMessageText(msg.content).trim();
          if (text) state.lastAssistant = text;
          for (const block of msg.content) {
            if (!block || block.type !== "toolCall") continue;
            const args = block.arguments || {};
            if (SHELL_TOOLS.has(block.name) && args.command) {
              const cmd = Array.isArray(args.command) ? args.command.join(" ") : String(args.command || "");
              if (cmd) recordCommand(state, cmd);
            } else if (FILE_TOOLS.has(block.name) || block.name === "apply_patch") {
              recordFiles(state, extractFileToolPaths(block.name, args, cwd));
            }
          }
        }
      }
    } catch {
      // Ignore disposed/ephemeral session read failures.
    }
  }

  pi.on("resources_discover", (event) => {
    if (!existsSync(SKILLS_DIR)) return;
    return {
      skillPaths: [event?.scopedEntries ? { path: SKILLS_DIR, scope: "user" } : SKILLS_DIR],
    };
  });

  pi.on("session_start", async (_event, ctx) => {
    if (isChildSession(pi, ctx)) return;
    const state = getSession(ctx);
    try {
      state.contextText = core("context.js").buildContext(state.cwd);
    } catch {
      state.contextText = null;
    }
    await hydrateFromBranch(state, ctx);
  });

  pi.on("turn_start", (_event, ctx) => {
    const state = sessions.get(sessionKey(ctx));
    if (state) state.pushRemindedInTurn = false;
  });

  pi.on(
    "before_agent_start",
    (event, ctx) => {
      if (isChildSession(pi, ctx)) return;
      const grants = ctx?.session?.grants;
      if (grants !== undefined && typeof grants?.has === "function" && !grants.has("extensions.prompt")) return;

      const state = getSession(ctx);
      if (state.contextText === null) {
        try {
          state.contextText = core("context.js").buildContext(state.cwd);
        } catch {
          state.contextText = "";
        }
      }

      if (event?.preview !== true && (event?.trigger === undefined || event?.trigger === "prompt")) {
        if (typeof event?.prompt === "string" && isRealPromptText(event.prompt)) {
          recordPrompt(state, event.prompt);
        }
      }

      if (!state.contextText) return;
      return {
        systemPrompt: event?.systemPrompt ? `${event.systemPrompt}\n\n${state.contextText}` : state.contextText,
        systemPromptCache: "volatile",
      };
    },
    { previewSafe: true }
  );

  pi.on("tool_call", async (event, ctx) => {
    const S = core("lib.js").loadSettings();
    if (!S.vaultExists) return;

    const cwd = ctx?.cwd || pi?.cwd || process.cwd();
    const { decide } = core("guard.js");
    const toolName = event?.toolName;
    const input = event?.input || {};
    let reason = null;

    if (SHELL_TOOLS.has(toolName)) {
      const command = Array.isArray(input.command) ? input.command.join(" ") : String(input.command || "");
      reason = decide({ tool_name: "Bash", tool_input: { command }, cwd }, S);
    } else if (toolName === "eval") {
      if (typeof input.code === "string") reason = evalGuardReason(input.code, cwd, S);
    } else if (FILE_TOOLS.has(toolName) || toolName === "apply_patch") {
      for (const filePath of extractFileToolPaths(toolName, input, cwd)) {
        reason = decide({ tool_name: "Write", tool_input: { file_path: filePath }, cwd }, S);
        if (reason) break;
      }
    }

    if (!reason) return;

    if (ctx?.hasUI && typeof ctx?.ui?.confirm === "function") {
      const ok = await ctx.ui.confirm(
        "[obsidian-memory] Protected vault path",
        `${reason}\n\nApprove only if the user explicitly asked for exactly this change.`,
        { audience: "session" }
      );
      return ok ? undefined : { block: true, reason: `[obsidian-memory] ${reason}` };
    }

    return { block: true, reason: `[obsidian-memory] ${reason} (blocked: confirmation UI unavailable)` };
  });

  pi.on("tool_result", (event, ctx) => {
    if (event?.isError) return;
    const state = isChildSession(pi, ctx) ? null : getSession(ctx);
    const cwd = ctx?.cwd || state?.cwd || pi?.cwd || process.cwd();
    const toolName = event?.toolName;
    const input = event?.input || {};

    if (state) {
      if (SHELL_TOOLS.has(toolName)) {
        const cmd = Array.isArray(input.command) ? input.command.join(" ") : String(input.command || "");
        if (cmd) recordCommand(state, cmd);
      } else if (toolName === "eval") {
        const summary = typeof input.summary === "string" && input.summary.trim() ? input.summary : input.code;
        if (summary) recordCommand(state, `eval(${input.language || "?"}): ${summary}`);
        if (Array.isArray(event?.details?.writtenFiles)) {
          recordFiles(
            state,
            event.details.writtenFiles.map((p) => normalizePathArg(p, cwd))
          );
        }
      } else if (FILE_TOOLS.has(toolName) || toolName === "apply_patch") {
        recordFiles(state, extractFileToolPaths(toolName, input, cwd));
      }
    }

    const S = core("lib.js").loadSettings();
    if (!S.vaultExists) return;

    let pushed = false;
    if (SHELL_TOOLS.has(toolName)) {
      const cmd = Array.isArray(input.command) ? input.command.join(" ") : String(input.command || "");
      pushed = core("post-tool-use.js").isGitPush(cmd);
    } else if (toolName === "eval" && !state?.pushRemindedInTurn) {
      pushed = isEvalGitPush(input.code);
    }

    if (!pushed) return;
    if (state) state.pushRemindedInTurn = true;
    const msg = core("post-tool-use.js").reminder(S);
    return {
      content: [...(Array.isArray(event?.content) ? event.content : []), { type: "text", text: `\n\n${msg}` }],
    };
  });

  pi.on("message_end", (event, ctx) => {
    if (isChildSession(pi, ctx)) return;
    if (event?.message?.role !== "assistant") return;
    const text = extractMessageText(event.message.content).trim();
    if (!text) return;
    getSession(ctx).lastAssistant = text;
  });

  pi.on("agent_end", (_event, ctx) => {
    flushDraft(ctx, "turn end", { requireThreshold: true, skipAutoApply: false });
  });

  pi.on("session_before_compact", (event, ctx) => {
    flushDraft(ctx, `precompact (${event?.reason || "auto"})`, { requireThreshold: false, skipAutoApply: false });
  });

  pi.on("session_compact", (event, ctx) => {
    if (!event?.accepted || isChildSession(pi, ctx)) return;
    const state = getSession(ctx);
    try {
      state.contextText = core("context.js").buildContext(ctx?.cwd || state.cwd || process.cwd());
    } catch {
      state.contextText = null;
    }
  });

  pi.on("session_shutdown", (event, ctx) => {
    flushDraft(ctx, `session-end (${event?.reason || "shutdown"})`, { requireThreshold: true, skipAutoApply: true });
    sessions.delete(sessionKey(ctx));
  });

  pi.registerCommand("obsidian-memory-vault", {
    description: "Obsidian memory CLI (status, search, done, focus, decision, ...)",
    argumentHint: "<command> [args]",
    requiresArguments: false,
    getArgumentCompletions(prefix) {
      if (/\s/.test(prefix)) return null;
      const items = VAULT_SUBCOMMANDS.filter((c) => c.startsWith(prefix)).map((c) => ({ value: c, label: c }));
      return items.length ? items : null;
    },
    handler: async (args, ctx) => {
      const nodeBin = process.env.OBSIDIAN_NODE || "node";
      const parsed = splitArgs(args);
      const cmdEnv = { ...process.env, OBSIDIAN_RUNTIME: "omo", OBSIDIAN_CLI: CLI };
      if (parsed[0] === "MEMORY_OPERATOR_APPROVED=1") {
        parsed.shift();
        cmdEnv.MEMORY_OPERATOR_APPROVED = "1";
      }
      const argv = parsed.length ? parsed : ["status"];
      const cwd = ctx?.cwd || pi?.cwd || process.cwd();
      let output = "";
      let ok = true;
      try {
        output = execFileSync(nodeBin, [CLI, ...argv], {
          cwd,
          encoding: "utf8",
          timeout: 120000,
          maxBuffer: 8 * 1024 * 1024,
          env: cmdEnv,
        }).trimEnd();
      } catch (e) {
        ok = false;
        const msg = [e.stdout, e.stderr, e.message].filter(Boolean).join("\n").trim();
        output = msg || "obsidian-memory: command failed";
      }
      const text = output || "(no output)";
      ctx?.ui?.notify?.(text, ok ? "info" : "error");
      return text;
    },
  });
}
