#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
SCRIPT = ROOT / "memory_consolidate.py"
SCRIPTS_DIR = SCRIPT.parent


def load_module():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("memory_consolidate", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def session_draft() -> str:
    return """---
type: session-draft
status: draft
canonical: false
agent_id: agent
session_id: abcdefgh
session_date: 2026-11-12
updated: 2026-11-12T01:00:00Z
---

## User Prompts (last 1 of 1)

- 정리 대상 세션입니다.
"""


def test_session_draft_creates_pending_drawer_proposal_without_touching_canonical_files() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "12-agent/session-drafts/draft-2026-11-12-agent-abcd.md"
        source = vault / source_rel
        write(source, session_draft())
        before = source.read_bytes()

        proposal = consolidate.consolidate(
            vault_root=vault,
            runtime_root=runtime,
            source=source_rel,
            agent_id="agent",
        )

        assert proposal["status"] == "pending"
        assert proposal["kind"] == "memory_consolidate"
        changes = {item["target_path"]: item for item in proposal["changes"]}
        drawer_rel = "wiki/drawers/drawer-2026-11-12-agent-abcd.md"
        assert set(changes) == {drawer_rel, source_rel}
        assert "type: drawer" in changes[drawer_rel]["new_text"]
        assert "compiled: false" in changes[drawer_rel]["new_text"]
        assert f"source_draft: \"{source_rel}\"" in changes[drawer_rel]["new_text"]
        assert "status: reviewed" in changes[source_rel]["new_text"]
        assert source.read_bytes() == before
        assert not (vault / drawer_rel).exists()
        assert (runtime / "proposals" / f"{proposal['proposal_id']}.json").is_file()
        assert proposal["evidence"][0]["source_path"] == source_rel


def test_private_source_symlink_cannot_escape_to_another_agent() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        other = vault / "12-other/session-drafts/secret.md"
        write(other, session_draft())
        source_rel = "12-agent/session-drafts/draft-2026-11-12-agent-link.md"
        source = vault / source_rel
        source.parent.mkdir(parents=True)
        source.symlink_to(other)

        try:
            consolidate.consolidate(
                vault_root=vault,
                runtime_root=runtime,
                source=source_rel,
                agent_id="agent",
            )
        except consolidate.ConsolidationError as exc:
            assert "current agent" in str(exc)
        else:
            raise AssertionError("a private-root symlink must not expose another agent's draft")
        assert not (runtime / "proposals").exists()


def drawer_document() -> str:
    return """---
title: \"Alpha Session\"
type: drawer
created: 2026-11-12
updated: 2026-11-12
session_date: 2026-11-12
agent_id: \"agent\"
compiled: false
wings_updated: []
wing_target: \"wiki/wings/project-alpha.md\"
status: locked
confidence: high
---

## What Was Done
- Alpha migration finished.

## Decisions Made
- Keep the rollout approval-gated.

## Discoveries & Insights
- The staging checklist caught the configuration drift.

## Lesson Candidates
- lesson: Run the staging checklist before every rollout.
"""


def test_drawer_proposal_updates_wing_candidates_and_drawer_in_one_transaction() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"
        source = vault / source_rel
        write(source, drawer_document())
        decisions = vault / "12-shared/memory_decisions.md"
        write(decisions, "---\ntype: memory-decisions\nupdated: 2026-11-01\n---\n\nAppend-only log.\n")
        before = source.read_bytes()

        proposal = consolidate.consolidate(
            vault_root=vault,
            runtime_root=runtime,
            source=source_rel,
            agent_id="agent",
        )

        changes = {item["target_path"]: item for item in proposal["changes"]}
        wing_rel = "wiki/wings/project-alpha.md"
        lesson_paths = [path for path in changes if path.startswith("12-agent/lessons/")]
        assert set(changes) == {source_rel, wing_rel, "12-shared/memory_decisions.md", *lesson_paths}
        assert len(lesson_paths) == 1
        assert "compiled: true" in changes[source_rel]["new_text"]
        assert f'wings_updated: ["{wing_rel}"]' in changes[source_rel]["new_text"]
        assert "[[drawer-2026-11-12-alpha]]" in changes[wing_rel]["new_text"]
        assert "Alpha migration finished." in changes[wing_rel]["new_text"]
        decision_text = changes["12-shared/memory_decisions.md"]["new_text"]
        assert "Keep the rollout approval-gated." in decision_text
        assert "Status: review." in decision_text
        assert "Status: active." not in decision_text
        lesson_text = changes[lesson_paths[0]]["new_text"]
        assert "type: case" in lesson_text
        assert "status: draft" in lesson_text
        assert "human_reviewed: false" in lesson_text
        assert "Run the staging checklist before every rollout." in lesson_text
        assert source.read_bytes() == before
        assert not (vault / wing_rel).exists()
        assert len(proposal["evidence"]) >= 4


def test_duplicate_pending_promotion_is_rejected() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "12-agent/session-drafts/draft-2026-11-12-agent-abcd.md"
        write(vault / source_rel, session_draft())
        first = consolidate.consolidate(
            vault_root=vault,
            runtime_root=runtime,
            source=source_rel,
            agent_id="agent",
        )

        try:
            consolidate.consolidate(
                vault_root=vault,
                runtime_root=runtime,
                source=source_rel,
                agent_id="agent",
            )
        except consolidate.ConsolidationError as exc:
            assert "duplicate" in str(exc).lower()
            assert first["proposal_id"] in str(exc)
        else:
            raise AssertionError("the same source must not produce competing pending proposals")
        assert len(list((runtime / "proposals").glob("*.json"))) == 1


def test_stale_target_hash_is_rejected_before_proposal_creation() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"
        write(vault / source_rel, drawer_document())
        target_rel = "12-shared/memory_decisions.md"
        write(vault / target_rel, "---\ntype: memory-decisions\nupdated: 2026-11-01\n---\n")

        try:
            consolidate.consolidate(
                vault_root=vault,
                runtime_root=runtime,
                source=source_rel,
                agent_id="agent",
                expected_sha256={target_rel: "0" * 64},
            )
        except consolidate.ConsolidationError as exc:
            assert "stale target" in str(exc)
            assert target_rel in str(exc)
        else:
            raise AssertionError("a changed target must invalidate the consolidation plan")
        assert not (runtime / "proposals").exists()


def test_existing_decision_candidate_is_not_promoted_twice() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"
        write(vault / source_rel, drawer_document())
        write(
            vault / "12-shared/memory_decisions.md",
            "---\ntype: memory-decisions\nupdated: 2026-11-01\n---\n\n"
            "- 2026-11-12: Keep the rollout approval-gated. Attribution: agent (agent). Status: review. Source: wiki/drawers/drawer-2026-11-12-alpha.md:20.\n",
        )

        try:
            consolidate.consolidate(
                vault_root=vault,
                runtime_root=runtime,
                source=source_rel,
                agent_id="agent",
            )
        except consolidate.ConsolidationError as exc:
            assert "duplicate decision" in str(exc)
        else:
            raise AssertionError("an existing decision candidate must not be appended again")
        assert not (runtime / "proposals").exists()


def test_existing_lesson_candidate_is_never_overwritten() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"
        text = drawer_document()
        write(vault / source_rel, text)
        value = "Run the staging checklist before every rollout."
        line_number = next(i for i, line in enumerate(text.splitlines(), 1) if value in line)
        digest = hashlib.sha1(f"{source_rel}:{line_number}:{value}".encode("utf-8")).hexdigest()[:12]
        lesson_rel = f"12-agent/lessons/case-{digest}.md"
        write(vault / lesson_rel, "existing human lesson\n")

        try:
            consolidate.consolidate(
                vault_root=vault,
                runtime_root=runtime,
                source=source_rel,
                agent_id="agent",
            )
        except consolidate.ConsolidationError as exc:
            assert "duplicate lesson" in str(exc)
        else:
            raise AssertionError("an existing lesson candidate must not be overwritten")
        assert (vault / lesson_rel).read_text(encoding="utf-8") == "existing human lesson\n"
        assert not (runtime / "proposals").exists()


def test_existing_drawer_for_session_is_rejected_as_duplicate() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "12-agent/session-drafts/draft-2026-11-12-agent-abcd.md"
        write(vault / source_rel, session_draft())
        drawer_rel = "wiki/drawers/drawer-2026-11-12-agent-abcd.md"
        write(vault / drawer_rel, f"---\ntype: drawer\nsource_draft: \"{source_rel}\"\n---\n")

        try:
            consolidate.consolidate(
                vault_root=vault,
                runtime_root=runtime,
                source=source_rel,
                agent_id="agent",
            )
        except consolidate.ConsolidationError as exc:
            assert "duplicate drawer" in str(exc)
        else:
            raise AssertionError("an existing drawer for the draft must not be overwritten")
        assert not (runtime / "proposals").exists()


def test_existing_wing_is_updated_with_drawer_evidence_instead_of_overwritten() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"
        write(vault / source_rel, drawer_document())
        wing_rel = "wiki/wings/project-alpha.md"
        old_wing = "---\ntype: wing\nstatus: active\nupdated: 2026-11-01\n---\n\n## Current State\n- Existing approved fact.\n"
        write(vault / wing_rel, old_wing)

        proposal = consolidate.consolidate(
            vault_root=vault,
            runtime_root=runtime,
            source=source_rel,
            agent_id="agent",
        )

        changes = {item["target_path"]: item for item in proposal["changes"]}
        updated_wing = changes[wing_rel]["new_text"]
        assert "Existing approved fact." in updated_wing
        assert "Alpha migration finished." in updated_wing
        assert "[[drawer-2026-11-12-alpha]]" in updated_wing
        assert changes[wing_rel]["old_text"] == old_wing
        assert (vault / wing_rel).read_text(encoding="utf-8") == old_wing


def test_cli_main_prints_dry_run_json() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "12-agent/session-drafts/draft-2026-11-12-agent-abcd.md"
        source = vault / source_rel
        write(source, session_draft())
        before = source.read_bytes()
        stdout = StringIO()

        with redirect_stdout(stdout):
            code = consolidate.main(
                [
                    "--vault",
                    str(vault),
                    "--runtime",
                    str(runtime),
                    "--agent-id",
                    "agent",
                    "--source",
                    source_rel,
                    "--json",
                ]
            )

        assert code == 0
        payload = json.loads(stdout.getvalue())
        assert payload["mode"] == "dry-run"
        assert payload["proposal"]["status"] == "pending"
        assert source.read_bytes() == before


def test_cli_main_reports_clear_errors_without_traceback() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        source_rel = "12-other/session-drafts/draft-2026-11-12-other-secret.md"
        write(vault / source_rel, session_draft())
        stdout = StringIO()
        stderr = StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = consolidate.main(
                [
                    "--vault",
                    str(vault),
                    "--runtime",
                    str(root / "runtime"),
                    "--agent-id",
                    "agent",
                    "--source",
                    source_rel,
                    "--json",
                ]
            )

        assert code == 2
        assert stdout.getvalue() == ""
        assert "memory_consolidate:" in stderr.getvalue()
        assert "current agent" in stderr.getvalue()
        assert "Traceback" not in stderr.getvalue()


def test_session_source_stale_hash_is_also_rejected() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "12-agent/session-drafts/draft-2026-11-12-agent-abcd.md"
        write(vault / source_rel, session_draft())

        try:
            consolidate.consolidate(
                vault_root=vault,
                runtime_root=runtime,
                source=source_rel,
                agent_id="agent",
                expected_sha256={source_rel: "0" * 64},
            )
        except consolidate.ConsolidationError as exc:
            assert "stale target" in str(exc)
        else:
            raise AssertionError("a stale session source must invalidate the proposal")
        assert not (runtime / "proposals").exists()


def test_wing_target_symlink_cannot_read_another_agents_private_file() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"
        write(vault / source_rel, drawer_document())
        other = vault / "12-other/memory_active.md"
        write(other, "other agent secret\n")
        wing = vault / "wiki/wings/project-alpha.md"
        wing.parent.mkdir(parents=True)
        wing.symlink_to(other)

        try:
            consolidate.consolidate(
                vault_root=vault,
                runtime_root=runtime,
                source=source_rel,
                agent_id="agent",
            )
        except consolidate.ConsolidationError as exc:
            assert "wing target" in str(exc)
            assert "escapes" in str(exc)
        else:
            raise AssertionError("a wing symlink must not expose another agent's private memory")
        assert not (runtime / "proposals").exists()


def test_decision_target_symlink_cannot_read_another_agents_private_file() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"
        write(vault / source_rel, drawer_document())
        other = vault / "12-other/memory_decisions.md"
        write(other, "other agent secret\n")
        decisions = vault / "12-shared/memory_decisions.md"
        decisions.parent.mkdir(parents=True)
        decisions.symlink_to(other)

        try:
            consolidate.consolidate(
                vault_root=vault,
                runtime_root=runtime,
                source=source_rel,
                agent_id="agent",
            )
        except consolidate.ConsolidationError as exc:
            assert "decision target" in str(exc)
            assert "escapes" in str(exc)
        else:
            raise AssertionError("a decisions symlink must not expose another agent's private memory")
        assert not (runtime / "proposals").exists()


def test_drawer_wings_updated_keeps_one_wing_per_drawer() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"

        # A drawer already bound to another wing is never compiled into a second wing.
        write(vault / source_rel, drawer_document().replace("wings_updated: []", 'wings_updated:\n  - "wiki/wings/previous.md"'))
        try:
            consolidate.consolidate(vault_root=vault, runtime_root=runtime, source=source_rel, agent_id="agent")
        except consolidate.ConsolidationError as exc:
            assert "already bound to wing(s) previous" in str(exc) and "one wing" in str(exc), str(exc)
        else:
            raise AssertionError("a drawer bound to another wing must not be compiled into a second wing")

        # Listing its own wing already (path or stem form) is fine and is not duplicated.
        write(vault / source_rel, drawer_document().replace("wings_updated: []", 'wings_updated:\n  - "project-alpha"'))
        proposal = consolidate.consolidate(vault_root=vault, runtime_root=runtime, source=source_rel, agent_id="agent")
        drawer = next(item for item in proposal["changes"] if item["target_path"] == source_rel)
        assert 'wings_updated: ["project-alpha", "wiki/wings/project-alpha.md"]' in drawer["new_text"]


def test_drawer_compile_rejects_items_outside_the_wing_topic() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"
        write(vault / source_rel, drawer_document())
        write(
            vault / "wiki/wings/project-alpha.md",
            "---\ntitle: Alpha\ntype: wing\ncreated: 2026-11-01\nupdated: 2026-11-01\nstatus: active\n"
            "topic_keywords: [Alpha, rollout]\n---\n\n## Current State\n- Alpha.\n",
        )
        try:
            consolidate.consolidate(vault_root=vault, runtime_root=runtime, source=source_rel, agent_id="agent")
        except consolidate.ConsolidationError as exc:
            assert "mixes topics" in str(exc) and "staging checklist caught" in str(exc), str(exc)
        else:
            raise AssertionError("drawer items outside the wing topic_keywords must not be compiled")

        write(vault / source_rel, drawer_document().replace("The staging checklist caught", "The Alpha staging checklist caught"))
        proposal = consolidate.consolidate(vault_root=vault, runtime_root=runtime, source=source_rel, agent_id="agent")
        assert any(item["target_path"] == "wiki/wings/project-alpha.md" for item in proposal["changes"])


def test_symlinked_wing_drawer_and_lesson_roots_are_rejected() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"
        write(vault / source_rel, drawer_document())
        other_wings = vault / "12-other/private-wings"
        write(other_wings / "project-alpha.md", "other private wing\n")
        (vault / "wiki/wings").symlink_to(other_wings, target_is_directory=True)
        try:
            consolidate.consolidate(vault_root=vault, runtime_root=runtime, source=source_rel, agent_id="agent")
        except consolidate.ConsolidationError:
            pass
        else:
            raise AssertionError("symlinked wing root must be rejected")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        source_rel = "12-agent/session-drafts/draft-2026-11-12-agent-abcd.md"
        write(vault / source_rel, session_draft())
        other_drawers = vault / "12-other/drawers"
        other_drawers.mkdir(parents=True)
        (vault / "wiki").mkdir()
        (vault / "wiki/drawers").symlink_to(other_drawers, target_is_directory=True)
        try:
            consolidate.consolidate(vault_root=vault, runtime_root=root / "runtime", source=source_rel, agent_id="agent")
        except consolidate.ConsolidationError:
            pass
        else:
            raise AssertionError("symlinked drawer parent must be rejected")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"
        write(vault / source_rel, drawer_document())
        other_lessons = vault / "12-other/lessons"
        other_lessons.mkdir(parents=True)
        (vault / "12-agent").mkdir()
        (vault / "12-agent/lessons").symlink_to(other_lessons, target_is_directory=True)
        try:
            consolidate.consolidate(vault_root=vault, runtime_root=root / "runtime", source=source_rel, agent_id="agent")
        except consolidate.ConsolidationError:
            pass
        else:
            raise AssertionError("symlinked lesson parent must be rejected")


def test_expired_proposal_does_not_block_fresh_consolidation_and_created_sets_reviewed() -> None:
    consolidate = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source_rel = "wiki/drawers/drawer-2026-11-12-alpha.md"
        write(vault / source_rel, drawer_document())
        first = consolidate.consolidate(vault_root=vault, runtime_root=runtime, source=source_rel, agent_id="agent")
        path = runtime / "proposals" / f"{first['proposal_id']}.json"
        path.chmod(0o644)
        expired = json.loads(path.read_text())
        expired["expires_at"] = "2000-01-01T00:00:00Z"
        path.write_text(json.dumps(expired), encoding="utf-8")
        second = consolidate.consolidate(vault_root=vault, runtime_root=runtime, source=source_rel, agent_id="agent")
        assert second["proposal_id"] != first["proposal_id"]
        consolidate.promotion.approve_proposal(runtime_root=runtime, proposal_id=second["proposal_id"], operator_approved=True)
        second_path = runtime / "proposals" / f"{second['proposal_id']}.json"
        second_path.chmod(0o644)
        expired_approved = json.loads(second_path.read_text())
        expired_approved["expires_at"] = "2000-01-01T00:00:00Z"
        second_path.write_text(json.dumps(expired_approved), encoding="utf-8")
        third = consolidate.consolidate(vault_root=vault, runtime_root=runtime, source=source_rel, agent_id="agent")
        assert third["proposal_id"] not in {first["proposal_id"], second["proposal_id"]}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        source_rel = "12-agent/session-drafts/draft-2026-11-12-agent-abcd.md"
        text = session_draft().replace("session_date: 2026-11-12", "created: 2026-11-12")
        write(vault / source_rel, text)
        proposal = consolidate.consolidate(vault_root=vault, runtime_root=root / "runtime", source=source_rel, agent_id="agent")
        source_change = next(item for item in proposal["changes"] if item["target_path"] == source_rel)
        assert "reviewed: 2026-11-12" in source_change["new_text"]


if __name__ == "__main__":
    test_session_draft_creates_pending_drawer_proposal_without_touching_canonical_files()
    test_private_source_symlink_cannot_escape_to_another_agent()
    test_drawer_proposal_updates_wing_candidates_and_drawer_in_one_transaction()
    test_duplicate_pending_promotion_is_rejected()
    test_stale_target_hash_is_rejected_before_proposal_creation()
    test_existing_decision_candidate_is_not_promoted_twice()
    test_existing_lesson_candidate_is_never_overwritten()
    test_existing_drawer_for_session_is_rejected_as_duplicate()
    test_existing_wing_is_updated_with_drawer_evidence_instead_of_overwritten()
    test_cli_main_prints_dry_run_json()
    test_cli_main_reports_clear_errors_without_traceback()
    test_session_source_stale_hash_is_also_rejected()
    test_wing_target_symlink_cannot_read_another_agents_private_file()
    test_decision_target_symlink_cannot_read_another_agents_private_file()
    test_drawer_wings_updated_keeps_one_wing_per_drawer()
    test_drawer_compile_rejects_items_outside_the_wing_topic()
    test_symlinked_wing_drawer_and_lesson_roots_are_rejected()
    test_expired_proposal_does_not_block_fresh_consolidation_and_created_sets_reviewed()
    print("memory_consolidate tests passed")
