#!/usr/bin/env node
"use strict";

// obsidian-memory CLI for Codex — same commands as the Claude Code plugin's memory.js
// (status, init, done, focus, decision, correction, backlog, search, drafts, setup, lint, intake, record, graph, retrieve, recall, promote, gates, auto-apply, op, context),
// but reads the Codex config (${CODEX_HOME:-~/.codex}/obsidian-memory.json) and records under the Codex agent id.

const { core } = require("./_runtime");

core("memory.js").main();
