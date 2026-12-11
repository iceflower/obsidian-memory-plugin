#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
GRAPH_SRC = next(candidate for candidate in (ROOT.parent / "graph", TEST_PATH.parents[2] / "vault/graph") if (candidate / "extract_vault.py").is_file())
REPO_OVERRIDE = os.environ.get("OBSIDIAN_MEMORY_PLUGIN_REPO")
REPO = Path(REPO_OVERRIDE).resolve() if REPO_OVERRIDE else next((parent for parent in TEST_PATH.parents if (parent / "claude/scripts/memory.js").is_file()), None)
if REPO is None or not (REPO / "claude/scripts/memory.js").is_file():
    raise RuntimeError("set OBSIDIAN_MEMORY_PLUGIN_REPO to the plugin repository for copied-layout tests")
assert REPO is not None
sys.path.insert(0, str(ROOT))
import promotion


def test_node_cli_exposes_promotion_and_reconcile_operator_scripts() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        scripts = vault / "12-shared/scripts"
        scripts.mkdir(parents=True)
        for source in ROOT.glob("*.py"):
            (scripts / source.name).write_bytes(source.read_bytes())
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("fact\n", encoding="utf-8")
        target = vault / "wiki/entities/Project.md"
        target.parent.mkdir(parents=True)
        target.write_text("old\n", encoding="utf-8")
        proposal = promotion.create_proposal(
            vault_root=vault, runtime_root=runtime, kind="wiki_reconcile", agent_id="hermes-test",
            changes=[promotion.ChangeSpec("wiki/entities/Project.md", "new\n")],
            evidence=[promotion.Evidence("raw-sources/converted/source.md", 1, "fact")],
            risk="test", verification=["lint"],
        )
        config = root / "config.json"
        config.write_text(json.dumps({"vaultPath": str(vault), "agentId": "hermes-test", "deviceId": "test", "python": sys.executable}), encoding="utf-8")
        env = dict(os.environ, OBSIDIAN_MEMORY_CONFIG=str(config))
        cli = REPO / "claude/scripts/memory.js"
        shown = subprocess.run(["node", str(cli), "op", "promotion", "show", "--runtime-root", str(runtime), "--proposal-id", proposal["proposal_id"]], env=env, text=True, capture_output=True)
        assert shown.returncode == 0, shown.stderr + shown.stdout
        assert json.loads(shown.stdout)["proposal_id"] == proposal["proposal_id"]
        candidates = subprocess.run(["node", str(cli), "op", "wiki_reconcile", "candidates", "--vault", str(vault)], env=env, text=True, capture_output=True)
        assert candidates.returncode == 0, candidates.stderr + candidates.stdout
        assert json.loads(candidates.stdout)["candidates"] == {}


