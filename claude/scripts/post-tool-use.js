#!/usr/bin/env node
"use strict";

// PostToolUse(Bash) hook: after a `git push`, remind Claude to update operational memory.

const path = require("path");
const { loadSettings, parseJson, readStdin } = require("./lib");

function shellTokens(command) {
  const tokens = [];
  let current = "";
  let quote = "";
  let escaped = false;
  const flush = () => {
    if (current) tokens.push({ type: "word", value: current });
    current = "";
  };
  for (const ch of String(command)) {
    if (escaped) {
      current += ch;
      escaped = false;
    } else if (quote) {
      if (ch === quote) quote = "";
      else if (ch === "\\" && quote === '"') escaped = true;
      else current += ch;
    } else if (ch === "\\") escaped = true;
    else if (ch === "'" || ch === '"') quote = ch;
    else if (/\s/.test(ch)) flush();
    else if (";&|()\n".includes(ch)) {
      flush();
      tokens.push({ type: "operator", value: ch });
    } else current += ch;
  }
  flush();
  return tokens;
}

function isGitPush(command) {
  const tokens = shellTokens(command || "");
  for (let i = 0; i < tokens.length; i += 1) {
    const t = tokens[i];
    if (t.type !== "word" || !(t.value === "git" || t.value.endsWith("/git"))) continue;
    if (i > 0 && tokens[i - 1].type !== "operator") continue;
    let c = i + 1;
    // skip global options like -C <dir>, -c k=v, --no-pager
    while (tokens[c] && tokens[c].type === "word" && tokens[c].value.startsWith("-")) {
      c += ["-C", "-c"].includes(tokens[c].value) ? 2 : 1;
    }
    if (tokens[c] && tokens[c].value === "push") return true;
  }
  return false;
}

function main() {
  const input = parseJson(readStdin());
  if (input.tool_name !== "Bash") return;
  if (!isGitPush((input.tool_input || {}).command)) return;
  const S = loadSettings();
  if (!S.vaultExists) return;
  const additionalContext = reminder(S);
  process.stdout.write(JSON.stringify({ hookSpecificOutput: { hookEventName: "PostToolUse", additionalContext } }));
}

function reminder(S) {
  const cli = `node "${S.cli}"`;
  return [
    "[obsidian-memory] `git push` done. If this changed the state of the work, update Obsidian memory" +
      ` (write entries in ${S.language}):`,
    `- Finished work: ${cli} done "<repo>: <what was done>"`,
    `- Durable decision for other projects/agents: ${cli} decision "..." [--by user]`,
    `- A logic/process mistake: ${cli} correction --title ... --error ... --fix ...`,
    "- For a trivial push, write nothing (no performative writes).",
  ].join("\n");
}

if (require.main === module) {
  try {
    main();
  } catch (e) {
    process.stderr.write(`obsidian-memory post-tool-use: ${e.message}\n`);
  }
}

module.exports = { isGitPush, reminder };
