#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())


def load_module(name: str):
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build_vault(root: Path, mod) -> Path:
    vault = root / "vault"
    for d in mod.SETUP_DIRS:
        (vault / d).mkdir(parents=True, exist_ok=True)
    for s in mod.REQUIRED_SCRIPTS:
        write(vault / "12-shared/scripts" / s, "")
    for s in mod.REQUIRED_GRAPH:
        write(vault / "12-shared/graph" / s, "")
    write(vault / "wiki/AGENTS.md", "rules")
    for f in mod.PRIVATE_FILES:
        write(vault / "12-agent" / f, "")
    write(vault / "12-shared/memory_decisions.md", "")
    write(vault / "12-shared/memory_routing.json", json.dumps({"agents": {"agent": {}}}))
    return vault


def test_ready_vault_has_no_blockers_and_writes_nothing() -> None:
    mod = load_module("operator_readiness")
    with tempfile.TemporaryDirectory() as tmp:
        vault = build_vault(Path(tmp), mod)
        runtime = Path(tmp) / "runtime"
        before = sorted(p.as_posix() for p in Path(tmp).rglob("*"))
        report = mod.readiness_report(vault, "agent", runtime)
        assert report["blockers"] == [], report["blockers"]
        assert not runtime.exists()
        assert sorted(p.as_posix() for p in Path(tmp).rglob("*")) == before


def test_missing_pieces_and_runtime_inside_vault_are_reported() -> None:
    mod = load_module("operator_readiness")
    with tempfile.TemporaryDirectory() as tmp:
        vault = build_vault(Path(tmp), mod)
        (vault / "12-shared/scripts/promotion.py").unlink()
        (vault / "12-agent/memory_active.md").unlink()
        write(vault / "12-shared/memory_routing.json", json.dumps({"agents": {}}))
        report = mod.readiness_report(vault, "agent", vault / "rt")
        text = " ".join(report["blockers"])
        assert "core scripts" in text and "promotion.py" in text
        assert "runtime root outside vault" in text
        warn = " ".join(report["warnings"])
        assert "memory_active.md" in warn and "routing registration" in warn
        out = StringIO()
        with redirect_stdout(out):
            code = mod.main(["--vault", str(vault), "--agent", "agent", "--runtime-root", str(vault / "rt")])
        assert code == 1


def test_missing_vault_and_agent_are_blockers() -> None:
    mod = load_module("operator_readiness")
    with tempfile.TemporaryDirectory() as tmp:
        assert any("vault exists" in b for b in mod.readiness_report(Path(tmp) / "nope", "agent", Path(tmp) / "rt")["blockers"])
        vault = build_vault(Path(tmp), mod)
        assert any("agent id" in b for b in mod.readiness_report(vault, "", Path(tmp) / "rt")["blockers"])


if __name__ == "__main__":
    test_ready_vault_has_no_blockers_and_writes_nothing()
    test_missing_pieces_and_runtime_inside_vault_are_reported()
    test_missing_vault_and_agent_are_blockers()
    print("operator_readiness tests passed")
