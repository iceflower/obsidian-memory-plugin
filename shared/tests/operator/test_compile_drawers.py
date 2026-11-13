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


DRAWER = """---
title: "Alpha Session"
type: drawer
created: 2026-11-12
updated: 2026-11-12
session_date: 2026-11-12
agent_id: "{agent}"
compiled: {compiled}
wings_updated: []
wing_target: "wiki/wings/project-alpha.md"
status: locked
---

## What Was Done
- Alpha migration finished.

## Decisions Made
- Keep the rollout approval-gated.
"""


def drawer(agent: str = "agent", compiled: str = "false") -> str:
    return DRAWER.replace("{agent}", agent).replace("{compiled}", compiled)


def test_list_reports_uncompiled_drawers_with_eligibility() -> None:
    mod = load_module("compile_drawers")
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime = Path(tmp) / "vault", Path(tmp) / "runtime"
        write(vault / "wiki/drawers/drawer-a.md", drawer())
        write(vault / "wiki/drawers/drawer-b.md", drawer(compiled="true"))
        write(vault / "wiki/drawers/drawer-c.md", drawer(agent="other"))
        write(vault / "wiki/drawers/notes.md", "---\ntype: summary\n---\n")
        report = mod.list_candidates(vault, runtime, "agent")
        assert report["compiled"] == 1
        by = {c["drawer"]: c for c in report["candidates"]}
        assert set(by) == {"wiki/drawers/drawer-a.md", "wiki/drawers/drawer-c.md"}
        assert by["wiki/drawers/drawer-a.md"]["eligible"]
        assert by["wiki/drawers/drawer-a.md"]["wing_target"] == "wiki/wings/project-alpha.md"
        assert not by["wiki/drawers/drawer-c.md"]["eligible"]
        assert "other" in by["wiki/drawers/drawer-c.md"]["reason"]


def test_propose_creates_runtime_proposal_and_leaves_vault_unchanged() -> None:
    mod = load_module("compile_drawers")
    with tempfile.TemporaryDirectory() as tmp:
        vault, runtime = Path(tmp) / "vault", Path(tmp) / "runtime"
        source = vault / "wiki/drawers/drawer-a.md"
        write(source, drawer())
        before = source.read_bytes()
        proposal = mod.propose(vault, runtime, "wiki/drawers/drawer-a.md", "agent")
        assert proposal["kind"] == "memory_consolidate"
        assert source.read_bytes() == before
        assert not (vault / "wiki/wings/project-alpha.md").exists()
        report = mod.list_candidates(vault, runtime, "agent")
        candidate = report["candidates"][0]
        assert not candidate["eligible"]
        assert candidate["proposals"][0]["status"] == "pending"


def test_propose_rejects_non_drawer_sources_and_vault_runtime() -> None:
    mod = load_module("compile_drawers")
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        write(vault / "wiki/drawers/drawer-a.md", drawer())
        write(vault / "12-agent/session-drafts/draft-x.md", "---\ntype: session-draft\nstatus: draft\n---\n")
        for source, runtime in [("12-agent/session-drafts/draft-x.md", Path(tmp) / "rt"), ("wiki/drawers/drawer-a.md", vault / "rt")]:
            try:
                mod.propose(vault, runtime, source, "agent")
            except (mod.memory_consolidate.ConsolidationError, mod.promotion.ProposalError):
                pass
            else:
                raise AssertionError(f"expected rejection for {source}")


def test_cli_list_json() -> None:
    mod = load_module("compile_drawers")
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        write(vault / "wiki/drawers/drawer-a.md", drawer())
        out = StringIO()
        with redirect_stdout(out):
            code = mod.main(["list", "--vault", str(vault), "--runtime-root", str(Path(tmp) / "rt"), "--agent-id", "agent", "--json"])
        assert code == 0
        assert json.loads(out.getvalue())["candidates"][0]["eligible"]


if __name__ == "__main__":
    test_list_reports_uncompiled_drawers_with_eligibility()
    test_propose_creates_runtime_proposal_and_leaves_vault_unchanged()
    test_propose_rejects_non_drawer_sources_and_vault_runtime()
    test_cli_list_json()
    print("compile_drawers tests passed")
