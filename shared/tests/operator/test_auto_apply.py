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
SCRIPT = ROOT / "auto_apply.py"
AGENT = "claude-test"


def load(name: str):
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def lesson(confirmed: int = 4, kind: str = "case") -> str:
    return f"""---
id: {kind}-fixture
type: {kind}
status: draft
created: 2026-01-01
updated: 2026-01-01
source: test
confidence_1_5: 4
impact_1_5: 4
confirmed_count: {confirmed}
contradicted_count: 0
human_reviewed: false
anchors:
  domain: memory
  situation: fixture
  trigger: test
  stakes: safety
  actors: agent
  environment: fixture
  circumstances: test
  purpose: prevent-repeat-error
  method: test
summary: fixture summary
rule: fixture rule
evidence:
  - fixture
contradictions: []
---

# fixture
"""


def setup(tmp: str):
    vault = Path(tmp) / "vault"
    runtime = Path(tmp) / "runtime"
    (vault / "wiki").mkdir(parents=True)
    (vault / "wiki/page.md").write_text("line one\nevidence line\n", encoding="utf-8")
    (vault / "wiki/evidence.md").write_text("line one\nevidence line\n", encoding="utf-8")
    return vault, runtime


def propose(promotion, vault, runtime, target, new_text, *, agent=AGENT, kind="wiki_reconcile"):
    path = vault / target
    expected = promotion._sha(path.read_bytes()) if path.exists() else None
    return promotion.create_proposal(
        vault_root=vault, runtime_root=runtime, kind=kind, agent_id=agent,
        changes=[promotion.ChangeSpec(target, new_text, "test", expected_sha256=expected, expect_missing=not path.exists())],
        evidence=[promotion.Evidence("wiki/evidence.md", 2, "evidence line")],
        risk="test", verification=["test"],
    )["proposal_id"]


ENABLED = {"enabled": True, "lessons": {"enabled": True}}


def test_disabled_policy_does_nothing() -> None:
    auto = load("auto_apply")
    promotion = load("promotion")
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime = setup(tmp)
        pid = propose(promotion, vault, runtime, "wiki/page.md", "line one\nevidence line\nmore\n")
        result = auto.run(vault=vault, runtime_root=runtime, agent_id=AGENT, policy=auto.load_policy({}))
        assert result["status"] == "disabled"
        assert promotion.proposal_status(runtime, pid) == "pending"


def test_eligible_proposal_is_applied_audited_and_rollbackable() -> None:
    auto = load("auto_apply")
    promotion = load("promotion")
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime = setup(tmp)
        pid = propose(promotion, vault, runtime, "wiki/page.md", "line one\nevidence line\nmore\n")
        result = auto.run(vault=vault, runtime_root=runtime, agent_id=AGENT, policy=auto.load_policy(ENABLED))
        assert [a["proposal_id"] for a in result["applied"]] == [pid]
        assert (vault / "wiki/page.md").read_text(encoding="utf-8").endswith("more\n")
        audit = auto.read_audit(runtime)
        assert audit[-1]["decision"] == "applied"
        try:
            auto.rollback(vault=vault, runtime_root=runtime, proposal_id=pid, operator_approved=False)
        except auto.AutoApplyError:
            pass
        else:
            raise AssertionError("rollback needs approval")
        auto.rollback(vault=vault, runtime_root=runtime, proposal_id=pid, operator_approved=True)
        assert (vault / "wiki/page.md").read_text(encoding="utf-8") == "line one\nevidence line\n"
        assert promotion.proposal_status(runtime, pid) == "rolled_back"


