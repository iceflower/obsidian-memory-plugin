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


def test_plan_writes_nothing_and_apply_needs_approval() -> None:
    mod = load("raw_inbox_import")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        write(root / INBOX / "note.md", "hello")
        report = mod.plan(root)
        assert len(report["items"]) == 1 and report["items"][0]["write_converted"]
        assert not (root / MANIFEST).exists() and not (root / "raw-sources/converted").exists()
        os.environ.pop("MEMORY_OPERATOR_APPROVED", None)
        try:
            mod.apply(root)
        except mod.ImportError_ as exc:
            assert "MEMORY_OPERATOR_APPROVED" in str(exc)
        else:
            raise AssertionError("apply without approval must fail")


def test_apply_writes_manifest_and_text_conversions_without_touching_raw() -> None:
    mod = load("raw_inbox_import")
    intake = load("raw_intake")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        inbox = root / INBOX
        write(inbox / "note.md", "hello")
        write(inbox / "page.html", "<html><script>x()</script><p>Para one</p><p>Two &amp; three</p></html>")
        write(inbox / "paper.pdf", b"%PDF-1.4 fake")
        write(root / "raw-sources/converted/note.md", "already here")
        raw_before = {p.name: p.read_bytes() for p in inbox.iterdir()}
        os.environ["MEMORY_OPERATOR_APPROVED"] = "1"
        try:
            report = mod.apply(root)
        finally:
            os.environ.pop("MEMORY_OPERATOR_APPROVED", None)
        assert report["manifest_rows_appended"] == 3
        assert report["converted_written"] == ["raw-sources/converted/page.md"], report["converted_written"]
        html = (root / "raw-sources/converted/page.md").read_text(encoding="utf-8")
        assert "source_sha256:" in html and "Para one" in html and "Two & three" in html and "x()" not in html
        assert (root / "raw-sources/converted/note.md").read_text() == "already here", "existing converted must not be overwritten"
        assert {p.name: p.read_bytes() for p in inbox.iterdir()} == raw_before, "RAW must stay untouched"
        assert all(r["status"] == "known" for r in intake.scan(root, [inbox]))


def test_conflict_aborts_whole_batch() -> None:
    mod = load("raw_inbox_import")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        write(root / INBOX / "ok.md", "ok")
        write(root / INBOX / "clash.md", "new")
        write(root / MANIFEST, json.dumps({"source_id": "sha256:" + "1" * 64, "source_filename": "clash.md", "sha256": "1" * 64}) + "\n")
        before = (root / MANIFEST).read_bytes()
        os.environ["MEMORY_OPERATOR_APPROVED"] = "1"
        try:
            mod.apply(root)
        except mod.ImportError_ as exc:
            assert "conflict" in str(exc)
        else:
            raise AssertionError("conflict must abort")
        finally:
            os.environ.pop("MEMORY_OPERATOR_APPROVED", None)
        assert (root / MANIFEST).read_bytes() == before
        assert not (root / "raw-sources/converted/ok.md").exists()


if __name__ == "__main__":
    test_plan_writes_nothing_and_apply_needs_approval()
    test_apply_writes_manifest_and_text_conversions_without_touching_raw()
    test_conflict_aborts_whole_batch()
    print("raw_inbox_import tests passed")
