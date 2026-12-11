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
SCRIPTS_DIR = ROOT
MANIFEST = "raw-sources/provenance/raw-local-manifest.jsonl"
INBOX = "raw-sources/00 RAW INBOX"


def load(name: str):
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.write_bytes(data)


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def test_skips_outside_git() -> None:
    mod = load("git_raw_guard")
    with tempfile.TemporaryDirectory() as tmp:
        report = mod.run(Path(tmp))
        assert report["skipped"] and report["blockers"] == []


def test_blocks_staged_raw_binaries_and_artifacts() -> None:
    mod = load("git_raw_guard")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        git(root, "init", "-q")
        write(root / "raw-sources/pdfs/x.pdf", b"%PDF")
        write(root / INBOX / "doc.docx", b"PK")
        write(root / INBOX / "ok.md", "text is fine")
        write(root / "raw-sources/quarantine/bad.md", "q")
        write(root / "12-shared/graph/graphify-out/graph.json", "{}")
        write(root / "big.bin", b"0" * (2 * 1024 * 1024))
        write(root / "12-other-agent/memory_active.md", "x")
        write(root / "12-me/memory_active.md", "x")
        write(root / "wiki/page.md", "fine")
        git(root, "add", "-A")
        report = mod.run(root, max_mb=1, agent_id="me")
        blocked = {b["path"] for b in report["blockers"]}
        assert blocked == {"raw-sources/pdfs/x.pdf", f"{INBOX}/doc.docx", "raw-sources/quarantine/bad.md",
                           "12-shared/graph/graphify-out/graph.json", "big.bin"}, blocked
        assert [w["path"] for w in report["warnings"]] == ["12-other-agent/memory_active.md"], report["warnings"]
        git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x", "--no-verify")
        assert mod.run(root, agent_id="me")["checked"] == 0, "nothing staged after commit"
        assert len(mod.run(root, tracked=True, max_mb=1, agent_id="me")["blockers"]) == 5


def test_tracked_detects_raw_binary_in_git_subdirectory_vault() -> None:
    mod = load("git_raw_guard")
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        vault = repo / "nested/vault"
        vault.mkdir(parents=True)
        git(repo, "init", "-q")
        write(vault / "raw-sources/pdfs/x.pdf", b"%PDF")
        git(repo, "add", "-A")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "subvault", "--no-verify")
        report = mod.run(vault, tracked=True, agent_id="me")
        blocked = {b["path"] for b in report["blockers"]}
        assert "raw-sources/pdfs/x.pdf" in blocked, report


if __name__ == "__main__":
    test_skips_outside_git()
    test_blocks_staged_raw_binaries_and_artifacts()
    test_tracked_detects_raw_binary_in_git_subdirectory_vault()
    print("git_raw_guard tests passed")
