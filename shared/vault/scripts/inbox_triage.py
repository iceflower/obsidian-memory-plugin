#!/usr/bin/env python3
"""Read-only triage of the RAW inbox before INGEST.

Every file under `raw-sources/00 RAW INBOX` (or the given PATHs) lands in one bucket:

  needs_intake       new file (not in the provenance manifest) with a known converter
  needs_conversion   in the manifest, but its converted_path does not exist yet
  needs_summary      converted Markdown exists, wiki_summary_path does not
  done               converted Markdown and wiki summary both exist
  conflict           same filename as a manifest row, different hash (never ingest/overwrite)
  blocked_zero_byte  empty file
  unsupported        new file whose extension has no converter

Each row carries a suggested next command. Nothing is written.

Import API: `run(root, paths=None) -> dict` with keys rows, counts, blockers, warnings.

Usage:
  python3 12-shared/scripts/inbox_triage.py [PATH ...] [--json] [--limit N]
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections import Counter
from pathlib import Path

import multimodal_ingest
import raw_intake
from _operator_utils import markdown_table, vault_root

INBOX = Path("raw-sources/00 RAW INBOX")
# multimodal_ingest converters plus plain-text HTML handled by raw_inbox_import.
CONVERTIBLE = set(multimodal_ingest.SOURCE_TYPES) | {".html", ".htm"}
BUCKETS = ["needs_intake", "needs_conversion", "needs_summary", "done", "conflict", "blocked_zero_byte", "unsupported"]


def _next_command(bucket: str, row: dict) -> str:
    path = row.get("local_cache_path", "")
    if bucket == "needs_intake":
        return f"op raw_inbox_import plan '{path}'"
    if bucket == "needs_conversion":
        suffix = Path(path).suffix.lower()
        if suffix == ".pdf":
            return "op pdf_conversion_plan"
        if suffix in multimodal_ingest.SOURCE_TYPES:
            allow_root = Path(path).parent.as_posix()
            return f"op multimodal_ingest {shlex.quote(path)} --allow {shlex.quote(allow_root)}"
        return f"op raw_inbox_import plan '{path}'"
    if bucket == "needs_summary":
        return f"INGEST: read {row.get('converted_path', '')} and write {row.get('wiki_summary_path', '')}"
    if bucket in ("conflict", "blocked_zero_byte"):
        return "report to the user; move to raw-sources/quarantine/ only with approval"
    if bucket == "unsupported":
        return "convert manually or skip; no converter for this extension"
    return "-"


def classify(root: Path, scanned: dict, manifest: dict[str, dict]) -> dict:
    status = scanned["status"]
    row = dict(scanned)
    if status in ("conflict", "blocked_zero_byte"):
        bucket = status
    elif status == "new":
        bucket = "needs_intake" if Path(scanned["source_filename"]).suffix.lower() in CONVERTIBLE else "unsupported"
    else:
        known = manifest.get(scanned["source_id"], {})
        row["converted_path"] = known.get("converted_path") or scanned["converted_path"]
        row["wiki_summary_path"] = known.get("wiki_summary_path") or scanned["wiki_summary_path"]
        if not (root / row["converted_path"]).exists():
            bucket = "needs_conversion"
        elif not row["wiki_summary_path"] or not (root / row["wiki_summary_path"]).exists():
            bucket = "needs_summary"
        else:
            bucket = "done"
    row["bucket"] = bucket
    row["next"] = _next_command(bucket, row)
    return row


def run(root: Path, paths: list[Path] | None = None) -> dict:
    root = Path(root).expanduser().resolve()
    targets = paths or [INBOX]
    manifest = raw_intake.load_manifest(root)
    rows = [classify(root, item, manifest) for item in raw_intake.scan(root, targets)]
    counts = Counter(row["bucket"] for row in rows)
    blockers = [
        {"item": row["local_cache_path"], "issue": row["bucket"]}
        for row in rows if row["bucket"] in ("conflict", "blocked_zero_byte")
    ]
    warnings = [{"item": row["local_cache_path"], "issue": "unsupported"} for row in rows if row["bucket"] == "unsupported"]
    return {
        "mode": "read-only",
        "vault": str(root),
        "rows": rows,
        "counts": {bucket: counts.get(bucket, 0) for bucket in BUCKETS},
        "blockers": blockers,
        "warnings": warnings,
    }


def render_md(report: dict, limit: int) -> str:
    lines = ["# RAW inbox triage (read-only)", "", f"- vault: `{report['vault']}`", ""]
    lines.append(markdown_table(["bucket", "count"], [[b, report["counts"][b]] for b in BUCKETS]))
    for bucket in BUCKETS:
        if bucket == "done":
            continue
        items = [r for r in report["rows"] if r["bucket"] == bucket]
        if not items:
            continue
        lines += ["", f"## {bucket} ({len(items)})", ""]
        lines.append(markdown_table(["file", "type", "size", "next"], [[r["local_cache_path"], r["source_type"], r["size_bytes"], r["next"]] for r in items[:limit]]))
        if len(items) > limit:
            lines.append(f"\n({len(items) - limit} more not shown; use --json or --limit)")
    lines += ["", "Read-only report. Nothing was written."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--limit", type=int, default=50, help="rows shown per bucket in Markdown output")
    args = ap.parse_args(argv)
    report = run(Path(args.vault), [Path(p).expanduser() for p in args.paths] or None)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report, args.limit))
    return 0


if __name__ == "__main__":
    sys.exit(main())
