#!/usr/bin/env node
"use strict";

// SessionStart hook: inject the bounded Obsidian memory context as developer context.

const { core, out, readStdinJson } = require("./_runtime");

try {
  const input = readStdinJson();
  const additionalContext = core("context.js").buildContext(input.cwd || process.cwd());
  out({ hookSpecificOutput: { hookEventName: "SessionStart", additionalContext } });
} catch (e) {
  // Never block a session because memory failed to load.
  process.stderr.write(`obsidian-memory session-start: ${e.message}\n`);
}
