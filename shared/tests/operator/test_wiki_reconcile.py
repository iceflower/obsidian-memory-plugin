#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path

TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
SCRIPT = ROOT / "wiki_reconcile.py"


def load_module():
    if str(SCRIPT.parent) not in sys.path:
        sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("wiki_reconcile", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def fixture(root: Path):
    vault = root / "vault"
    target = vault / "wiki/entities/Project.md"
    target.parent.mkdir(parents=True)
    target.write_text("---\ntitle: Project\ntype: entity\nupdated: 2026-11-01\n---\n\nold fact\n", encoding="utf-8")
    source = vault / "raw-sources/converted/project-v2.md"
    source.parent.mkdir(parents=True)
    source.write_text("---\nsource_type: docs\n---\n\nnew fact\n", encoding="utf-8")
    summary = vault / "wiki/summaries/summary-project-v2.md"
    summary.parent.mkdir(parents=True)
    summary.write_text("---\ntype: summary\nupdated: 2026-11-12\n---\n\n[[Project]] new fact\n", encoding="utf-8")
    index = vault / "wiki/index.md"
    index.write_text("---\nupdated: \"2026-11-01T00:00\"\n---\n\n## Entities\n\n| File | Type | Domain | Date |\n|------|------|--------|------|\n| [[Project]] | tool | ai | 2026-11-01 |\n", encoding="utf-8")
    log = vault / "wiki/log.md"
    log.write_text("## 2026-11-01 — INGEST | old\n", encoding="utf-8")
    return vault, target, source, summary, index, log


def test_newer_evidence_proposal_is_atomic_and_non_mutating() -> None:
    reconcile = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault, target, source, summary, index, log = fixture(Path(tmp))
        before = {p: p.read_bytes() for p in [target, index, log]}
        result = reconcile.build_proposal(
            vault_root=vault,
            runtime_root=Path(tmp) / "runtime",
            agent_id="hermes-test",
            target_path="wiki/entities/Project.md",
            replacement_text="---\ntitle: Project\ntype: entity\nupdated: 2026-11-01\n---\n\nnew fact\n",
            classification="newer_evidence",
            evidence=[("raw-sources/converted/project-v2.md", 5, "new fact")],
            summary_path="wiki/summaries/summary-project-v2.md",
            today="2026-11-12",
        )
        proposal = result["proposal"]
        assert result["classification"] == "newer_evidence"
        assert proposal["status"] == "pending"
        assert {c["target_path"] for c in proposal["changes"]} == {"wiki/entities/Project.md", "wiki/index.md", "wiki/log.md"}
        target_change = next(c for c in proposal["changes"] if c["target_path"] == "wiki/entities/Project.md")
        assert "updated: 2026-11-12" in target_change["new_text"]
        index_change = next(c for c in proposal["changes"] if c["target_path"] == "wiki/index.md")
        assert "| [[Project]] | tool | ai | 2026-11-12 |" in index_change["new_text"]
        log_change = next(c for c in proposal["changes"] if c["target_path"] == "wiki/log.md")
        assert log_change["new_text"].startswith("## 2026-11-12 — RECONCILE | Project")
        for path, content in before.items():
            assert path.read_bytes() == content


def test_support_and_conflict_do_not_create_canonical_proposals() -> None:
    reconcile = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault, target, source, summary, index, log = fixture(Path(tmp))
        runtime = Path(tmp) / "runtime"
        evidence = [("raw-sources/converted/project-v2.md", 5, "new fact")]
        support = reconcile.build_proposal(
            vault_root=vault, runtime_root=runtime, agent_id="hermes-test",
            target_path="wiki/entities/Project.md", replacement_text="", classification="support",
            evidence=evidence, summary_path="wiki/summaries/summary-project-v2.md", today="2026-11-12",
        )
        assert support["status"] == "unchanged" and support["proposal"] is None
        conflict = reconcile.build_proposal(
            vault_root=vault, runtime_root=runtime, agent_id="hermes-test",
            target_path="wiki/entities/Project.md", replacement_text="", classification="conflict",
            evidence=evidence, summary_path="wiki/summaries/summary-project-v2.md", today="2026-11-12",
        )
        assert conflict["status"] == "human_review_required" and conflict["proposal"] is None
        assert not runtime.exists()
        assert "old fact" in target.read_text(encoding="utf-8")


def test_supersede_requires_history_or_supersession_metadata() -> None:
    reconcile = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault, target, source, summary, index, log = fixture(Path(tmp))
        try:
            reconcile.build_proposal(
                vault_root=vault, runtime_root=Path(tmp) / "runtime", agent_id="hermes-test",
                target_path="wiki/entities/Project.md",
                replacement_text="---\ntitle: Project\ntype: entity\n---\n\nnew fact\n",
                classification="supersede",
                evidence=[("raw-sources/converted/project-v2.md", 5, "new fact")],
                summary_path="wiki/summaries/summary-project-v2.md", today="2026-11-12",
            )
        except reconcile.promotion.ProposalError as exc:
            assert "History" in str(exc) or "supersed" in str(exc)
        else:
            raise AssertionError("supersede without history must fail")


def test_find_candidates_reuses_newer_evidence_review() -> None:
    reconcile = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault, target, source, summary, index, log = fixture(Path(tmp))
        result = reconcile.find_candidates(vault)
        assert result["counts"] == {"newer_evidence": 1}
        assert result["candidates"]["newer_evidence"][0]["page"] == "wiki/entities/Project.md"
        assert "summary-project-v2.md" in result["candidates"]["newer_evidence"][0]["latest"]


def test_cli_candidates_and_propose_emit_json() -> None:
    reconcile = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault, target, source, summary, index, log = fixture(root)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert reconcile.main(["candidates", "--vault", str(vault)]) == 0
        assert json.loads(output.getvalue())["counts"]["newer_evidence"] == 1
        replacement = root / "replacement.md"
        replacement.write_text("---\ntitle: Project\ntype: entity\n---\n\nnew fact\n", encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = reconcile.main([
                "propose", "--vault", str(vault), "--runtime-root", str(root / "runtime"),
                "--agent-id", "hermes-test", "--target", "wiki/entities/Project.md",
                "--replacement", str(replacement), "--classification", "newer_evidence",
                "--summary", "wiki/summaries/summary-project-v2.md", "--today", "2026-11-12",
                "--evidence", "raw-sources/converted/project-v2.md:5:new fact",
            ])
        assert code == 0
        assert json.loads(output.getvalue())["proposal"]["kind"] == "wiki_reconcile"
        assert "old fact" in target.read_text(encoding="utf-8")


def test_summary_must_be_a_safe_vault_summary_path() -> None:
    reconcile = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault, target, source, summary, index, log = fixture(root)
        outside = root / "outside.md"
        outside.write_text("outside\n", encoding="utf-8")
        for unsafe in ("../outside.md", str(outside)):
            try:
                reconcile.build_proposal(
                    vault_root=vault, runtime_root=root / "runtime", agent_id="hermes-test",
                    target_path="wiki/entities/Project.md", replacement_text="", classification="support",
                    evidence=[("raw-sources/converted/project-v2.md", 5, "new fact")], summary_path=unsafe, today="2026-11-12",
                )
            except reconcile.promotion.ProposalError as exc:
                assert "summary" in str(exc)
            else:
                raise AssertionError("summary path escape must be rejected")


def test_reconcile_inserts_log_after_yaml_frontmatter() -> None:
    reconcile = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault, target, source, summary, index, log = fixture(root)
        log.write_text("---\ntitle: Wiki Log\n---\n\n## 2026-11-10 — OLD\n- old\n", encoding="utf-8")
        result = reconcile.build_proposal(
            vault_root=vault,
            runtime_root=root / "runtime",
            agent_id="hermes-test",
            target_path="wiki/entities/Project.md",
            replacement_text="---\ntitle: Project\ntype: entity\n---\n\nnew fact\n",
            classification="newer_evidence",
            evidence=[("raw-sources/converted/project-v2.md", 5, "new fact")],
            summary_path="wiki/summaries/summary-project-v2.md",
            today="2026-11-12",
        )
        log_change = next(c for c in result["proposal"]["changes"] if c["target_path"] == "wiki/log.md")
        new_log = log_change["new_text"]
        assert new_log.startswith("---\ntitle: Wiki Log\n---\n"), new_log
        assert new_log.index("## 2026-11-12 — RECONCILE") < new_log.index("## 2026-11-10 — OLD")


if __name__ == "__main__":
    test_newer_evidence_proposal_is_atomic_and_non_mutating()
    test_support_and_conflict_do_not_create_canonical_proposals()
    test_supersede_requires_history_or_supersession_metadata()
    test_find_candidates_reuses_newer_evidence_review()
    test_cli_candidates_and_propose_emit_json()
    test_summary_must_be_a_safe_vault_summary_path()
    test_reconcile_inserts_log_after_yaml_frontmatter()
    print("wiki_reconcile tests passed")
