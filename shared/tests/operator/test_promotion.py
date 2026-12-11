#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path, PurePosixPath

TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
SCRIPT = ROOT / "promotion.py"


def load_module():
    if str(SCRIPT.parent) not in sys.path:
        sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("promotion", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_create_proposal_preserves_canonical_files_and_records_exact_change() -> None:
    promotion = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("new fact\n", encoding="utf-8")
        target = vault / "wiki/entities/Project.md"
        target.parent.mkdir(parents=True)
        old = "---\nstatus: active\n---\n\nold fact\n"
        new = "---\nstatus: active\n---\n\nnew fact\n"
        target.write_text(old, encoding="utf-8")
        before = target.read_bytes()
        proposal = promotion.create_proposal(
            vault_root=vault,
            runtime_root=runtime,
            kind="wiki_reconcile",
            agent_id="hermes-test",
            changes=[promotion.ChangeSpec("wiki/entities/Project.md", new)],
            evidence=[promotion.Evidence("raw-sources/converted/source.md", 1, "new fact")],
            risk="one entity digest changes",
            verification=["python3 wiki_lint.py"],
        )
        assert target.read_bytes() == before
        assert proposal["schema_version"] == 1
        assert proposal["status"] == "pending"
        assert proposal["changes"][0]["expected_sha256"] == hashlib.sha256(before).hexdigest()
        assert "-old fact" in proposal["changes"][0]["unified_diff"]
        assert "+new fact" in proposal["changes"][0]["unified_diff"]
        stored = runtime / "proposals" / f"{proposal['proposal_id']}.json"
        assert stored.is_file()
        assert stored.read_text(encoding="utf-8").count("new fact") >= 1


def make_proposal(promotion, root: Path):
    vault = root / "vault"
    runtime = root / "runtime"
    source = vault / "raw-sources/converted/source.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("new fact\n", encoding="utf-8")
    target = vault / "wiki/entities/Project.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("old fact\n", encoding="utf-8")
    proposal = promotion.create_proposal(
        vault_root=vault,
        runtime_root=runtime,
        kind="wiki_reconcile",
        agent_id="hermes-test",
        changes=[promotion.ChangeSpec("wiki/entities/Project.md", "new fact\n")],
        evidence=[promotion.Evidence("raw-sources/converted/source.md", 1, "new fact")],
        risk="one entity changes",
        verification=["lint"],
    )
    return vault, runtime, target, proposal


def test_apply_rejects_missing_operator_approval() -> None:
    promotion = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime, target, proposal = make_proposal(promotion, Path(tmp))
        before = target.read_bytes()
        try:
            promotion.apply_proposal(
                vault_root=vault,
                runtime_root=runtime,
                proposal_id=proposal["proposal_id"],
                operator_approved=False,
            )
        except promotion.ProposalError as exc:
            assert "approval" in str(exc)
        else:
            raise AssertionError("apply without operator approval must fail")
        assert target.read_bytes() == before
        try:
            promotion.approve_proposal(
                runtime_root=runtime,
                proposal_id=proposal["proposal_id"],
                operator_approved=False,
            )
        except promotion.ProposalError as exc:
            assert "approval" in str(exc)
        else:
            raise AssertionError("approval without operator consent must fail")


def test_approved_apply_updates_target_and_appends_lifecycle() -> None:
    promotion = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime, target, proposal = make_proposal(promotion, Path(tmp))
        approval = promotion.approve_proposal(
            runtime_root=runtime,
            proposal_id=proposal["proposal_id"],
            operator_approved=True,
            note="reviewed exact patch",
        )
        assert approval["proposal_id"] == proposal["proposal_id"]
        result = promotion.apply_proposal(
            vault_root=vault,
            runtime_root=runtime,
            proposal_id=proposal["proposal_id"],
            operator_approved=True,
        )
        assert result["status"] == "applied"
        assert target.read_text(encoding="utf-8") == "new fact\n"
        lifecycle = runtime / "promotion-records" / f"{proposal['proposal_id']}.jsonl"
        rows = [__import__("json").loads(line) for line in lifecycle.read_text().splitlines()]
        assert rows[-1]["status"] == "applied"
        assert rows[-1]["approval_sha256"] == approval["approval_sha256"]
        try:
            promotion.apply_proposal(
                vault_root=vault,
                runtime_root=runtime,
                proposal_id=proposal["proposal_id"],
                operator_approved=True,
            )
        except promotion.ProposalError as exc:
            assert "pending" in str(exc)
        else:
            raise AssertionError("an applied proposal must not be applied twice")


def test_reject_marks_lifecycle_without_touching_canonical_files() -> None:
    promotion = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime, target, proposal = make_proposal(promotion, Path(tmp))
        before = target.read_bytes()
        result = promotion.reject_proposal(
            runtime_root=runtime,
            proposal_id=proposal["proposal_id"],
            operator_approved=True,
            reason="evidence is ambiguous",
        )
        assert result["status"] == "rejected"
        assert result["reason"] == "evidence is ambiguous"
        assert target.read_bytes() == before
        assert promotion.proposal_status(runtime, proposal["proposal_id"]) == "rejected"


def test_cli_supports_show_approve_and_apply_with_approval_gate() -> None:
    promotion = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime, target, proposal = make_proposal(promotion, Path(tmp))
        show = io.StringIO()
        with contextlib.redirect_stdout(show):
            assert promotion.main(["show", "--runtime-root", str(runtime), "--proposal-id", proposal["proposal_id"]]) == 0
        assert __import__("json").loads(show.getvalue())["status"] == "pending"
        denied = promotion.main(["approve", "--runtime-root", str(runtime), "--proposal-id", proposal["proposal_id"]])
        assert denied == 2
        assert target.read_text(encoding="utf-8") == "old fact\n"
        os.environ["MEMORY_OPERATOR_APPROVED"] = "1"
        try:
            approved = promotion.main(["approve", "--runtime-root", str(runtime), "--proposal-id", proposal["proposal_id"], "--note", "ok"])
            assert approved == 0
            applied = promotion.main(["apply", "--runtime-root", str(runtime), "--vault-root", str(vault), "--proposal-id", proposal["proposal_id"]])
            assert applied == 0
        finally:
            del os.environ["MEMORY_OPERATOR_APPROVED"]
        assert target.read_text(encoding="utf-8") == "new fact\n"


def test_default_runtime_root_is_outside_vault_and_honors_override() -> None:
    promotion = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        prev = os.environ.pop("OBSIDIAN_MEMORY_RUNTIME_ROOT", None)
        try:
            runtime = promotion.default_runtime_root(vault)
            assert vault.resolve() not in runtime.resolve().parents
            assert ".obsidian-memory" in runtime.parts
            override = root / "custom-runtime"
            os.environ["OBSIDIAN_MEMORY_RUNTIME_ROOT"] = str(override)
            assert promotion.default_runtime_root(vault) == override.resolve()
        finally:
            if prev is None:
                os.environ.pop("OBSIDIAN_MEMORY_RUNTIME_ROOT", None)
            else:
                os.environ["OBSIDIAN_MEMORY_RUNTIME_ROOT"] = prev


def test_stale_target_aborts_every_canonical_change() -> None:
    promotion = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("new fact\n", encoding="utf-8")
        first = vault / "wiki/entities/First.md"
        second = vault / "wiki/entities/Second.md"
        first.parent.mkdir(parents=True)
        first.write_text("first old\n", encoding="utf-8")
        second.write_text("second old\n", encoding="utf-8")
        proposal = promotion.create_proposal(
            vault_root=vault, runtime_root=runtime, kind="wiki_reconcile", agent_id="hermes-test",
            changes=[
                promotion.ChangeSpec("wiki/entities/First.md", "first new\n"),
                promotion.ChangeSpec("wiki/entities/Second.md", "second new\n"),
            ],
            evidence=[promotion.Evidence("raw-sources/converted/source.md", 1, "new fact")],
            risk="atomic pair", verification=["lint"],
        )
        promotion.approve_proposal(runtime_root=runtime, proposal_id=proposal["proposal_id"], operator_approved=True)
        second.write_text("someone else changed this\n", encoding="utf-8")
        try:
            promotion.apply_proposal(vault_root=vault, runtime_root=runtime, proposal_id=proposal["proposal_id"], operator_approved=True)
        except promotion.ProposalError as exc:
            assert "changed" in str(exc)
        else:
            raise AssertionError("stale target must abort apply")
        assert first.read_text(encoding="utf-8") == "first old\n"
        assert second.read_text(encoding="utf-8") == "someone else changed this\n"


def test_proposal_id_is_strict_and_approval_cannot_be_rebound() -> None:
    promotion = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("fact\n", encoding="utf-8")
        target = vault / "wiki/entities/Project.md"
        target.parent.mkdir(parents=True)
        target.write_text("old\n", encoding="utf-8")
        malicious_id = "prop_" + "../" * 4 + "abcd"
        assert len(malicious_id) == 21
        for call in (
            lambda: promotion._load(runtime, malicious_id),
            lambda: promotion.approve_proposal(runtime_root=runtime, proposal_id=malicious_id, operator_approved=True),
        ):
            try:
                call()
            except promotion.ProposalError as exc:
                assert "invalid proposal id" in str(exc)
            else:
                raise AssertionError("malformed proposal id must be rejected before path construction")
        proposal = promotion.create_proposal(
            vault_root=vault, runtime_root=runtime, kind="wiki_reconcile", agent_id="agent",
            changes=[promotion.ChangeSpec("wiki/entities/Project.md", "approved\n")],
            evidence=[promotion.Evidence("raw-sources/converted/source.md", 1, "fact")], risk="test", verification=["lint"],
        )
        approval = promotion.approve_proposal(runtime_root=runtime, proposal_id=proposal["proposal_id"], operator_approved=True)
        proposal_path = runtime / "proposals" / f"{proposal['proposal_id']}.json"
        approval_path = runtime / "approvals" / f"{proposal['proposal_id']}.json"
        proposal_path.chmod(0o644)
        approval_path.chmod(0o644)
        tampered = json.loads(proposal_path.read_text())
        tampered["changes"][0]["new_text"] = "tampered\n"
        proposal_path.write_text(json.dumps(tampered), encoding="utf-8")
        rebound = json.loads(approval_path.read_text())
        rebound["proposal_sha256"] = hashlib.sha256(proposal_path.read_bytes()).hexdigest()
        approval_path.write_text(json.dumps(rebound), encoding="utf-8")
        try:
            promotion.apply_proposal(vault_root=vault, runtime_root=runtime, proposal_id=proposal["proposal_id"], operator_approved=True)
        except promotion.ProposalError as exc:
            assert "approval" in str(exc)
        else:
            raise AssertionError("rebound approval must not authorize modified content")
        assert target.read_text(encoding="utf-8") == "old\n"
        assert approval["approval_sha256"] == rebound["approval_sha256"]


def test_invalid_expiry_is_rejected_at_creation() -> None:
    promotion = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("fact\n", encoding="utf-8")
        target = vault / "wiki/entities/Project.md"
        target.parent.mkdir(parents=True)
        target.write_text("old\n", encoding="utf-8")
        try:
            promotion.create_proposal(
                vault_root=vault, runtime_root=root / "runtime", kind="wiki_reconcile", agent_id="agent",
                changes=[promotion.ChangeSpec("wiki/entities/Project.md", "new\n")],
                evidence=[promotion.Evidence("raw-sources/converted/source.md", 1, "fact")],
                risk="test", verification=["lint"], expires_at="not-a-time",
            )
        except promotion.ProposalError as exc:
            assert "expires_at" in str(exc)
        else:
            raise AssertionError("invalid expiry must be rejected")


def test_runtime_inside_vault_is_rejected() -> None:
    promotion = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        source = vault / "raw-sources/converted/source.md"
        source.parent.mkdir(parents=True)
        source.write_text("fact\n", encoding="utf-8")
        target = vault / "wiki/entities/Project.md"
        target.parent.mkdir(parents=True)
        target.write_text("old\n", encoding="utf-8")
        try:
            promotion.create_proposal(
                vault_root=vault, runtime_root=vault / ".runtime", kind="wiki_reconcile", agent_id="agent",
                changes=[promotion.ChangeSpec("wiki/entities/Project.md", "new\n")],
                evidence=[promotion.Evidence("raw-sources/converted/source.md", 1, "fact")], risk="test", verification=["lint"],
            )
        except promotion.ProposalError as exc:
            assert "runtime" in str(exc)
        else:
            raise AssertionError("runtime state must remain outside the vault")
        assert not (vault / ".runtime").exists()


def test_apply_normalizes_raw_and_private_policy_paths() -> None:
    promotion = load_module()
    for target_rel in ("./raw-sources/converted/blocked.md", "./12-other/private.md"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            runtime = root / "runtime"
            evidence = vault / "raw-sources/converted/evidence.md"
            evidence.parent.mkdir(parents=True)
            evidence.write_text("fact\n", encoding="utf-8")
            proposal = promotion.create_proposal(
                vault_root=vault, runtime_root=runtime, kind="wiki_reconcile", agent_id="agent",
                changes=[promotion.ChangeSpec(target_rel, "blocked\n")],
                evidence=[promotion.Evidence("raw-sources/converted/evidence.md", 1, "fact")], risk="test", verification=["lint"],
            )
            promotion.approve_proposal(runtime_root=runtime, proposal_id=proposal["proposal_id"], operator_approved=True)
            try:
                promotion.apply_proposal(vault_root=vault, runtime_root=runtime, proposal_id=proposal["proposal_id"], operator_approved=True)
            except promotion.ProposalError:
                pass
            else:
                raise AssertionError("normalized RAW/private policy bypass must be rejected")
            assert not (vault / PurePosixPath(target_rel)).exists()


def test_apply_uses_exclusive_temporary_files_and_rechecks_runtime_boundary() -> None:
    promotion = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        evidence = vault / "raw-sources/converted/evidence.md"
        evidence.parent.mkdir(parents=True)
        evidence.write_text("fact\n", encoding="utf-8")
        target = vault / "wiki/entities/Project.md"
        target.parent.mkdir(parents=True)
        target.write_text("old\n", encoding="utf-8")
        proposal = promotion.create_proposal(
            vault_root=vault, runtime_root=runtime, kind="wiki_reconcile", agent_id="agent",
            changes=[promotion.ChangeSpec("wiki/entities/Project.md", "new\n")],
            evidence=[promotion.Evidence("raw-sources/converted/evidence.md", 1, "fact")], risk="test", verification=["lint"],
        )
        outside = root / "outside.txt"
        outside.write_text("unchanged\n", encoding="utf-8")
        temporary = target.with_name(target.name + f".{proposal['proposal_id']}.tmp")
        temporary.symlink_to(outside)
        promotion.approve_proposal(runtime_root=runtime, proposal_id=proposal["proposal_id"], operator_approved=True)
        promotion.apply_proposal(vault_root=vault, runtime_root=runtime, proposal_id=proposal["proposal_id"], operator_approved=True)
        assert outside.read_text(encoding="utf-8") == "unchanged\n"
        assert target.read_text(encoding="utf-8") == "new\n"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        evidence = vault / "raw-sources/converted/evidence.md"
        evidence.parent.mkdir(parents=True)
        evidence.write_text("fact\n", encoding="utf-8")
        target = vault / "wiki/entities/Project.md"
        target.parent.mkdir(parents=True)
        target.write_text("old\n", encoding="utf-8")
        proposal = promotion.create_proposal(
            vault_root=vault, runtime_root=runtime, kind="wiki_reconcile", agent_id="agent",
            changes=[promotion.ChangeSpec("wiki/entities/Project.md", "new\n")],
            evidence=[promotion.Evidence("raw-sources/converted/evidence.md", 1, "fact")], risk="test", verification=["lint"],
        )
        promotion.approve_proposal(runtime_root=runtime, proposal_id=proposal["proposal_id"], operator_approved=True)
        inside = vault / "runtime-copy"
        shutil.copytree(runtime, inside)
        try:
            promotion.apply_proposal(vault_root=vault, runtime_root=inside, proposal_id=proposal["proposal_id"], operator_approved=True)
        except promotion.ProposalError as exc:
            assert "runtime" in str(exc)
        else:
            raise AssertionError("apply must reject runtime state inside the vault")
        assert target.read_text(encoding="utf-8") == "old\n"


if __name__ == "__main__":
    test_create_proposal_preserves_canonical_files_and_records_exact_change()
    test_apply_rejects_missing_operator_approval()
    test_approved_apply_updates_target_and_appends_lifecycle()
    test_reject_marks_lifecycle_without_touching_canonical_files()
    test_cli_supports_show_approve_and_apply_with_approval_gate()
    test_default_runtime_root_is_outside_vault_and_honors_override()
    test_stale_target_aborts_every_canonical_change()
    test_proposal_id_is_strict_and_approval_cannot_be_rebound()
    test_invalid_expiry_is_rejected_at_creation()
    test_runtime_inside_vault_is_rejected()
    test_apply_normalizes_raw_and_private_policy_paths()
    test_apply_uses_exclusive_temporary_files_and_rechecks_runtime_boundary()
    print("promotion tests passed")
