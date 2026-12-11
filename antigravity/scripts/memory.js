#!/usr/bin/env node
"use strict";

// obsidian-memory CLI for Antigravity — same commands as the Claude Code plugin's memory.js
// (status, init, done, focus, decision, correction, backlog, search, drafts, setup, lint, intake, record, graph, retrieve, recall, promote, gates, auto-apply, op, context),
// but reads the Antigravity config (~/.gemini/obsidian-memory.json) and records under the Antigravity agent id.

const { core } = require("./_runtime");

core("memory.js").main();
