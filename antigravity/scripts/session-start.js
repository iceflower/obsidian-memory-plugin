#!/usr/bin/env node
"use strict";

// SessionStart hook: inject the bounded Obsidian memory context as a persistent system message.

const { core, out, readStdinJson } = require("./_runtime");

try {
  const input = readStdinJson();
  const cwd = (input.workspacePaths || [])[0] || process.cwd();
  const text = core("context.js").buildContext(cwd);
  out({ injectSteps: [{ systemMessage: { systemMessage: text } }] });
} catch (e) {
  // Never block a session because memory failed to load.
  process.stderr.write(`obsidian-memory session-start: ${e.message}\n`);
  out({});
}
