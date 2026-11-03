"use strict";

// Loads the shared obsidian-memory core for Antigravity.
// Installed layout: <plugin>/core/*.js (copied from the Claude plugin's scripts by install.mjs).
// Repo layout:      <repo>/claude/scripts/*.js
// Must run before any core module is required: the core reads these env vars at load time.

const fs = require("fs");
const path = require("path");

process.env.OBSIDIAN_RUNTIME = process.env.OBSIDIAN_RUNTIME || "antigravity";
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

// Older transcripts store tool args as JSON-encoded strings ("\"ls\""); hook payloads use plain values.
function argValue(v) {
  if (typeof v === "string" && v.length >= 2 && v.startsWith('"') && v.endsWith('"')) {
    try {
      return JSON.parse(v);
    } catch {}
  }
  return v;
}

function out(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

module.exports = { CORE, argValue, core, out, readStdinJson };
