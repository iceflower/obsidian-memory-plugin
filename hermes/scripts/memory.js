#!/usr/bin/env node
"use strict";

// obsidian-memory CLI for Hermes Agent — same commands as the Claude Code plugin's memory.js
// (status, init, done, focus, decision, correction, backlog, search, drafts, setup, lint, intake, record, graph, retrieve, recall, promote, gates, auto-apply, op, context),
// but reads the Hermes config (${HERMES_HOME:-~/.hermes}/obsidian-memory.json) and records under the Hermes agent id.

const { core } = require("./_runtime");

core("memory.js").main();
