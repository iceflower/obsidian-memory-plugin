"use strict";

// Loads the shared obsidian-memory core for OMO native.
// Installed layout: <plugin>/core/*.js (copied from the Claude plugin's scripts by install.mjs).
// Repo layout:      <repo>/claude/scripts/*.js
// Sets OBSIDIAN_RUNTIME=omo and OBSIDIAN_CLI only during module initialization so a long-lived
// OMO host process does not leak those env vars into child shells running other agents.

const fs = require("fs");
const path = require("path");

const CLI = path.join(__dirname, "memory.js");
const CORE = [path.join(__dirname, "..", "core"), path.join(__dirname, "..", "..", "claude", "scripts")].find((d) =>
  fs.existsSync(path.join(d, "lib.js"))
);
if (!CORE) throw new Error("obsidian-memory core not found (reinstall with install.mjs)");

function withOmoEnv(fn) {
  if (process.env.OBSIDIAN_KEEP_RUNTIME_ENV === "1") {
    process.env.OBSIDIAN_RUNTIME = process.env.OBSIDIAN_RUNTIME || "omo";
    process.env.OBSIDIAN_CLI = process.env.OBSIDIAN_CLI || CLI;
    return fn();
  }
  const prevRuntime = process.env.OBSIDIAN_RUNTIME;
  const prevCli = process.env.OBSIDIAN_CLI;
  process.env.OBSIDIAN_RUNTIME = "omo";
  process.env.OBSIDIAN_CLI = CLI;
  try {
    return fn();
  } finally {
    if (prevRuntime === undefined) delete process.env.OBSIDIAN_RUNTIME;
    else process.env.OBSIDIAN_RUNTIME = prevRuntime;
    if (prevCli === undefined) delete process.env.OBSIDIAN_CLI;
    else process.env.OBSIDIAN_CLI = prevCli;
  }
}

const cache = new Map();

function core(name) {
  if (!cache.has(name)) {
    cache.set(
      name,
      withOmoEnv(() => require(path.join(CORE, name)))
    );
  }
  return cache.get(name);
}

module.exports = { CLI, CORE, core };
