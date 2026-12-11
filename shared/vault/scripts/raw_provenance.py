#!/usr/bin/env python3
"""Verify the RAW provenance manifest against RAW files, converted Markdown and summaries.

Blockers:
  - a `local_verified` manifest row for THIS device whose local_cache_path is missing
    or whose sha256 no longer matches (hash check skipped with --no-hash)
  - a converted Markdown file without `source_sha256` frontmatter
  - a converted file referenced by the manifest whose source_sha256 differs from the row
Warnings:
  - a `local_verified` row recorded on another device (RAW is not expected here)
  - a converted file whose source_sha256 is an abbreviated (12+ char) prefix of the manifest hash
  - a converted file whose source_sha256 is not in the manifest
  - a wiki summary whose source_sha256 is not in the manifest

The newest manifest row per source_id wins. Read-only.

Import API: `run(root, hash_files=True) -> dict` with keys blockers, warnings, counts.

Usage:
  python3 12-shared/scripts/raw_provenance.py [--json] [--no-hash] [--advisory] [--limit N]
Exit 1 when blockers exist (0 with --advisory).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import raw_intake
from _operator_utils import FRONTMATTER_RE, markdown_table, read_text, rel, vault_root

CONVERTED = Path("raw-sources/converted")
SUMMARIES = Path("wiki/summaries")


def frontmatter_value(text: str, key: str) -> str:
    m = FRONTMATTER_RE.match(text)
    if not m:
        return ""
    v = re.search(rf"^{re.escape(key)}:[ \t]*(.*)$", m.group(1), re.M)
    return v.group(1).strip().strip('"').strip("'") if v else ""


def _head(path: Path, size: int = 8192) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as handle:
            text = handle.read(size)
            if text.startswith("---") and not FRONTMATTER_RE.match(text):
                text += handle.read(65536)
            return text
    except OSError:
        return ""


def _is_prefix(sha: str, candidates: set[str]) -> bool:
    """Older converted files store a 12+ char sha256 prefix; accept it when it matches."""
    sha = sha.lower()
    return len(sha) >= 12 and len(sha) < 64 and all(c in "0123456789abcdef" for c in sha) and any(c.startswith(sha) for c in candidates)


def run(root: Path, hash_files: bool = True) -> dict:
    root = Path(root).expanduser().resolve()
    manifest = raw_intake.load_manifest(root)
    shas = {row.get("sha256", "") for row in manifest.values()} - {""}
    blockers: list[dict] = []
    warnings: list[dict] = []
    here = raw_intake.source_availability()
    explicit_dev = bool(os.environ.get("OBSIDIAN_DEVICE_ID") or os.environ.get("OBSIDIAN_SOURCE_AVAILABILITY"))

    for row in manifest.values():
        if row.get("archive_status") != "local_verified":
            continue
        cache = row.get("local_cache_path", "")
        name = row.get("source_filename") or cache
        row_avail = row.get("source_availability", here)
        should_check_local = row_avail == here or (
            not explicit_dev and row_avail.startswith("local_") and bool(cache) and (root / cache).exists()
        )
        if not should_check_local:
            if cache and not (root / cache).exists():
                warnings.append({"item": name, "issue": f"RAW recorded on {row.get('source_availability')}, not present on this device"})
            continue
        path = root / cache if cache else None
        if not path or not path.is_file():
            where = " (absolute path outside the vault, e.g. unmounted external media)" if cache and Path(cache).is_absolute() else ""
            blockers.append({"item": name, "issue": f"local_verified but RAW missing{where}: {cache}"})
        elif hash_files and raw_intake.sha256(path) != row.get("sha256"):
            blockers.append({"item": name, "issue": f"RAW hash differs from manifest: {cache}"})

    by_converted: dict[str, set[str]] = {}
    for row in manifest.values():
        if row.get("converted_path") and row.get("sha256"):
            by_converted.setdefault(row["converted_path"], set()).add(row["sha256"])
    converted_count = 0
    base = root / CONVERTED
    if base.is_dir():
        for path in sorted(base.rglob("*.md")):
            converted_count += 1
            r = rel(path, root)
            sha = frontmatter_value(_head(path), "source_sha256")
            if not sha:
                blockers.append({"item": r, "issue": "converted file has no source_sha256 frontmatter"})
                continue
            expected = by_converted.get(r)
            if expected:
                if sha in expected:
                    continue
                if _is_prefix(sha, expected):
                    warnings.append({"item": r, "issue": "source_sha256 is abbreviated; store the full 64-char hash"})
                else:
                    blockers.append({"item": r, "issue": "source_sha256 differs from manifest row"})
            elif sha not in shas and not _is_prefix(sha, shas):
                warnings.append({"item": r, "issue": "source_sha256 not in manifest"})

    summary_count = 0
    sbase = root / SUMMARIES
    if sbase.is_dir():
        for path in sorted(sbase.rglob("*.md")):
            summary_count += 1
            sha = frontmatter_value(_head(path), "source_sha256")
            if sha and shas and sha not in shas and not _is_prefix(sha, shas):
                warnings.append({"item": rel(path, root), "issue": "summary source_sha256 not in manifest"})

    return {
        "mode": "read-only",
        "vault": str(root),
        "hashed": hash_files,
        "counts": {
            "manifest_sources": len(manifest),
            "converted": converted_count,
            "summaries": summary_count,
            "blockers": len(blockers),
            "warnings": len(warnings),
        },
        "blockers": blockers,
        "warnings": warnings,
    }


def render_md(report: dict, limit: int) -> str:
    c = report["counts"]
    lines = [
        "# RAW provenance check (read-only)", "",
        f"- vault: `{report['vault']}` · hashed: {report['hashed']}",
        f"- manifest sources {c['manifest_sources']} · converted {c['converted']} · summaries {c['summaries']}",
        f"- blockers {c['blockers']} · warnings {c['warnings']}",
    ]
    for title, items in (("Blockers", report["blockers"]), ("Warnings", report["warnings"])):
        if items:
            lines += ["", f"## {title} ({len(items)})", "", markdown_table(["item", "issue"], [[i["item"], i["issue"]] for i in items[:limit]])]
            if len(items) > limit:
                lines.append(f"\n({len(items) - limit} more not shown)")
    if not report["blockers"] and not report["warnings"]:
        lines += ["", "No findings."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--no-hash", action="store_true", help="only check that RAW files exist")
    ap.add_argument("--advisory", action="store_true", help="always exit 0")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--limit", type=int, default=100)
    args = ap.parse_args(argv)
    report = run(Path(args.vault), hash_files=not args.no_hash)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report, args.limit))
    return 0 if args.advisory or not report["blockers"] else 1


if __name__ == "__main__":
    sys.exit(main())
