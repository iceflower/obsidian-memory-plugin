#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
SCRIPT = ROOT / "memory_recall.py"
SCRIPTS_DIR = SCRIPT.parent


def load_module():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("memory_recall", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_recall_returns_lexical_memory_active_hit_with_explainable_fields() -> None:
    recall = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        active = vault / "12-agent/memory_active.md"
        write(
            active,
            "---\ntype: memory-active\nstatus: active\nupdated: 2026-11-12\n---\n\n"
            "## Current Focus\n- Deploy checklist uses the staging gate.\n",
        )
        before = snapshot(vault)

        results = recall.recall(
            vault_root=vault,
            query="staging gate",
            cwd=str(root / "project"),
            agent_id="agent",
            limit=10,
        )

        assert len(results) == 1
        hit = results[0]
        assert hit["path"] == "12-agent/memory_active.md"
        assert hit["type"] == "memory_active"
        assert hit["status"] == "active"
        assert hit["updated"] == "2026-11-12"
        assert hit["score"] > 0
        assert "staging gate" in hit["snippet"]
        assert "staging" in hit["why"] and "gate" in hit["why"]
        assert snapshot(vault) == before


def test_recall_searches_only_owned_and_approved_default_surfaces() -> None:
    recall = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        write(vault / "12-agent/memory_active.md", "---\nstatus: active\nupdated: 2026-11-12\n---\nneedle active\n")
        write(vault / "12-agent/memory_corrections.md", "---\nstatus: active\nupdated: 2026-11-11\n---\nneedle correction\n")
        write(vault / "12-shared/memory_decisions.md", "---\nstatus: active\nupdated: 2026-11-10\n---\n- 2026-11-10: needle decision. Status: active.\n")
        write(
            vault / "12-agent/lessons/pattern-approved.md",
            "---\ntype: pattern\nstatus: active\nhuman_reviewed: true\nupdated: 2026-11-09\n---\nneedle approved lesson\n",
        )
        write(vault / "wiki/concepts/needle.md", "---\ntype: concept\nstatus: active\nupdated: 2026-11-08\n---\nneedle wiki\n")
        write(vault / "12-other/memory_active.md", "---\nstatus: active\n---\nneedle other private\n")
        write(vault / "12-agent/session-drafts/draft.md", "---\nstatus: draft\n---\nneedle draft\n")
        write(vault / "raw-sources/converted/needle.md", "needle raw\n")
        write(vault / "12-agent/lessons/case-draft.md", "---\ntype: case\nstatus: draft\nhuman_reviewed: false\n---\nneedle draft lesson\n")
        write(vault / "12-agent/lessons/pattern-unreviewed.md", "---\ntype: pattern\nstatus: active\nhuman_reviewed: false\n---\nneedle unreviewed lesson\n")
        write(vault / "wiki/concepts/archived.md", "---\ntype: concept\nstatus: archived\n---\nneedle archived\n")
        write(vault / "wiki/concepts/superseded.md", "---\ntype: concept\nstatus: superseded\n---\nneedle superseded\n")

        results = recall.recall(vault_root=vault, query="needle", agent_id="agent", limit=20)

        assert [hit["path"] for hit in results] == [
            "12-agent/memory_active.md",
            "12-agent/memory_corrections.md",
            "12-shared/memory_decisions.md",
            "12-agent/lessons/pattern-approved.md",
            "wiki/concepts/needle.md",
        ]
        assert {hit["type"] for hit in results} == {"memory_active", "corrections", "decisions", "lesson", "wiki"}
        assert [hit["score"] for hit in results] == sorted((hit["score"] for hit in results), reverse=True)


def test_superseded_decision_entries_are_excluded_even_in_an_active_file() -> None:
    recall = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        decisions = vault / "12-shared/memory_decisions.md"
        write(
            decisions,
            "---\nstatus: active\nupdated: 2026-11-12\n---\n"
            "- 2026-11-01: obsolete needle. Status: superseded.\n",
        )
        assert recall.recall(vault_root=vault, query="needle", agent_id="agent") == []

        write(
            decisions,
            "---\nstatus: active\nupdated: 2026-11-12\n---\n"
            "- 2026-11-01: obsolete needle. Status: superseded.\n"
            "- 2026-11-12: unapproved needle. Status: review.\n"
            "- 2026-11-12: current needle. Status: active.\n",
        )
        results = recall.recall(vault_root=vault, query="needle", agent_id="agent")
        assert len(results) == 1
        assert results[0]["status"] == "active"
        assert results[0]["snippet"].startswith("- 2026-11-12: current needle.")
        assert results[0]["updated"] == "2026-11-12"
        assert "current needle" in results[0]["snippet"]
        assert "obsolete needle" not in results[0]["snippet"]


def test_type_limit_and_cwd_metadata_control_ranking() -> None:
    recall = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        cwd = str(root / "project")
        write(vault / "wiki/a-other.md", f"---\ntype: concept\nstatus: active\ncwd: \"/other\"\n---\nrelease needle\n")
        write(vault / "wiki/z-match.md", f"---\ntype: concept\nstatus: active\ncwd: \"{cwd}\"\n---\nrelease needle\n")
        write(vault / "12-agent/memory_active.md", "---\nstatus: active\n---\nrelease needle\n")

        results = recall.recall(
            vault_root=vault,
            query="release needle",
            cwd=cwd,
            agent_id="agent",
            type="wiki",
            limit=1,
        )

        assert len(results) == 1
        assert results[0]["path"] == "wiki/z-match.md"
        assert results[0]["type"] == "wiki"
        assert "cwd" in results[0]["why"]


def test_cli_discovers_vault_from_cwd_and_prints_dry_run_json() -> None:
    recall = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        nested = vault / "work" / "repo"
        nested.mkdir(parents=True)
        write(vault / "12-shared/memory_decisions.md", "---\nstatus: active\n---\n")
        write(vault / "wiki/concepts/needle.md", "---\ntype: concept\nstatus: active\n---\nneedle wiki\n")
        before = snapshot(vault)
        stdout = StringIO()

        with redirect_stdout(stdout):
            code = recall.main(
                [
                    "--query",
                    "needle",
                    "--cwd",
                    str(nested),
                    "--agent-id",
                    "agent",
                    "--type",
                    "wiki",
                    "--limit",
                    "1",
                    "--json",
                ]
            )

        assert code == 0
        payload = json.loads(stdout.getvalue())
        assert payload["mode"] == "dry-run"
        assert payload["query"] == "needle"
        assert len(payload["results"]) == 1
        assert payload["results"][0]["path"] == "wiki/concepts/needle.md"
        assert snapshot(vault) == before


def test_cli_reports_invalid_query_and_limit_without_traceback() -> None:
    recall = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        vault.mkdir()
        for query, limit, message in [("   ", "1", "query"), ("needle", "0", "limit")]:
            stdout = StringIO()
            stderr = StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = recall.main(
                    [
                        "--query",
                        query,
                        "--cwd",
                        tmp,
                        "--vault",
                        str(vault),
                        "--agent-id",
                        "agent",
                        "--limit",
                        limit,
                        "--json",
                    ]
                )
            assert code == 2
            assert stdout.getvalue() == ""
            assert "memory_recall:" in stderr.getvalue()
            assert message in stderr.getvalue()
            assert "Traceback" not in stderr.getvalue()


def test_private_symlink_cannot_recall_another_agents_memory() -> None:
    recall = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        other = vault / "12-other/memory_active.md"
        write(other, "---\nstatus: active\n---\nsecret needle\n")
        own = vault / "12-agent/memory_active.md"
        own.parent.mkdir(parents=True)
        own.symlink_to(other)

        assert recall.recall(vault_root=vault, query="secret needle", agent_id="agent") == []


def test_private_root_symlink_cannot_alias_another_agents_root() -> None:
    recall = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        other = vault / "12-other"
        write(other / "memory_active.md", "---\nstatus: active\n---\nneedle private\n")
        (vault / "12-agent").symlink_to(other, target_is_directory=True)
        assert recall.recall(vault_root=vault, query="needle", agent_id="agent") == []


def test_locked_drawers_excluded_and_custom_private_root_respected() -> None:
    recall = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        write(vault / "wiki/drawers/drawer-2026-12-11-secret.md", "---\ntype: drawer\nstatus: locked\nagent_id: other\n---\nneedle drawer\n")
        write(vault / "wiki/concepts/stale-page.md", "---\ntype: concept\nstatus: stale\n---\nneedle stale\n")
        write(vault / "12-shared/memory_routing.json", json.dumps({"agents": {"agent": {"vault_private_root": "12-custom/agent"}}}))
        write(vault / "12-custom/agent/memory_active.md", "---\nstatus: active\n---\nneedle routed\n")
        results = recall.recall(vault_root=vault, query="needle", agent_id="agent")
        assert [item["path"] for item in results] == ["12-custom/agent/memory_active.md"]


if __name__ == "__main__":
    test_recall_returns_lexical_memory_active_hit_with_explainable_fields()
    test_recall_searches_only_owned_and_approved_default_surfaces()
    test_superseded_decision_entries_are_excluded_even_in_an_active_file()
    test_type_limit_and_cwd_metadata_control_ranking()
    test_cli_discovers_vault_from_cwd_and_prints_dry_run_json()
    test_cli_reports_invalid_query_and_limit_without_traceback()
    test_private_symlink_cannot_recall_another_agents_memory()
    test_private_root_symlink_cannot_alias_another_agents_root()
    test_locked_drawers_excluded_and_custom_private_root_respected()
    print("memory_recall tests passed")