def test_ineligible_proposals_are_skipped_with_reasons() -> None:
    auto = load("auto_apply")
    promotion = load("promotion")
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime = setup(tmp)
        (vault / "12-shared").mkdir()
        (vault / "12-shared/memory_decisions.md").write_text("- old\n", encoding="utf-8")
        rewrite = propose(promotion, vault, runtime, "12-shared/memory_decisions.md", "- changed\n", kind="memory_consolidate")
        big = propose(promotion, vault, runtime, "wiki/big.md", "".join(f"l{i}\n" for i in range(200)))
        secret = propose(promotion, vault, runtime, "wiki/s.md", "token = abcdef123456\n")
        stale = propose(promotion, vault, runtime, "wiki/page.md", "x\n")
        (vault / "wiki/page.md").write_text("edited meanwhile\n", encoding="utf-8")
        other = propose(promotion, vault, runtime, "wiki/o.md", "o\n", agent="someone-else")
        result = auto.run(vault=vault, runtime_root=runtime, agent_id=AGENT, policy=auto.load_policy(ENABLED))
        assert not result["applied"]
        reasons = {s["proposal_id"]: " ".join(s["reasons"]) for s in result["skipped"]}
        assert "append-only" in reasons[rewrite]
        assert "maxChangedLines" in reasons[big]
        assert "secret" in reasons[secret]
        assert "changed since proposal" in reasons[stale]
        assert other not in reasons and promotion.proposal_status(runtime, other) == "pending"


def test_lesson_activation_only_for_thresholds_and_marks_auto() -> None:
    auto = load("auto_apply")
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime = setup(tmp)
        lessons = vault / f"12-{AGENT}/lessons"
        lessons.mkdir(parents=True)
        (lessons / "case-fixture.md").write_text(lesson(4), encoding="utf-8")
        (lessons / "pattern-fixture.md").write_text(lesson(9, "pattern"), encoding="utf-8")
        weak = lesson(1).replace("case-fixture", "case-weak")
        (lessons / "case-weak.md").write_text(weak, encoding="utf-8")
        policy = auto.load_policy(ENABLED)
        planned = {l["id"]: l for l in auto.plan(vault=vault, runtime_root=runtime, agent_id=AGENT, policy=policy)["lessons"]}
        assert planned["case-fixture"]["eligible"]
        assert not planned["pattern-fixture"]["eligible"] and not planned["case-weak"]["eligible"]
        result = auto.run(vault=vault, runtime_root=runtime, agent_id=AGENT, policy=policy)
        assert len(result["lesson_proposals"]) == 1 and len(result["applied"]) == 1
        text = (lessons / "case-fixture.md").read_text(encoding="utf-8")
        assert "status: active" in text and "auto_activated: true" in text and "human_reviewed: false" in text
        assert "status: draft" in (lessons / "case-weak.md").read_text(encoding="utf-8")
        again = auto.run(vault=vault, runtime_root=runtime, agent_id=AGENT, policy=policy)
        assert not again["lesson_proposals"]


