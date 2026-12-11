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


def build(root: Path, intake) -> str:
    raw = root / INBOX / "a.md"
    write(raw, "alpha")
    sha = intake.sha256(raw)
    row = {"source_id": f"sha256:{sha}", "source_filename": "a.md", "sha256": sha, "local_cache_path": f"{INBOX}/a.md",
           "source_availability": intake.SOURCE_AVAILABILITY, "archive_status": "local_verified",
           "converted_path": "raw-sources/converted/a.md"}
    write(root / MANIFEST, json.dumps(row) + "\n")
    write(root / "raw-sources/converted/a.md", f'---\nsource_sha256: "{sha}"\n---\n\nalpha\n')
    write(root / "wiki/summaries/summary-a.md", f"---\nsource_sha256: {sha}\n---\n")
    return sha


def test_clean_vault_has_no_findings() -> None:
    mod = load("raw_provenance")
    intake = load("raw_intake")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        build(root, intake)
        report = mod.run(root)
        assert report["blockers"] == [] and report["warnings"] == [], report


def test_detects_hash_drift_missing_frontmatter_and_unknown_summary() -> None:
    mod = load("raw_provenance")
    intake = load("raw_intake")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        build(root, intake)
        write(root / INBOX / "a.md", "changed")
        write(root / "raw-sources/converted/b.md", "no frontmatter")
        write(root / "wiki/summaries/summary-x.md", "---\nsource_sha256: " + "9" * 64 + "\n---\n")
        report = mod.run(root)
        issues = " | ".join(b["issue"] for b in report["blockers"])
        assert "hash differs" in issues and "no source_sha256" in issues, issues
        assert any("summary" in w["issue"] for w in report["warnings"])
        assert not any("hash differs" in b["issue"] for b in mod.run(root, hash_files=False)["blockers"])
        (root / INBOX / "a.md").unlink()
        assert any("RAW missing" in b["issue"] for b in mod.run(root, hash_files=False)["blockers"])


def test_other_device_rows_are_warnings() -> None:
    mod = load("raw_provenance")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        row = {"source_id": "sha256:" + "2" * 64, "source_filename": "z.pdf", "sha256": "2" * 64, "local_cache_path": f"{INBOX}/z.pdf",
               "source_availability": "local_some-other-device", "archive_status": "local_verified"}
        write(root / MANIFEST, json.dumps(row) + "\n")
        report = mod.run(root)
        assert report["blockers"] == [] and len(report["warnings"]) == 1


def test_abbreviated_hash_is_warning_not_blocker() -> None:
    mod = load("raw_provenance")
    intake = load("raw_intake")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        sha = build(root, intake)
        write(root / "raw-sources/converted/a.md", f'---\nsource_sha256: "{sha[:12]}"\n---\n')
        report = mod.run(root)
        assert report["blockers"] == [], report["blockers"]
        assert any("abbreviated" in w["issue"] for w in report["warnings"])


if __name__ == "__main__":
    test_clean_vault_has_no_findings()
    test_detects_hash_drift_missing_frontmatter_and_unknown_summary()
    test_other_device_rows_are_warnings()
    test_abbreviated_hash_is_warning_not_blocker()
    print("raw_provenance tests passed")