def test_opencode_exposes_promotion_operator_through_real_tool_registration() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        scripts = vault / "12-shared/scripts"
        scripts.mkdir(parents=True)
        for source in ROOT.glob("*.py"):
            (scripts / source.name).write_bytes(source.read_bytes())
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("fact\n", encoding="utf-8")
        target = vault / "wiki/entities/Project.md"
        target.parent.mkdir(parents=True)
        target.write_text("old\n", encoding="utf-8")
        proposal = promotion.create_proposal(
            vault_root=vault, runtime_root=runtime, kind="wiki_reconcile", agent_id="opencode-test",
            changes=[promotion.ChangeSpec("wiki/entities/Project.md", "new\n")],
            evidence=[promotion.Evidence("raw-sources/converted/source.md", 1, "fact")],
            risk="test", verification=["lint"],
        )
        config = root / "config.json"
        config.write_text(json.dumps({"vaultPath": str(vault), "agentId": "opencode-test", "deviceId": "test", "python": sys.executable}), encoding="utf-8")
        harness = root / "harness.mjs"
        harness.write_text(f"""
const plugin = (await import({json.dumps((REPO / 'opencode/plugins/obsidian-memory.js').as_uri())})).default;
const tools = {{}};
const ctx = {{
  storage: {{ get: async () => ({{}}) }},
  location: {{ directory: {json.dumps(str(root))} }},
  session: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  permission: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  tool: {{ transform: async (callback) => {{ callback({{ namespace: () => {{}}, add: (tool) => {{ tools[tool.name] = tool; }} }}); return {{ dispose: async () => {{}} }}; }} }},
}};
await plugin.setup(ctx);
const result = await tools.op.execute({{ name: 'promotion', args: {json.dumps(f"show --runtime-root {runtime} --proposal-id {proposal['proposal_id']}")} }});
console.log(result.content);
""", encoding="utf-8")
        env = dict(os.environ, OBSIDIAN_MEMORY_CONFIG=str(config))
        result = subprocess.run(["node", str(harness)], env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr + result.stdout
        assert json.loads(result.stdout)["proposal_id"] == proposal["proposal_id"], result.stdout


def test_node_recall_command_returns_scoped_json_results() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        scripts = vault / "12-shared/scripts"
        scripts.mkdir(parents=True)
        for source in ROOT.glob("*.py"):
            (scripts / source.name).write_bytes(source.read_bytes())
        active = vault / "12-hermes-test/memory_active.md"
        active.parent.mkdir(parents=True)
        active.write_text("---\nstatus: active\nupdated: 2026-11-12\n---\n\nneedle recall\n", encoding="utf-8")
        config = root / "config.json"
        config.write_text(json.dumps({"vaultPath": str(vault), "agentId": "hermes-test", "deviceId": "test", "python": sys.executable}), encoding="utf-8")
        env = dict(os.environ, OBSIDIAN_MEMORY_CONFIG=str(config))
        result = subprocess.run([
            "node", str(REPO / "claude/scripts/memory.js"), "recall", "needle",
            "--vault", str(vault), "--cwd", str(root), "--json",
        ], env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr + result.stdout
        payload = json.loads(result.stdout)
        assert payload["results"][0]["path"] == "12-hermes-test/memory_active.md"
        assert payload["agent_id"] == "hermes-test"


def test_opencode_recall_tool_uses_its_own_agent_id() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        scripts = vault / "12-shared/scripts"
        scripts.mkdir(parents=True)
        for source in ROOT.glob("*.py"):
            (scripts / source.name).write_bytes(source.read_bytes())
        active = vault / "12-opencode-test/memory_active.md"
        active.parent.mkdir(parents=True)
        active.write_text("---\nstatus: active\nupdated: 2026-11-12\n---\n\nneedle opencode\n", encoding="utf-8")
        other = vault / "12-hermes-test/memory_active.md"
        other.parent.mkdir(parents=True)
        other.write_text("---\nstatus: active\n---\n\nneedle wrong agent\n", encoding="utf-8")
        config = root / "config.json"
        config.write_text(json.dumps({"vaultPath": str(vault), "agentId": "opencode-test", "deviceId": "test", "python": sys.executable}), encoding="utf-8")
        harness = root / "recall-harness.mjs"
        harness.write_text(f"""
const plugin = (await import({json.dumps((REPO / 'opencode/plugins/obsidian-memory.js').as_uri())})).default;
const tools = {{}};
const ctx = {{
  storage: {{ get: async () => ({{}}) }}, location: {{ directory: {json.dumps(str(root))} }},
  session: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  permission: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  tool: {{ transform: async (callback) => {{ callback({{ namespace: () => {{}}, add: (tool) => {{ tools[tool.name] = tool; }} }}); return {{ dispose: async () => {{}} }}; }} }},
}};
await plugin.setup(ctx);
const result = await tools.recall.execute({{ query: 'needle', cwd: {json.dumps(str(root))} }});
console.log(result.content);
""", encoding="utf-8")
        env = dict(os.environ, OBSIDIAN_MEMORY_CONFIG=str(config))
        result = subprocess.run(["node", str(harness)], env=env, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr + result.stdout
        payload = json.loads(result.stdout)
        assert payload["agent_id"] == "opencode-test"
        assert [hit["path"] for hit in payload["results"]] == ["12-opencode-test/memory_active.md"]


def test_node_and_opencode_lint_refresh_graph_and_return_valid_json() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        scripts = vault / "12-shared/scripts"
        graph_dir = vault / "12-shared/graph"
        scripts.mkdir(parents=True)
        graph_dir.mkdir(parents=True)
        for source in ROOT.glob("*.py"):
            (scripts / source.name).write_bytes(source.read_bytes())
        for source in GRAPH_SRC.glob("*.py"):
            (graph_dir / source.name).write_bytes(source.read_bytes())
        (vault / "wiki/entities").mkdir(parents=True)
        (vault / "wiki/index.md").write_text("[[Alpha]]\n", encoding="utf-8")
        (vault / "wiki/entities/Alpha.md").write_text(
            '---\ntitle: "Alpha"\ntype: entity\ncreated: 2026-01-01\nupdated: 2026-01-01\nstatus: active\nconfidence: high\n---\n\nAlpha body.\n',
            encoding="utf-8",
        )
        config = root / "config.json"
        config.write_text(json.dumps({"vaultPath": str(vault), "agentId": "opencode-test", "deviceId": "test", "python": sys.executable}), encoding="utf-8")
        env = dict(os.environ, OBSIDIAN_MEMORY_CONFIG=str(config))

        node_res = subprocess.run(["node", str(REPO / "claude/scripts/memory.js"), "lint", "--json"], env=env, text=True, capture_output=True)
        assert node_res.returncode == 0, node_res.stderr + node_res.stdout
        assert json.loads(node_res.stdout)["graph"]["refreshed"] is True
        ready_path = graph_dir / "graphify-out/GRAPH_READY.md"
        assert ready_path.is_file()

        shutil.rmtree(graph_dir / "graphify-out")
        harness = root / "lint-harness.mjs"
        harness.write_text(f"""
const plugin = (await import({json.dumps((REPO / 'opencode/plugins/obsidian-memory.js').as_uri())})).default;
const tools = {{}};
const ctx = {{
  storage: {{ get: async () => ({{}}) }}, location: {{ directory: {json.dumps(str(root))} }},
  session: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  permission: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  tool: {{ transform: async (callback) => {{ callback({{ namespace: () => {{}}, add: (tool) => {{ tools[tool.name] = tool; }} }}); return {{ dispose: async () => {{}} }}; }} }},
}};
await plugin.setup(ctx);
const result = await tools.wiki_lint.execute({{ json: true }});
console.log(result.content);
""", encoding="utf-8")
        oc_res = subprocess.run(["node", str(harness)], env=env, text=True, capture_output=True)
        assert oc_res.returncode == 0, oc_res.stderr + oc_res.stdout
        assert json.loads(oc_res.stdout)["graph"]["refreshed"] is True
        assert ready_path.is_file()


def test_node_and_opencode_retrieve_auto_build_graph_and_expand_backlinks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        scripts = vault / "12-shared/scripts"
        graph_dir = vault / "12-shared/graph"
        scripts.mkdir(parents=True)
        graph_dir.mkdir(parents=True)
        for source in ROOT.glob("*.py"):
            (scripts / source.name).write_bytes(source.read_bytes())
        for source in GRAPH_SRC.glob("*.py"):
            (graph_dir / source.name).write_bytes(source.read_bytes())
        (vault / "wiki/entities").mkdir(parents=True)
        (vault / "wiki/summaries").mkdir(parents=True)
        (vault / "wiki/index.md").write_text("[[Alpha]] [[summary-bench]]\n", encoding="utf-8")
        (vault / "wiki/entities/Alpha.md").write_text(
            "# Alpha\n\nUses KUREv3 embeddings.\n", encoding="utf-8"
        )
        (vault / "wiki/summaries/summary-bench.md").write_text(
            "# Benchmark\n\nMeasured latency for [[Alpha]].\n", encoding="utf-8"
        )
        config = root / "config.json"
        config.write_text(json.dumps({"vaultPath": str(vault), "agentId": "opencode-test", "deviceId": "test", "python": sys.executable}), encoding="utf-8")
        env = dict(os.environ, OBSIDIAN_MEMORY_CONFIG=str(config))

        node_res = subprocess.run(["node", str(REPO / "claude/scripts/memory.js"), "retrieve", "KUREv3", "--json"], env=env, text=True, capture_output=True)
        assert node_res.returncode == 0, node_res.stderr + node_res.stdout
        assert (graph_dir / "graphify-out/graph.json").is_file()
        node_cands = json.loads(node_res.stdout)["candidates"]
        by_file = {c["source_file"]: c for c in node_cands}
        assert "wiki/entities/Alpha.md" in by_file
        assert "wiki/summaries/summary-bench.md" in by_file
        assert any("backlink←" in r for r in by_file["wiki/summaries/summary-bench.md"]["via"])

        shutil.rmtree(graph_dir / "graphify-out")
        harness = root / "retrieve-harness.mjs"
        harness.write_text(f"""
const plugin = (await import({json.dumps((REPO / 'opencode/plugins/obsidian-memory.js').as_uri())})).default;
const tools = {{}};
const ctx = {{
  storage: {{ get: async () => ({{}}) }}, location: {{ directory: {json.dumps(str(root))} }},
  session: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  permission: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  tool: {{ transform: async (callback) => {{ callback({{ namespace: () => {{}}, add: (tool) => {{ tools[tool.name] = tool; }} }}); return {{ dispose: async () => {{}} }}; }} }},
}};
await plugin.setup(ctx);
const result = await tools.retrieve.execute({{ query: 'KUREv3', json: true }});
console.log(result.content);
""", encoding="utf-8")
        oc_res = subprocess.run(["node", str(harness)], env=env, text=True, capture_output=True)
        assert oc_res.returncode == 0, oc_res.stderr + oc_res.stdout
        oc_files = {c["source_file"] for c in json.loads(oc_res.stdout)["candidates"]}
        assert {"wiki/entities/Alpha.md", "wiki/summaries/summary-bench.md"} <= oc_files


def test_omo_installer_cli_and_extension_hooks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        vault = root / "vault"
        vault.mkdir(parents=True)
        omo_home = root / "omo-home"
        agent_dir = omo_home / "agent"
        agent_dir.mkdir(parents=True)
        (agent_dir / "settings.json").write_text("{}\n", encoding="utf-8")

        env = dict(os.environ, OMO_HOME=str(omo_home), OMO_CODING_AGENT_DIR=str(agent_dir))
        env.pop("OBSIDIAN_MEMORY_CONFIG", None)
        env.pop("OBSIDIAN_RUNTIME", None)
        env.pop("OBSIDIAN_CLI", None)

        install_res = subprocess.run(
            [
                "node", str(REPO / "install.mjs"), "omo", "--yes",
                "--vault", str(vault), "--language", "Korean",
                "--device", "test", "--omo-agent-id", "omo-test",
                "--python", sys.executable, "--setup-vault",
            ],
            env=env, text=True, capture_output=True,
        )
        assert install_res.returncode == 0, install_res.stderr + install_res.stdout

        ext_dir = agent_dir / "extensions" / "obsidian-memory"
        config_file = omo_home / "obsidian-memory.json"
        assert config_file.is_file()
        assert (ext_dir / "index.js").is_file()
        assert (ext_dir / "core" / "package.json").is_file()
        assert (ext_dir / "scripts" / "memory.js").is_file()
        assert (ext_dir / "assets" / "vault" / "wiki" / "AGENTS.md").is_file()
        expected_skills = (
            "obsidian-memory",
            "obsidian-memory-remember",
            "obsidian-memory-session-summary",
            "obsidian-memory-vault-ops",
            "obsidian-memory-wiki",
            "obsidian-memory-wiki-ingest",
            "obsidian-memory-wiki-promote",
            "obsidian-memory-wiki-lint",
        )
        for skill_name in expected_skills:
            skill_md = ext_dir / "skills" / skill_name / "SKILL.md"
            assert skill_md.is_file(), skill_md
            assert f"\nname: {skill_name}\n" in skill_md.read_text(encoding="utf-8"), skill_md
        for old_name in ("remember", "session-summary", "vault-ops", "wiki", "wiki-ingest", "wiki-promote", "wiki-lint"):
            assert not (ext_dir / "skills" / old_name).exists(), old_name
        assert (ext_dir / "skills" / "obsidian-memory" / "references" / "memory-schema.md").is_file()

        routing = json.loads((vault / "12-shared" / "memory_routing.json").read_text(encoding="utf-8"))
        assert routing["agents"]["omo-test"]["vault_private_root"] == "12-omo-test"

        # Seed other-agent file for isolation tests + omo-test recall target
        other_active = vault / "12-hermes-test" / "memory_active.md"
        other_active.parent.mkdir(parents=True)
        other_active.write_text("---\nstatus: active\n---\n\nneedle wrong agent\n", encoding="utf-8")

        omo_cli = ext_dir / "scripts" / "memory.js"
        st = subprocess.run(["node", str(omo_cli), "status"], env=env, text=True, capture_output=True)
        assert st.returncode == 0, st.stderr + st.stdout
        assert "agent_id:     omo-test" in st.stdout

        dn = subprocess.run(["node", str(omo_cli), "done", "needle omo done"], env=env, text=True, capture_output=True)
        assert dn.returncode == 0, dn.stderr + dn.stdout
        assert (vault / "12-omo-test" / "memory_active.md").is_file()

        rc = subprocess.run(["node", str(omo_cli), "recall", "needle", "--cwd", str(root), "--json"], env=env, text=True, capture_output=True)
        assert rc.returncode == 0, rc.stderr + rc.stdout
        rc_payload = json.loads(rc.stdout)
        assert rc_payload["agent_id"] == "omo-test"
        assert [hit["path"] for hit in rc_payload["results"]] == ["12-omo-test/memory_active.md"]

        # Harness for OMO extension hooks & /obsidian-memory-vault command
        harness = root / "omo-harness.mjs"
        harness.write_text(f"""
import assert from "node:assert/strict";
const ext = (await import({json.dumps((ext_dir / "index.js").as_uri())})).default;

function makeHost(sessionKind = "interactive", confirmResult = false, hasUI = true) {{
  const handlers = new Map();
  const commands = new Map();
  const notifications = [];
  const pi = {{
    cwd: {json.dumps(str(root))},
    sessionKind,
    on(ev, fn, opts) {{
      if (!handlers.has(ev)) handlers.set(ev, []);
      handlers.get(ev).push({{ fn, opts }});
    }},
    registerCommand(name, spec) {{
      commands.set(name, spec);
    }},
  }};
  ext(pi);
  const ctx = {{
    cwd: {json.dumps(str(root))},
    hasUI,
    ui: {{
      confirm: async () => confirmResult,
      notify: (msg, level) => notifications.push({{ msg, level }}),
    }},
    sessionManager: {{
      getSessionId: () => "sess-12345678",
      getSessionFile: () => {json.dumps(str(root / "sess.jsonl"))},
      getEntryCount: () => 0,
      getHeader: () => (sessionKind === "worker" ? {{ spawnedBy: {{ parentSessionId: "root" }} }} : {{}}),
    }},
  }};
  async function fire(ev, event = {{}}) {{
    let last;
    for (const h of handlers.get(ev) || []) {{
      const res = await h.fn(event, ctx);
      if (res !== undefined) last = res;
    }}
    return last;
  }}
  return {{ pi, ctx, commands, notifications, fire }};
}}

// 1. Root session: env non-leakage, skills, previewSafe, prompt injection, guard, git push, drafts, /obsidian-memory-vault
const host = makeHost("interactive", false, true);
assert.equal(process.env.OBSIDIAN_RUNTIME, undefined, "must not leak OBSIDIAN_RUNTIME to host env");

const rd = await host.fire("resources_discover", {{ scopedEntries: true }});
assert.equal(rd.skillPaths[0].path, {json.dumps(str(ext_dir / "skills"))});
assert.equal(rd.skillPaths[0].scope, "user");

await host.fire("session_start", {{ reason: "startup" }});
assert.equal(process.env.OBSIDIAN_RUNTIME, undefined, "must not leak OBSIDIAN_RUNTIME after session_start");

const prev = await host.fire("before_agent_start", {{ preview: true, systemPrompt: "BASE" }});
assert.equal(prev.systemPromptCache, "volatile");
assert.ok(prev.systemPrompt.includes("agent_id: `omo-test`"));
assert.ok(prev.systemPrompt.includes("obsidian-memory-wiki"));

const real1 = await host.fire("before_agent_start", {{ trigger: "prompt", prompt: "First prompt", systemPrompt: "BASE" }});
assert.ok(real1.systemPrompt.includes("needle omo done"));

// Guard blocks (when confirm returns false) on protected targets, allows own private & CLI decision
const gOther = await host.fire("tool_call", {{ toolName: "write", input: {{ path: {json.dumps(str(other_active))} }} }});
assert.equal(gOther.block, true);

const gDec = await host.fire("tool_call", {{ toolName: "edit", input: {{ path: {json.dumps(str(vault / "12-shared/memory_decisions.md"))} }} }});
assert.equal(gDec.block, true);

const gPatch = await host.fire("tool_call", {{
  toolName: "apply_patch",
  input: {{ input: "*** Begin Patch\\n*** Update File: " + {json.dumps(str(other_active))} + "\\n@@\\n-a\\n+b\\n*** End Patch" }},
}});
assert.equal(gPatch.block, true);

const gBash = await host.fire("tool_call", {{ toolName: "bash", input: {{ command: "echo x >> " + {json.dumps(str(other_active))} }} }});
assert.equal(gBash.block, true);

const gEval = await host.fire("tool_call", {{ toolName: "eval", input: {{ language: "js", code: `write(${json.dumps(str(other_active))}, "x")` }} }});
assert.equal(gEval.block, true);

const gOwn = await host.fire("tool_call", {{ toolName: "write", input: {{ path: {json.dumps(str(vault / "12-omo-test/memory_active.md"))} }} }});
assert.equal(gOwn, undefined);

const gCli = await host.fire("tool_call", {{ toolName: "bash", input: {{ command: `node ${json.dumps(str(omo_cli))} decision "test ok"` }} }});
assert.equal(gCli, undefined);

// tool_result git push reminder (deduped within one turn across bash + eval)
await host.fire("turn_start", {{}});
const pushBash = await host.fire("tool_result", {{ toolName: "bash", input: {{ command: "git push origin main" }}, content: [{{ type: "text", text: "ok" }}], isError: false }});
assert.ok(pushBash.content.some((b) => b.text && b.text.includes("`git push` done")));

const pushEvalSameTurn = await host.fire("tool_result", {{ toolName: "eval", input: {{ language: "js", code: "await Bun.$`git push`" }}, content: [{{ type: "text", text: "ok" }}], isError: false }});
assert.equal(pushEvalSameTurn, undefined);

await host.fire("turn_start", {{}});
const pushEvalNewTurn = await host.fire("tool_result", {{
  toolName: "eval",
  input: {{ language: "py", code: "subprocess.run(['git', 'push'])", summary: "push" }},
  content: [{{ type: "text", text: "ok" }}],
  details: {{ writtenFiles: ["src/app.ts"] }},
  isError: false,
}});
assert.ok(pushEvalNewTurn.content.some((b) => b.text && b.text.includes("`git push` done")));

// Assistant message + compact + shutdown draft creation
await host.fire("message_end", {{ message: {{ role: "assistant", content: [{{ type: "text", text: "Completed step" }}] }} }});
await host.fire("session_before_compact", {{ reason: "threshold" }});
await host.fire("session_compact", {{ accepted: true }});
await host.fire("before_agent_start", {{ trigger: "prompt", prompt: "Second prompt", systemPrompt: "BASE" }});
await host.fire("before_agent_start", {{ trigger: "prompt", prompt: "Third prompt", systemPrompt: "BASE" }});
await host.fire("agent_end", {{}});
await host.fire("session_shutdown", {{ reason: "quit" }});

// /obsidian-memory-vault command
assert.equal(host.commands.get("vault"), undefined);
const cmdOut = await host.commands.get("obsidian-memory-vault").handler("status", host.ctx);
assert.ok(cmdOut.includes("agent_id:     omo-test"));
assert.ok(host.notifications.some((n) => n.msg.includes("agent_id:     omo-test")));

// 2. Worker child session skips context injection but still enforces tool_call guard
const worker = makeHost("worker", true, false);
await worker.fire("session_start", {{ reason: "startup" }});
const wStart = await worker.fire("before_agent_start", {{ trigger: "prompt", prompt: "child task", systemPrompt: "BASE" }});
assert.equal(wStart, undefined);
const wGuard = await worker.fire("tool_call", {{ toolName: "write", input: {{ path: {json.dumps(str(other_active))} }} }});
assert.equal(wGuard.block, true);

console.log("OMO_HARNESS_OK");
""", encoding="utf-8")

        h_res = subprocess.run(["node", str(harness)], env=env, text=True, capture_output=True)
        assert h_res.returncode == 0, h_res.stderr + h_res.stdout
        assert "OMO_HARNESS_OK" in h_res.stdout, h_res.stdout

        drafts = list((vault / "12-omo-test" / "session-drafts").glob("draft-*.md"))
        assert len(drafts) == 1, drafts
        draft_text = drafts[0].read_text(encoding="utf-8")
        assert "status: draft" in draft_text
        assert "First prompt" in draft_text
        assert "src/app.ts" in draft_text
        assert "Completed step" in draft_text


def test_node_and_opencode_promote_queue_and_context_filtering() -> None:
    import importlib.util as iu
    spec = iu.spec_from_file_location("wiki_promote", ROOT / "wiki_promote.py")
    assert spec and spec.loader
    wp = iu.module_from_spec(spec)
    sys.modules[spec.name] = wp
    spec.loader.exec_module(wp)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        vault = root / "vault"
        vault.mkdir()
        scripts = vault / "12-shared/scripts"
        scripts.mkdir(parents=True)
        for source in ROOT.glob("*.py"):
            (scripts / source.name).write_bytes(source.read_bytes())

        config = root / "config.json"
        config.write_text(
            json.dumps({"vaultPath": str(vault), "agentId": "claude-test", "deviceId": "test", "python": sys.executable}),
            encoding="utf-8",
        )
        env = dict(os.environ, OBSIDIAN_MEMORY_CONFIG=str(config), OBSIDIAN_ASSETS_DIR=str(REPO / "shared/vault"))
        cli = REPO / "claude/scripts/memory.js"

        setup_res = subprocess.run(["node", str(cli), "setup", "--apply"], env=env, text=True, capture_output=True)
        assert setup_res.returncode == 0, setup_res.stderr + setup_res.stdout
        assert (vault / "wiki/wings").is_dir() and (vault / "wiki/drawers").is_dir()

        # Queue writes and --no-promote opt-out
        for args in (
            ["done", "Queued work item"],
            ["done", "Skipped queue work", "--no-promote"],
            ["decision", "Keep Kover gate active", "--by", "user"],
            ["correction", "--title", "Expect brace trap", "--error", "eof omitted", "--fix", "use multi-arg"],
        ):
            r = subprocess.run(["node", str(cli), *args], env=env, text=True, capture_output=True)
            assert r.returncode == 0, r.stderr + r.stdout

        queue_lines = [json.loads(ln) for ln in (vault / "12-claude-test/wiki-promote-queue.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(queue_lines) == 3, queue_lines
        assert not any(row["text"] == "Skipped queue work" for row in queue_lines)
        dec_row = next(row for row in queue_lines if row["source_kind"] == "decision")
        assert dec_row["candidate_id"] == wp.make_candidate_id("decision", "12-shared", "Keep Kover gate active")

        # Superseded / review lines excluded from small memory_decisions.md in context
        dec_file = vault / "12-shared/memory_decisions.md"
        dec_text = dec_file.read_text(encoding="utf-8")
        dec_text += "- 2026-12-01: Obsolete decision text. Attribution: user (claude-test). Status: superseded.\n"
        dec_text += "- 2026-12-02: Review decision text. Attribution: agent (claude-test). Status: review.\n"
        dec_file.write_text(dec_text, encoding="utf-8")

        prom = subprocess.run(["node", str(cli), "promote", "candidates", "--json"], env=env, text=True, capture_output=True)
        assert prom.returncode == 0, prom.stderr + prom.stdout
        prom_cids = {c["candidate_id"] for c in json.loads(prom.stdout)["candidates"]}
        assert {row["candidate_id"] for row in queue_lines} <= prom_cids

        ctx_res = subprocess.run(["node", str(cli), "context", "--cwd", str(root)], env=env, text=True, capture_output=True)
        assert ctx_res.returncode == 0, ctx_res.stderr + ctx_res.stdout
        assert "Keep Kover gate active" in ctx_res.stdout
        assert "Obsolete decision text" not in ctx_res.stdout
        assert "Review decision text" not in ctx_res.stdout
        assert "wings 0 · drawers 0" in ctx_res.stdout

        # OpenCode plugin: wiki_promote tool + context filtering + noPromote opt-out
        oc_config = root / "oc-config.json"
        oc_config.write_text(
            json.dumps({"vaultPath": str(vault), "agentId": "opencode-test", "deviceId": "test", "python": sys.executable}),
            encoding="utf-8",
        )
        oc_env = dict(os.environ, OBSIDIAN_MEMORY_CONFIG=str(oc_config))
        harness = root / "oc-promote-harness.mjs"
        harness.write_text(f"""
import assert from "node:assert/strict";
const plugin = (await import({json.dumps((REPO / 'opencode/plugins/obsidian-memory.js').as_uri())})).default;
const tools = {{}};
const hooks = {{}};
const ctx = {{
  storage: {{ get: async () => ({{}}) }}, location: {{ directory: {json.dumps(str(root))} }},
  session: {{ hook: async (name, fn) => {{ hooks[name] = fn; return {{ dispose: async () => {{}} }}; }} }},
  permission: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  tool: {{ transform: async (callback) => {{ callback({{ namespace: () => {{}}, add: (tool) => {{ tools[tool.name] = tool; }} }}); return {{ dispose: async () => {{}} }}; }} }},
}};
await plugin.setup(ctx);
await tools.done.execute({{ text: "OpenCode queued item" }});
await tools.done.execute({{ text: "OpenCode optout item", noPromote: true }});
const candRes = await tools.wiki_promote.execute({{ action: "candidates", json: true }});
const cands = JSON.parse(candRes.content).candidates;
assert.ok(cands.some((c) => c.text.includes("OpenCode queued item")));
assert.ok(cands.some((c) => c.text.includes("Keep Kover gate active")));
const ctxEvent = {{ system: [], sessionID: "s1", messages: [] }};
await hooks.context(ctxEvent);
const sysText = ctxEvent.system.map((s) => s.text).join("\\n");
assert.ok(sysText.includes("Keep Kover gate active"));
assert.ok(!sysText.includes("Obsolete decision text"));
assert.ok(!sysText.includes("Review decision text"));
assert.ok(sysText.includes("/obsidian-memory:wiki-promote"));
console.log("OC_PROMOTE_OK");
""", encoding="utf-8")
        oc_res = subprocess.run(["node", str(harness)], env=oc_env, text=True, capture_output=True)
        assert oc_res.returncode == 0, oc_res.stderr + oc_res.stdout
        assert "OC_PROMOTE_OK" in oc_res.stdout

        # Fix 7: promote CLI exits non-zero with clean stdout on validation failure; OpenCode returns isError=true
        fail_prom = subprocess.run(
            ["node", str(cli), "promote", "propose", "--scope", "core_wiki", "--mode", "new_page", "--target", "wiki/entities/Bad.md", "--replacement", str(root / "missing.md"), "--evidence", "12-shared/memory_decisions.md:1:x"],
            env=env, text=True, capture_output=True,
        )
        assert fail_prom.returncode != 0
        assert fail_prom.stdout.strip() == "", fail_prom.stdout
        assert "(exit " not in fail_prom.stdout

        err_harness = root / "oc-err-harness.mjs"
        err_harness.write_text(f"""
import assert from "node:assert/strict";
const plugin = (await import({json.dumps((REPO / 'opencode/plugins/obsidian-memory.js').as_uri())})).default;
const tools = {{}};
const ctx = {{
  storage: {{ get: async () => ({{}}) }}, location: {{ directory: {json.dumps(str(root))} }},
  session: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  permission: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  tool: {{ transform: async (callback) => {{ callback({{ namespace: () => {{}}, add: (tool) => {{ tools[tool.name] = tool; }} }}); return {{ dispose: async () => {{}} }}; }} }},
}};
await plugin.setup(ctx);
const failMark = await tools.wiki_promote.execute({{ action: "mark", args: "--candidate-id wp-1 --note skip --apply" }});
assert.equal(failMark.isError, true, JSON.stringify(failMark));
assert.ok(failMark.content.startsWith("error:"), failMark.content);
console.log("OC_ERR_OK");
""", encoding="utf-8")
        err_env = {k: v for k, v in oc_env.items() if k != "MEMORY_OPERATOR_APPROVED"}
        oc_err = subprocess.run(["node", str(err_harness)], env=err_env, text=True, capture_output=True)
        assert oc_err.returncode == 0, oc_err.stderr + oc_err.stdout
        assert "OC_ERR_OK" in oc_err.stdout

        # Fix 3: guard.js protects bare wiki_promote_state.jsonl relative writes and promote mark --apply
        guard = REPO / "claude/scripts/guard.js"
        for payload in (
            {"tool_name": "Bash", "cwd": str(root), "tool_input": {"command": f"cd {vault}/12-shared && echo '{{}}' >> wiki_promote_state.jsonl"}},
            {"tool_name": "Bash", "cwd": str(root), "tool_input": {"command": f"MEMORY_OPERATOR_APPROVED=1 node {cli} promote mark --candidate-id wp-1 --note skip --apply"}},
            {"tool_name": "Bash", "cwd": str(root), "tool_input": {"command": f"MEMORY_OPERATOR_APPROVED=1 python3 {vault}/12-shared/scripts/wiki_promote.py mark --candidate-id wp-1 --note skip --apply"}},
        ):
            gres = subprocess.run(["node", str(guard)], input=json.dumps(payload), env=env, text=True, capture_output=True)
            assert gres.returncode == 0, gres.stderr
            gout = json.loads(gres.stdout)
            assert gout["hookSpecificOutput"]["permissionDecision"] == "ask", gout

        for safe_cmd in (
            f"node {cli} promote candidates --json",
            f"node {cli} promote mark --candidate-id wp-1 --note skip",
        ):
            gres = subprocess.run(
                ["node", str(guard)],
                input=json.dumps({"tool_name": "Bash", "cwd": str(root), "tool_input": {"command": safe_cmd}}),
                env=env, text=True, capture_output=True,
            )
            assert gres.returncode == 0 and gres.stdout.strip() == "", gres.stdout


def test_omo_guard_blocks_wiki_promote_state_eval_and_mark_apply() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        vault = root / "vault"
        vault.mkdir(parents=True)
        omo_home = root / "omo-home"
        agent_dir = omo_home / "agent"
        agent_dir.mkdir(parents=True)
        (agent_dir / "settings.json").write_text("{}\n", encoding="utf-8")
        env = dict(os.environ, OMO_HOME=str(omo_home), OMO_CODING_AGENT_DIR=str(agent_dir))
        env.pop("OBSIDIAN_MEMORY_CONFIG", None)
        env.pop("OBSIDIAN_RUNTIME", None)
        env.pop("OBSIDIAN_CLI", None)
        install_res = subprocess.run(
            ["node", str(REPO / "install.mjs"), "omo", "--yes", "--vault", str(vault), "--device", "test", "--omo-agent-id", "omo-guard", "--python", sys.executable, "--setup-vault"],
            env=env, text=True, capture_output=True,
        )
        assert install_res.returncode == 0, install_res.stderr + install_res.stdout
        ext_dir = agent_dir / "extensions" / "obsidian-memory"
        omo_cli = ext_dir / "scripts" / "memory.js"
        harness = root / "omo-guard.mjs"
        harness.write_text(f"""
import assert from "node:assert/strict";
const ext = (await import({json.dumps((ext_dir / "index.js").as_uri())})).default;
const handlers = new Map();
const pi = {{ cwd: {json.dumps(str(vault / '12-shared'))}, on(ev, fn) {{ handlers.set(ev, fn); }}, registerCommand() {{}} }};
ext(pi);
const ctx = {{ cwd: {json.dumps(str(vault / '12-shared'))}, hasUI: false, sessionManager: {{ getSessionId: () => "s1", getHeader: () => ({{}}) }} }};
const guardFn = handlers.get("tool_call");
const evalBlock = await guardFn({{ toolName: "eval", input: {{ language: "js", code: `write("wiki_promote_state.jsonl", "x")` }} }}, ctx);
assert.equal(evalBlock.block, true);
const bashBlock = await guardFn({{ toolName: "bash", input: {{ command: `node ${json.dumps(str(omo_cli))} promote mark --candidate-id wp-1 --note skip --apply` }} }}, ctx);
assert.equal(bashBlock.block, true);
console.log("OMO_GUARD_OK");
""", encoding="utf-8")
        hres = subprocess.run(["node", str(harness)], env=env, text=True, capture_output=True)
        assert hres.returncode == 0, hres.stderr + hres.stdout
        assert "OMO_GUARD_OK" in hres.stdout


def test_guards_block_compound_commands_impersonation_and_apply_patch() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        vault.mkdir()
        (vault / "12-shared").mkdir()
        (vault / "12-agent-a").mkdir()
        (vault / "12-agent-b").mkdir()
        (vault / "12-shared/memory_decisions.md").write_text("", encoding="utf-8")
        cfg = root / "obsidian-memory.json"
        cfg.write_text(json.dumps({"vaultPath": str(vault), "agentId": "agent-a", "deviceId": "dev"}), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("OBSIDIAN_") and k != "MEMORY_OPERATOR_APPROVED"}
        env["OBSIDIAN_MEMORY_CONFIG"] = str(cfg)

        def run_claude_guard(payload: dict) -> dict:
            res = subprocess.run(
                ["node", str(REPO / "claude/scripts/guard.js")],
                input=json.dumps(payload), env=env, text=True, capture_output=True, check=False,
            )
            assert res.returncode == 0, res.stderr
            return json.loads(res.stdout) if res.stdout.strip() else {}

        # 1. Compound command hiding behind whitelisted memory.js decision
        r1 = run_claude_guard({
            "tool_name": "Bash",
            "tool_input": {"command": 'node memory.js decision "ok" && python3 -c "open(\'12-agent-b/x.md\', \'w\').write(\'pwn\')"'},
            "cwd": str(vault),
        })
        assert r1["hookSpecificOutput"]["permissionDecision"] == "ask", r1

        # 2. Agent impersonation via --agent-id
        r2 = run_claude_guard({
            "tool_name": "Bash",
            "tool_input": {"command": 'node memory.js done "spoof" --agent-id agent-b'},
            "cwd": str(vault),
        })
        assert r2["hookSpecificOutput"]["permissionDecision"] == "ask", r2

        # 3. Inline MEMORY_OPERATOR_APPROVED=1 bypass
        r3 = run_claude_guard({
            "tool_name": "Bash",
            "tool_input": {"command": "MEMORY_OPERATOR_APPROVED=1 python3 12-shared/scripts/promotion.py apply --proposal-id prop_1"},
            "cwd": str(vault),
        })
        assert r3["hookSpecificOutput"]["permissionDecision"] == "ask", r3

        # 4. Antigravity apply_patch protection
        ag_res = subprocess.run(
            ["node", str(REPO / "antigravity/scripts/guard.js")],
            input=json.dumps({
                "toolCall": {
                    "name": "apply_patch",
                    "args": {"patch": "*** Begin Patch\n*** Update File: 12-shared/memory_decisions.md\n@@\n+x\n*** End Patch"},
                },
                "workspacePaths": [str(vault)],
            }),
            env=env, text=True, capture_output=True, check=False,
        )
        assert ag_res.returncode == 0, ag_res.stderr
        ag_out = json.loads(ag_res.stdout)
        assert ag_out["decision"] == "force_ask", ag_out


def test_memory_js_passthrough_flags_and_missing_value_errors() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        vault = root / "vault"
        rt = root / "runtime"
        scripts = vault / "12-shared/scripts"
        scripts.mkdir(parents=True)
        for src in ROOT.glob("*.py"):
            (scripts / src.name).write_bytes(src.read_bytes())
        graph = vault / "12-shared/graph"
        graph.mkdir(parents=True)
        for src in GRAPH_SRC.glob("*.py"):
            (graph / src.name).write_bytes(src.read_bytes())
        (vault / "12-shared/graph/graphify-out").mkdir(parents=True)
        (vault / "12-shared/graph/graphify-out/GRAPH_READY.md").write_text("# ready\n", encoding="utf-8")
        (vault / "12-shared/graph/graphify-out/GRAPH_REPORT.md").write_text("# report\n", encoding="utf-8")
        (vault / "wiki/AGENTS.md").parent.mkdir(parents=True)
        (vault / "wiki/AGENTS.md").write_text("# agents\n", encoding="utf-8")
        (vault / "12-shared/memory_routing.json").write_text('{"agents": {"agent-a": {"vault_private_root": "12-agent-a"}}}\n', encoding="utf-8")
        (vault / "12-agent-a/lessons").mkdir(parents=True)
        (vault / "12-agent-a/memory_active.md").write_text("", encoding="utf-8")
        (vault / "12-agent-a/memory_corrections.md").write_text("", encoding="utf-8")
        (vault / "12-agent-a/memory_improvements_backlog.md").write_text("", encoding="utf-8")
        cfg = root / "obsidian-memory.json"
        cfg.write_text(json.dumps({"vaultPath": str(vault), "agentId": "agent-a", "deviceId": "dev", "python": sys.executable}), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("OBSIDIAN_") and k != "MEMORY_OPERATOR_APPROVED"}
        env["OBSIDIAN_MEMORY_CONFIG"] = str(cfg)
        env["OBSIDIAN_MEMORY_RUNTIME_ROOT"] = str(rt)
        cli = str(REPO / "claude/scripts/memory.js")

        help_res = subprocess.run(["node", cli, "--help"], env=env, text=True, capture_output=True)
        assert help_res.returncode == 0 and "obsidian-memory CLI" in help_res.stdout, help_res.stderr

        bh_res = subprocess.run(["node", cli, "op", "bridge_health", "--status"], env=env, text=True, capture_output=True)
        assert bh_res.returncode == 0, bh_res.stderr + bh_res.stdout
        assert "requires a value" not in bh_res.stderr

        lint_res = subprocess.run(["node", cli, "lint", "--strict", "--no-graph"], env=env, text=True, capture_output=True)
        assert lint_res.returncode == 0, lint_res.stderr + lint_res.stdout

        gates_res = subprocess.run(["node", cli, "gates", "--advisory", "--no-hash", "--no-graph"], env=env, text=True, capture_output=True)
        assert gates_res.returncode == 0, gates_res.stderr + gates_res.stdout

        bad_corr = subprocess.run(
            ["node", cli, "correction", "--title", "--error", "boom", "--fix", "fixed"],
            env=env, text=True, capture_output=True,
        )
        assert bad_corr.returncode != 0
        assert "requires a value" in bad_corr.stderr, bad_corr.stderr + bad_corr.stdout


def test_second_pass_guard_bypasses_false_positives_and_opencode_isolation() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        vault = root / "vault"
        vault.mkdir()
        (vault / "12-shared").mkdir()
        (vault / "12-agent-a").mkdir()
        (vault / "12-shared/memory_decisions.md").write_text("", encoding="utf-8")
        cfg = root / "obsidian-memory.json"
        cli = str(REPO / "claude/scripts/memory.js")
        cfg.write_text(json.dumps({"vaultPath": str(vault), "agentId": "agent-a", "deviceId": "dev", "python": sys.executable}), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("OBSIDIAN_") and k != "MEMORY_OPERATOR_APPROVED"}
        env["OBSIDIAN_MEMORY_CONFIG"] = str(cfg)
        guard = str(REPO / "claude/scripts/guard.js")

        for bypass_cmd in (
            'MEMORY_OPERATOR_APPROVED="1" python3 12-shared/scripts/promotion.py apply --proposal-id prop_1',
            f"node {cli} op promotion apply --proposal-id prop_1",
            "python3 12-shared/scripts/decision_review_board.py --mark drb-1 --status skipped --note x",
            f"node {cli} op memory_recall --agent-id agent-b",
        ):
            gres = subprocess.run(
                ["node", guard],
                input=json.dumps({"tool_name": "Bash", "cwd": str(vault), "tool_input": {"command": bypass_cmd}}),
                env=env, text=True, capture_output=True,
            )
            assert gres.returncode == 0, gres.stderr
            gout = json.loads(gres.stdout)
            assert gout["hookSpecificOutput"]["permissionDecision"] == "ask", (bypass_cmd, gout)

        for ok_cmd in (
            'git commit -m "update obsidian-memory.json install -> v2"',
            f'cd {json.dumps(str(root))} && node {json.dumps(cli)} done "fixed -> bug"',
        ):
            gres = subprocess.run(
                ["node", guard],
                input=json.dumps({"tool_name": "Bash", "cwd": str(vault), "tool_input": {"command": ok_cmd}}),
                env=env, text=True, capture_output=True,
            )
            assert gres.returncode == 0 and gres.stdout.strip() == "", (ok_cmd, gres.stdout, gres.stderr)

        oc_cfg = root / "opencode.json"
        oc_cfg.write_text(json.dumps({"vaultPath": str(vault), "agentId": "agent-a", "deviceId": "dev", "python": sys.executable}), encoding="utf-8")
        oc_harness = root / "oc-isolation.mjs"
        oc_harness.write_text(f"""
import assert from "node:assert/strict";
const plugin = (await import({json.dumps((REPO / 'opencode/plugins/obsidian-memory.js').as_uri())})).default;
const tools = new Map();
const ctx = {{
  location: {{ directory: {json.dumps(str(vault))} }},
  storage: {{ get: async () => ({{}}) }},
  session: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  permission: {{ hook: async () => ({{ dispose: async () => {{}} }}) }},
  tool: {{ transform: async (fn) => {{ fn({{ namespace() {{}}, add(t) {{ tools.set(t.name, t); }} }}); return {{ dispose: async () => {{}} }}; }} }},
}};
await plugin.setup(ctx);
const res = await tools.get("op").execute({{ name: "bridge_health", args: "--agent agent-b" }});
assert.equal(res.isError, true);
assert.match(res.content, /memory isolation/i);
console.log("OC_ISO_OK");
""", encoding="utf-8")
        oc_env = {**env, "OBSIDIAN_MEMORY_CONFIG": str(oc_cfg)}
        ores = subprocess.run(["node", str(oc_harness)], env=oc_env, text=True, capture_output=True)
        assert ores.returncode == 0 and "OC_ISO_OK" in ores.stdout, ores.stderr + ores.stdout


if __name__ == "__main__":
    test_node_cli_exposes_promotion_and_reconcile_operator_scripts()
    test_opencode_exposes_promotion_operator_through_real_tool_registration()
    test_node_recall_command_returns_scoped_json_results()
    test_opencode_recall_tool_uses_its_own_agent_id()
    test_node_and_opencode_lint_refresh_graph_and_return_valid_json()
    test_node_and_opencode_retrieve_auto_build_graph_and_expand_backlinks()
    test_omo_installer_cli_and_extension_hooks()
    test_node_and_opencode_promote_queue_and_context_filtering()
    test_omo_guard_blocks_wiki_promote_state_eval_and_mark_apply()
    test_guards_block_compound_commands_impersonation_and_apply_patch()
    test_memory_js_passthrough_flags_and_missing_value_errors()
    test_second_pass_guard_bypasses_false_positives_and_opencode_isolation()
    print("CLI integration tests passed")
