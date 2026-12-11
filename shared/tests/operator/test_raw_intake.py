#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path


TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
SCRIPT = ROOT / "raw_intake.py"
SCRIPTS_DIR = SCRIPT.parent
MANIFEST = "raw-sources/provenance/raw-local-manifest.jsonl"


def load_module():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("raw_intake", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def statuses(results: list[dict]) -> dict[str, str]:
    return {row["source_filename"]: row["status"] for row in results}


def test_scan_classifies_new_zero_byte_known_and_conflict() -> None:
    intake = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        inbox = root / "raw-sources/00 RAW INBOX"
        write(inbox / "fresh.md", b"fresh body")
        write(inbox / "empty.pdf", b"")
        write(inbox / "known.md", b"known body")
        write(inbox / "renamed.md", b"new body with old name")
        known_sha = intake.sha256(inbox / "known.md")
        manifest_rows = [
            {"source_id": f"sha256:{known_sha}", "source_filename": "known.md", "sha256": known_sha},
            {"source_id": "sha256:" + "0" * 64, "source_filename": "renamed.md", "sha256": "0" * 64},
        ]
        write(root / MANIFEST, "".join(json.dumps(r) + "\n" for r in manifest_rows).encode())
        got = statuses(intake.scan(root, [inbox]))
        assert got == {"fresh.md": "new", "empty.pdf": "blocked_zero_byte", "known.md": "known", "renamed.md": "conflict"}, got


def test_scan_never_modifies_raw_files_and_slugifies_korean() -> None:
    intake = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        raw = root / "raw-sources/00 RAW INBOX/카파시 조사 (2026).md"
        write(raw, b"body")
        before = raw.read_bytes(), raw.stat().st_mtime_ns
        rows = intake.scan(root, [raw.parent])
        assert (raw.read_bytes(), raw.stat().st_mtime_ns) == before
        assert rows[0]["converted_path"] == "raw-sources/converted/카파시-조사-2026.md", rows[0]["converted_path"]
        assert not (root / MANIFEST).exists(), "scan alone must not write the manifest"


def test_record_appends_row_and_latest_row_wins() -> None:
    intake = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        raw = root / "raw-sources/00 RAW INBOX/a.md"
        write(raw, b"a")
        rows = intake.scan(root, [raw.parent])
        intake.append_rows(root, [{k: v for k, v in r.items() if k != "status"} for r in rows])
        sha = rows[0]["sha256"]
        intake.record(root, sha, "raw-sources/converted/a.md", "wiki/summaries/summary-a.md", None)
        lines = (root / MANIFEST).read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2, "record must append, not rewrite"
        latest = intake.load_manifest(root)[f"sha256:{sha}"]
        assert latest["wiki_summary_path"] == "wiki/summaries/summary-a.md"
        assert intake.scan(root, [raw.parent])[0]["status"] == "known"


def test_record_unknown_sha_fails() -> None:
    intake = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            intake.record(Path(tmp), "f" * 64, None, None, None)
        except SystemExit as exc:
            assert "not in manifest" in str(exc)
        else:
            raise AssertionError("record with unknown sha must fail")


if __name__ == "__main__":
    test_scan_classifies_new_zero_byte_known_and_conflict()
    test_scan_never_modifies_raw_files_and_slugifies_korean()
    test_record_appends_row_and_latest_row_wins()
    test_record_unknown_sha_fails()
    print("raw_intake tests passed")
