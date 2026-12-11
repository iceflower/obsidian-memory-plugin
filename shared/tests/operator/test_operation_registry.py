#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
SCRIPT = ROOT / "operation_registry.py"
SCRIPTS_DIR = SCRIPT.parent


def load_module():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("operation_registry", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_registry_validates_without_issues() -> None:
    registry = load_module()
    assert registry.validate_registry() == []


def test_mutating_operations_require_approval() -> None:
    registry = load_module()
    for operation in registry.OPERATIONS:
        if operation.mode == "mutating":
            assert operation.approval_required, operation.name


def test_read_only_operations_do_not_require_approval() -> None:
    registry = load_module()
    for operation in registry.OPERATIONS:
        if operation.mode == "read_only":
            assert not operation.approval_required, operation.name


def test_promotion_memory_activity_and_ingest_operations_are_registered() -> None:
    registry = load_module()
    operations = {item.name: item for item in registry.OPERATIONS}
    for name in ["promotion", "wiki_reconcile", "wiki_promote", "memory_consolidate", "memory_activity", "multimodal_ingest"]:
        assert name in operations, name
        assert operations[name].mode == "mutating"
        assert operations[name].approval_required
    assert "memory_recall" in operations
    assert operations["memory_recall"].mode == "read_only"
    assert not operations["memory_recall"].approval_required


def test_every_operation_has_an_existing_backend() -> None:
    registry = load_module()
    assert registry.backend_issues() == []
    names = {item.name for item in registry.OPERATIONS}
    for name in ["inbox_triage", "raw_inbox_import", "compile_drawers", "graph_review", "session_registry",
                 "operator_readiness", "pdf_conversion_plan", "raw_provenance", "git_raw_guard", "memory_gates",
                 "script_auditor", "next-best-tests", "check-all", "vault_lock", "auto_apply"]:
        assert name in names, name
    for item in registry.OPERATIONS:
        assert "assets/operator/" not in " ".join(item.verification), item.name


def test_missing_backend_is_reported() -> None:
    registry = load_module()
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        issues = registry.backend_issues(Path(tmp))
        assert any("wiki_lint: backend script not found" in issue for issue in issues)


if __name__ == "__main__":
    test_registry_validates_without_issues()
    test_mutating_operations_require_approval()
    test_read_only_operations_do_not_require_approval()
    test_promotion_memory_activity_and_ingest_operations_are_registered()
    test_every_operation_has_an_existing_backend()
    test_missing_backend_is_reported()
    print("operation_registry tests passed")
