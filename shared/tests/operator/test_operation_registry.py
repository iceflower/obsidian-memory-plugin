#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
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
    for name in ["promotion", "wiki_reconcile", "memory_consolidate", "memory_activity", "multimodal_ingest"]:
        assert name in operations, name
        assert operations[name].mode == "mutating"
        assert operations[name].approval_required
    assert "memory_recall" in operations
    assert operations["memory_recall"].mode == "read_only"
    assert not operations["memory_recall"].approval_required


if __name__ == "__main__":
    test_registry_validates_without_issues()
    test_mutating_operations_require_approval()
    test_read_only_operations_do_not_require_approval()
    test_promotion_memory_activity_and_ingest_operations_are_registered()
    print("operation_registry tests passed")
