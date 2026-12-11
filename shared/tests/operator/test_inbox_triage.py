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


def test_buckets_cover_every_state() -> None:
    triage = load("inbox_triage")
    intake = load("raw_intake")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        inbox = root / INBOX
        write(inbox / "fresh.md", "fresh")
        write(inbox / "empty.pdf", b"")
        write(inbox / "movie.xyz", "?")
        for name in ("noconv.md", "nosum.md", "done.md"):
            write(inbox / name, name)
        write(inbox / "clash.md", "new content")
        rows = []
        for name in ("noconv.md", "nosum.md", "done.md"):
            sha = intake.sha256(inbox / name)
            stem = name[:-3]
            rows.append({"source_id": f"sha256:{sha}", "source_filename": name, "sha256": sha,
                         "converted_path": f"raw-sources/converted/{stem}.md",
                         "wiki_summary_path": f"wiki/summaries/summary-{stem}.md"})
        rows.append({"source_id": "sha256:" + "0" * 64, "source_filename": "clash.md", "sha256": "0" * 64})
        write(root / MANIFEST, "".join(json.dumps(r) + "\n" for r in rows))
        write(root / "raw-sources/converted/nosum.md", "c")
        write(root / "raw-sources/converted/done.md", "c")
        write(root / "wiki/summaries/summary-done.md", "s")
        before = (root / MANIFEST).read_bytes()
        report = triage.run(root)
        got = {Path(r["local_cache_path"]).name: r["bucket"] for r in report["rows"]}
        assert got == {
            "fresh.md": "needs_intake", "empty.pdf": "blocked_zero_byte", "movie.xyz": "unsupported",
            "noconv.md": "needs_conversion", "nosum.md": "needs_summary", "done.md": "done", "clash.md": "conflict",
        }, got
        assert len(report["blockers"]) == 2 and len(report["warnings"]) == 1
        assert all(r["next"] for r in report["rows"])
        assert (root / MANIFEST).read_bytes() == before, "triage must not write"


if __name__ == "__main__":
    test_buckets_cover_every_state()
    print("inbox_triage tests passed")
