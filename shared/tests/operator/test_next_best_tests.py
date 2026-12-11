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


def load_module():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location("next_best_tests", ROOT / "next_best_tests.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_agent_private_root_isolation_and_baseline_jsonl_detection() -> None:
    nbt = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        vault.mkdir()
        write(vault / "12-shared/memory_routing.json", json.dumps({"agents": {"agent-b": {"vault_private_root": "12-custom/b"}}}))
        write(vault / "12-agent-a/lessons/case-a.md", "---\nauto_activated: true\nhuman_reviewed: false\n---\n")
        write(vault / "12-custom/b/lessons/case-b.md", "---\nauto_activated: true\nhuman_reviewed: false\n---\n")
        # Having only missed-retrievals.jsonl must NOT satisfy baseline requirement
        write(vault / "12-custom/b/retrieval-eval/missed-retrievals.jsonl", "{}\n")

        prev_agent = os.environ.get("OBSIDIAN_AGENT_ID")
        prev_priv = os.environ.get("OBSIDIAN_PRIVATE_ROOT")
        os.environ["OBSIDIAN_AGENT_ID"] = "agent-a"
        os.environ["OBSIDIAN_PRIVATE_ROOT"] = "12-agent-a"
        try:
            report = nbt.suggest(vault, "agent-b", gates_report={"gates": [], "passed": True}, runtime_root=root / "rt")
        finally:
            if prev_agent is None:
                os.environ.pop("OBSIDIAN_AGENT_ID", None)
            else:
                os.environ["OBSIDIAN_AGENT_ID"] = prev_agent
            if prev_priv is None:
                os.environ.pop("OBSIDIAN_PRIVATE_ROOT", None)
            else:
                os.environ["OBSIDIAN_PRIVATE_ROOT"] = prev_priv

        by_area = {item["area"]: item for item in report["suggestions"]}
        assert "lessons" in by_area and "case-b" in by_area["lessons"]["why"], report
        assert "case-a" not in by_area["lessons"]["why"], report
        assert "retrieval" in by_area, report

        # Adding baselines/*.jsonl satisfies baseline check
        write(vault / "12-custom/b/retrieval-eval/baselines/base.jsonl", '{"id":1}\n')
        report_after = nbt.suggest(vault, "agent-b", gates_report={"gates": [], "passed": True}, runtime_root=root / "rt")
        assert not any(item["area"] == "retrieval" for item in report_after["suggestions"]), report_after


def test_advisory_error_priority_and_cli_no_hash_and_limit() -> None:
    nbt = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        vault.mkdir()
        gates_report = {
            "passed": True,
            "gates": [
                {"gate": "bridge_health", "kind": "advisory", "status": "error", "blockers": 1, "warnings": 0, "summary": "RuntimeError: boom", "command": ""},
                {"gate": "wiki_lint", "kind": "advisory", "status": "warn", "blockers": 0, "warnings": 2, "summary": "2 findings", "command": "wiki_lint.py"},
            ],
        }
        report = nbt.suggest(vault, "agent-x", gates_report=gates_report, runtime_root=root / "rt")
        priorities = {item["area"]: item["priority"] for item in report["suggestions"]}
        assert priorities["bridge_health"] == 2
        assert priorities["wiki_lint"] == 3

        res = subprocess.run(
            [sys.executable, str(ROOT / "next_best_tests.py"), "--vault", str(vault), "--agent", "agent-x", "--no-hash", "--limit", "1", "--json"],
            capture_output=True, text=True, check=False,
        )
        assert res.returncode == 0, res.stderr
        payload = json.loads(res.stdout)
        assert len(payload["suggestions"]) == 1


if __name__ == "__main__":
    test_agent_private_root_isolation_and_baseline_jsonl_detection()
    test_advisory_error_priority_and_cli_no_hash_and_limit()
    print("next_best_tests tests passed")
