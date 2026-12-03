#!/usr/bin/env node
"use strict";

// obsidian-memory CLI for OMO native — same commands as the Claude Code plugin's memory.js,
// reading ${OMO_HOME:-~/.omo}/obsidian-memory.json and recording under the OMO agent id.

process.env.OBSIDIAN_KEEP_RUNTIME_ENV = "1";
const { core } = require("./_runtime");

core("memory.js").main();
