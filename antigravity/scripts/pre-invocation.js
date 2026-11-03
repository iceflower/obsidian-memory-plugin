#!/usr/bin/env node
"use strict";

// PreInvocation hook: if the previous tool step was a `git push` (marker from post-tool-use.js),
// inject a one-turn memory-update reminder. Otherwise do nothing.

const fs = require("fs");
const { core, out, readStdinJson } = require("./_runtime");
const { markerPath } = require("./post-tool-use");

let result = {};
try {
  const input = readStdinJson();
  const file = markerPath(input.conversationId);
  if (fs.existsSync(file)) {
    fs.rmSync(file, { force: true });
    const S = core("lib.js").loadSettings();
    if (S.vaultExists) result = { injectSteps: [{ ephemeralMessage: core("post-tool-use.js").reminder(S) }] };
  }
} catch (e) {
  process.stderr.write(`obsidian-memory pre-invocation: ${e.message}\n`);
}
out(result);
