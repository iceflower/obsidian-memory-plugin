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
GRAPH_SRC = next(candidate for candidate in (ROOT.parent / "graph", TEST_PATH.parents[2] / "vault/graph") if (candidate / "extract_vault.py").is_file())


def load(name: str):
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def broken_manifest(vault: Path) -> None:
    manifest = vault / "raw-sources/provenance/raw-local-manifest.jsonl"
    manifest.parent.mkdir(parents=True)
    row = {
        "source_id": "sha256:" + "a" * 64, "sha256": "a" * 64, "source_filename": "gone.pdf",
        "local_cache_path": "raw-sources/pdfs/gone.pdf", "source_availability": "local_device",
        "archive_status": "local_verified", "converted_path": "", "wiki_summary_path": "",
    }
    manifest.write_text(json.dumps(row) + "\n", encoding="utf-8")


def test_every_gate_runs_without_error_on_an_empty_vault() -> None:
    gates = load("memory_gates")
    with tempfile.TemporaryDirectory() as tmp:
        report = gates.run_gates(Path(tmp), "agent-x", no_hash=True)
        names = [g["gate"] for g in report["gates"]]
        assert names == gates.GATES
        errors = [g for g in report["gates"] if g["status"] == "error"]
        assert not errors, errors
        assert report["passed"], [g for g in report["gates"] if g["status"] == "fail"]


def test_blocking_failure_fails_gate_and_cli_exit_code() -> None:
    gates = load("memory_gates")
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        broken_manifest(vault)
        env = {**os.environ, "OBSIDIAN_DEVICE_ID": "device"}
        report = gates.run_gates(vault, "agent-x", only=["raw_provenance"], no_hash=True)
        assert not report["passed"] and report["gates"][0]["status"] == "fail"
        cli = [sys.executable, str(ROOT / "memory_gates.py"), "--vault", str(vault), "--only", "raw_provenance", "--no-hash"]
        assert subprocess.run(cli, env=env, capture_output=True, text=True).returncode == 1
        assert subprocess.run(cli + ["--advisory"], env=env, capture_output=True, text=True).returncode == 0
        assert subprocess.run(cli[:-3] + ["--only", "nope"], env=env, capture_output=True, text=True).returncode == 2


def test_next_best_tests_ranks_blocking_failures_first() -> None:
    nbt = load("next_best_tests")
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        vault.mkdir()
        broken_manifest(vault)
        report = nbt.suggest(vault, "agent-x", runtime_root=Path(tmp) / "runtime")
        assert report["suggestions"][0]["priority"] == 1
        assert report["suggestions"][0]["area"] == "raw_provenance"
        assert any(s["area"] == "retrieval" for s in report["suggestions"])


def test_wiki_lint_gate_refreshes_graph_before_bridge_health() -> None:
    gates = load("memory_gates")
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        (vault / "wiki/entities").mkdir(parents=True)
        (vault / "wiki/index.md").write_text("[[Alpha]]\n", encoding="utf-8")
        (vault / "wiki/entities/Alpha.md").write_text(
            '---\ntitle: "Alpha"\ntype: entity\ncreated: 2026-01-01\nupdated: 2026-01-01\nstatus: active\nconfidence: high\n---\n\nAlpha body.\n',
            encoding="utf-8",
        )
        graph_dir = vault / "12-shared/graph"
        graph_dir.mkdir(parents=True)
        for src in GRAPH_SRC.glob("*.py"):
            (graph_dir / src.name).write_bytes(src.read_bytes())
        assert not (graph_dir / "graphify-out").exists()

        report = gates.run_gates(vault, "agent-x", only=["wiki_lint", "bridge_health"], no_hash=True)
        assert (graph_dir / "graphify-out/GRAPH_READY.md").is_file()
        by_gate = {g["gate"]: g for g in report["gates"]}
        assert "graph refreshed" in by_gate["wiki_lint"]["summary"]
        bridge_examples = " ".join(by_gate["bridge_health"].get("examples", []))
        assert "wiki_to_graph" not in bridge_examples


if __name__ == "__main__":
    test_every_gate_runs_without_error_on_an_empty_vault()
    test_blocking_failure_fails_gate_and_cli_exit_code()
    test_next_best_tests_ranks_blocking_failures_first()
    test_wiki_lint_gate_refreshes_graph_before_bridge_health()
    print("memory_gates tests passed")
