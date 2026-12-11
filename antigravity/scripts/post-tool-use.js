#!/usr/bin/env node
"use strict";

// PostToolUse(run_command) hook. Antigravity's PostToolUse cannot inject context, so after a
// successful `git push` this leaves a marker that pre-invocation.js turns into a one-turn reminder.

const fs = require("fs");
const os = require("os");
const path = require("path");
const { argValue, core, out, readStdinJson } = require("./_runtime");

function markerPath(conversationId) {
  const uid = typeof process.getuid === "function" ? process.getuid() : "local";
  return path.join(os.tmpdir(), `obsidian-memory-antigravity-${uid}`, `${String(conversationId || "unknown").replace(/[^\w-]/g, "")}.push`);
}

if (require.main === module) {
  try {
    const input = readStdinJson();
    const call = input.toolCall || {};
    const command = argValue((call.args || {}).CommandLine) || "";
    if (call.name === "run_command" && !input.error && core("post-tool-use.js").isGitPush(command)) {
      const file = markerPath(input.conversationId);
      fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
      fs.writeFileSync(file, String(command), { encoding: "utf8", mode: 0o600 });
    }
  } catch (e) {
    process.stderr.write(`obsidian-memory post-tool-use: ${e.message}\n`);
  }
  out({});
}

module.exports = { markerPath };