def test_cli_plan_reads_policy_from_env_and_runtime_must_be_outside_vault() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime = setup(tmp)
        env = {**os.environ, "OBSIDIAN_AUTO_APPLY": json.dumps({"enabled": True}), "OBSIDIAN_AGENT_ID": AGENT}
        out = subprocess.run([sys.executable, str(SCRIPT), "--vault", str(vault), "--runtime-root", str(runtime), "plan", "--json"], env=env, capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        assert json.loads(out.stdout)["enabled"] is True
        bad = subprocess.run([sys.executable, str(SCRIPT), "--vault", str(vault), "--runtime-root", str(vault / "rt"), "run"], env=env, capture_output=True, text=True)
        assert bad.returncode == 1


def test_wiki_promote_differential_auto_apply() -> None:
    auto = load("auto_apply")
    promotion = load("promotion")
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime = setup(tmp)
        (vault / "wiki/entities").mkdir(parents=True)
        (vault / "wiki/wings").mkdir(parents=True)
        (vault / "wiki/entities/Kotlin.md").write_text("---\ntitle: Kotlin\ntype: entity\ncreated: 2026-01-01\nupdated: 2026-01-01\nstatus: active\n---\n\n- Original fact\n", encoding="utf-8")
        (vault / "wiki/index.md").write_text("---\nupdated: \"2026-01-01T00:00\"\n---\n\n| [[Kotlin]] | tool | - | 2026-01-01 |\n", encoding="utf-8")
        (vault / "wiki/log.md").write_text("---\ntitle: Log\n---\n\n## 2026-01-01 — INIT\n- init\n", encoding="utf-8")
        (vault / "12-shared").mkdir(parents=True)
        (vault / "12-shared/wiki_promote_state.jsonl").write_text("", encoding="utf-8")

        def mk_promote(mode: str, changes: list[tuple[str, str]]):
            specs = []
            for target, new_text in changes:
                p = vault / target
                expected = promotion._sha(p.read_bytes()) if p.exists() else None
                specs.append(promotion.ChangeSpec(target, new_text, "test", expected_sha256=expected, expect_missing=not p.exists()))
            return promotion.create_proposal(
                vault_root=vault, runtime_root=runtime, kind="wiki_promote", agent_id=AGENT,
                changes=specs, evidence=[promotion.Evidence("wiki/evidence.md", 2, "evidence line")],
                risk="test", verification=["lint"], metadata={"mode": mode, "scope": "core_wiki"},
            )["proposal_id"]

        # 1. Additive: existing entity append + new locked drawer + index + chronological log prepend + state JSONL
        p_ok = mk_promote("additive", [
            ("wiki/drawers/drawer-2026-12-11-k.md", "---\ntitle: K\ntype: drawer\nstatus: locked\n---\n\nevidence\n"),
            ("wiki/entities/Kotlin.md", "---\ntitle: Kotlin\ntype: entity\ncreated: 2026-01-01\nupdated: 2026-12-11\nstatus: active\n---\n\n- Original fact\n- [함정] New pitfall [[drawer-2026-12-11-k]]\n"),
            ("wiki/index.md", "---\nupdated: \"2026-12-11T00:00\"\n---\n\n| [[Kotlin]] | tool | - | 2026-12-11 |\n"),
            ("wiki/log.md", "---\ntitle: Log\n---\n\n## 2026-12-11 — PROMOTE | Kotlin\n\n## 2026-01-01 — INIT\n- init\n"),
            ("12-shared/wiki_promote_state.jsonl", "{\"candidate_id\":\"wp-1\",\"status\":\"promoted\"}\n"),
        ])
        # 2. new_page blocked
        p_new = mk_promote("new_page", [("wiki/entities/BrandNew.md", "---\ntitle: BrandNew\ntype: entity\n---\n\n- [실측] new\n")])
        # 3. supersede blocked
        p_sup = mk_promote("supersede", [("wiki/entities/Kotlin.md", "---\ntitle: Kotlin\ntype: entity\n---\n\n- Original fact\n- [결정] new\n")])
        # 4. additive mode that deletes existing wiki body line blocked
        p_del = mk_promote("additive", [("wiki/entities/Kotlin.md", "---\ntitle: Kotlin\ntype: entity\n---\n\n- [결정] replaced fact\n")])

        result = auto.run(vault=vault, runtime_root=runtime, agent_id=AGENT, policy=auto.load_policy(ENABLED))
        assert [a["proposal_id"] for a in result["applied"]] == [p_ok], result
        reasons = {s["proposal_id"]: " ".join(s["reasons"]) for s in result["skipped"]}
        assert "requires human approval" in reasons[p_new]
        assert "requires human approval" in reasons[p_sup]
        assert "removing existing wiki lines" in reasons[p_del]
        assert (vault / "wiki/drawers/drawer-2026-12-11-k.md").is_file()
        auto.rollback(vault=vault, runtime_root=runtime, proposal_id=p_ok, operator_approved=True)
        assert not (vault / "wiki/drawers/drawer-2026-12-11-k.md").exists()


def test_wiki_promote_additive_blocks_duplicate_delete_and_reordering() -> None:
    auto = load("auto_apply")
    promotion = load("promotion")
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime = setup(tmp)
        (vault / "wiki/entities").mkdir(parents=True)
        original = (
            "---\ntitle: Kotlin\ntype: entity\ncreated: 2026-01-01\nupdated: 2026-01-01\nstatus: active\n---\n\n"
            "## Notes A\n- [실측] Shared check\n\n## Notes B\n- [실측] Shared check\n"
        )
        (vault / "wiki/entities/Kotlin.md").write_text(original, encoding="utf-8")

        def mk_entity_prop(new_text: str) -> str:
            p = vault / "wiki/entities/Kotlin.md"
            return promotion.create_proposal(
                vault_root=vault, runtime_root=runtime, kind="wiki_promote", agent_id=AGENT,
                changes=[promotion.ChangeSpec("wiki/entities/Kotlin.md", new_text, "test", expected_sha256=promotion._sha(p.read_bytes()))],
                evidence=[promotion.Evidence("wiki/evidence.md", 2, "evidence line")],
                risk="test", verification=["lint"], metadata={"mode": "additive"},
            )["proposal_id"]

        # Deleting one duplicate line across sections must be rejected
        dup_del = mk_entity_prop(
            "---\ntitle: Kotlin\ntype: entity\ncreated: 2026-01-01\nupdated: 2026-12-11\nstatus: active\n---\n\n"
            "## Notes A\n- [실측] Shared check\n\n## Notes B\n- [실측] Appended check\n"
        )
        # Reordering existing sections while keeping all lines must be rejected
        reordered = mk_entity_prop(
            "---\ntitle: Kotlin\ntype: entity\ncreated: 2026-01-01\nupdated: 2026-12-11\nstatus: active\n---\n\n"
            "## Notes B\n- [실측] Shared check\n\n## Notes A\n- [실측] Shared check\n- [실측] Appended check\n"
        )
        result = auto.run(vault=vault, runtime_root=runtime, agent_id=AGENT, policy=auto.load_policy(ENABLED))
        assert not result["applied"], result
        reasons = {s["proposal_id"]: " ".join(s["reasons"]) for s in result["skipped"]}
        assert "requires human approval" in reasons[dup_del]
        assert "requires human approval" in reasons[reordered]

        # Additive insertion preserving order and duplicates applies
        valid_add = mk_entity_prop(
            "---\ntitle: Kotlin\ntype: entity\ncreated: 2026-01-01\nupdated: 2026-12-11\nstatus: active\n---\n\n"
            "## Notes A\n- [실측] Shared check\n- [실측] Added under A\n\n## Notes B\n- [실측] Shared check\n"
        )
        result2 = auto.run(vault=vault, runtime_root=runtime, agent_id=AGENT, policy=auto.load_policy(ENABLED))
        assert [a["proposal_id"] for a in result2["applied"]] == [valid_add]


def test_wiki_promote_append_text_concurrent_apply_and_selective_rollback() -> None:
    auto = load("auto_apply")
    promotion = load("promotion")
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime = setup(tmp)
        (vault / "12-shared").mkdir(parents=True)
        state = vault / "12-shared/wiki_promote_state.jsonl"
        state.write_text("", encoding="utf-8")
        append_row = '{"candidate_id":"wp-prop","status":"promoted"}\n'
        pid = promotion.create_proposal(
            vault_root=vault, runtime_root=runtime, kind="wiki_promote", agent_id=AGENT,
            changes=[promotion.ChangeSpec("12-shared/wiki_promote_state.jsonl", append_row, "append ledger", append_text=append_row)],
            evidence=[promotion.Evidence("wiki/evidence.md", 2, "evidence line")],
            risk="test", verification=["lint"], metadata={"mode": "additive"},
        )["proposal_id"]

        concurrent_row = '{"candidate_id":"wp-concurrent","status":"skipped"}\n'
        state.write_text(concurrent_row, encoding="utf-8")

        result = auto.run(vault=vault, runtime_root=runtime, agent_id=AGENT, policy=auto.load_policy(ENABLED))
        assert [a["proposal_id"] for a in result["applied"]] == [pid], result
        assert state.read_text(encoding="utf-8") == concurrent_row + append_row

        auto.rollback(vault=vault, runtime_root=runtime, proposal_id=pid, operator_approved=True)
        assert state.read_text(encoding="utf-8") == concurrent_row


if __name__ == "__main__":
    test_disabled_policy_does_nothing()
    test_eligible_proposal_is_applied_audited_and_rollbackable()
    test_ineligible_proposals_are_skipped_with_reasons()
    test_lesson_activation_only_for_thresholds_and_marks_auto()
    test_cli_plan_reads_policy_from_env_and_runtime_must_be_outside_vault()
    test_wiki_promote_differential_auto_apply()
    test_wiki_promote_additive_blocks_duplicate_delete_and_reordering()
    test_wiki_promote_append_text_concurrent_apply_and_selective_rollback()
    print("auto_apply tests passed")
