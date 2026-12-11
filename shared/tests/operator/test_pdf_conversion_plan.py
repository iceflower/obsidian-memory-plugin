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


def test_plan_lists_unconverted_pdfs_only() -> None:
    mod = load("pdf_conversion_plan")
    intake = load("raw_intake")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        write(root / "raw-sources/pdfs/a/one.pdf", b"%PDF one")
        write(root / INBOX / "two.pdf", b"%PDF two")
        write(root / INBOX / "note.md", "not a pdf")
        sha = intake.sha256(root / INBOX / "two.pdf")
        write(root / MANIFEST, json.dumps({"source_id": f"sha256:{sha}", "source_filename": "two.pdf", "sha256": sha, "converted_path": "raw-sources/converted/two.md"}) + "\n")
        write(root / "raw-sources/converted/two.md", "done")
        for hashed in (True, False):
            report = mod.run(root, pdftotext="definitely-missing-pdftotext", pdfinfo="definitely-missing-pdfinfo", hash_files=hashed)
            assert report["counts"]["pdfs"] == 2 and report["counts"]["needs_conversion"] == 1, report["counts"]
            pending = [r for r in report["rows"] if r["needs_conversion"]]
            assert pending[0]["pdf"].endswith("one.pdf") and "-layout" in pending[0]["command"]
            assert report["warnings"] and "pdftotext" in report["warnings"][0]["item"]
        assert not (root / "raw-sources/converted/one.md").exists()


if __name__ == "__main__":
    test_plan_lists_unconverted_pdfs_only()
    print("pdf_conversion_plan tests passed")
