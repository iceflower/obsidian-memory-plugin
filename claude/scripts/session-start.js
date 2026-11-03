#!/usr/bin/env node
"use strict";

// SessionStart hook: inject bounded Obsidian memory context (startup/resume/clear/compact).

const { parseJson, readStdin } = require("./lib");

try {
  const input = parseJson(readStdin());
  const { buildContext } = require("./context");
  const additionalContext = buildContext(input.cwd || process.cwd());
  process.stdout.write(
    JSON.stringify({ hookSpecificOutput: { hookEventName: "SessionStart", additionalContext } })
  );
} catch (e) {
  // Never block a session because memory failed to load.
  process.stderr.write(`obsidian-memory session-start: ${e.message}\n`);
}
