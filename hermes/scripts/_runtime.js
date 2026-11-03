"use strict";

// Loads the shared obsidian-memory core for Hermes Agent.
// Installed layout: <plugin>/core/*.js (copied from the Claude plugin's scripts by install.mjs).
// Repo layout:      <repo>/claude/scripts/*.js
// Must run before any core module is required: the core reads these env vars at load time.

const fs = require("fs");
const path = require("path");

process.env.OBSIDIAN_RUNTIME = process.env.OBSIDIAN_RUNTIME || "hermes";
process.env.OBSIDIAN_CLI = process.env.OBSIDIAN_CLI || path.join(__dirname, "memory.js");

const CORE = [path.join(__dirname, "..", "core"), path.join(__dirname, "..", "..", "claude", "scripts")].find((d) =>
  fs.existsSync(path.join(d, "lib.js"))
);
if (!CORE) throw new Error("obsidian-memory core not found (reinstall with install.mjs)");

const core = (name) => require(path.join(CORE, name));

function readStdinJson() {
  try {
    const raw = fs.readFileSync(0, "utf8");
    return raw.trim() ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function out(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

module.exports = { CORE, core, out, readStdinJson };
