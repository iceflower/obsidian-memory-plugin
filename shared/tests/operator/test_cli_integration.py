#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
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


if __name__ == "__main__":
    test_node_cli_exposes_promotion_and_reconcile_operator_scripts()
    test_opencode_exposes_promotion_operator_through_real_tool_registration()
    test_node_recall_command_returns_scoped_json_results()
    test_opencode_recall_tool_uses_its_own_agent_id()
    print("CLI integration tests passed")
