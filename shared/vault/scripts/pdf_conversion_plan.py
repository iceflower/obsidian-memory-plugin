#!/usr/bin/env python3
"""Dry-run PDF conversion backlog. Never converts anything.

Finds PDFs under `raw-sources/pdfs` and `raw-sources/00 RAW INBOX`, and for each one
reports its manifest status, whether the converted Markdown exists, the page count
(via `pdfinfo`, when installed) and the planned `pdftotext -layout` command.

Without hashing (`--no-hash`) the manifest status is matched by filename only.

Import API: `run(root, pdftotext=None, pdfinfo=None, hash_files=True) -> dict`
with keys rows, counts, blockers, warnings, tools.

Usage:
  python3 12-shared/scripts/pdf_conversion_plan.py [--json] [--no-hash] [--pdftotext P] [--pdfinfo P] [--limit N]
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import raw_intake
from _operator_utils import markdown_table, rel, vault_root

PDF_DIRS = [Path("raw-sources/pdfs"), Path("raw-sources/00 RAW INBOX")]


def _pdf_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for d in PDF_DIRS:
        base = root / d
        if base.is_dir():
            out.extend(p for p in sorted(base.rglob("*")) if p.is_file() and p.suffix.lower() == ".pdf" and not p.name.startswith("."))
    return out


def page_count(pdfinfo: str | None, path: Path) -> int | None:
    if not pdfinfo:
        return None
    try:
        done = subprocess.run([pdfinfo, str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"^Pages:\s+(\d+)", done.stdout, re.M)
    return int(m.group(1)) if m else None


def run(root: Path, pdftotext: str | None = None, pdfinfo: str | None = None, hash_files: bool = True) -> dict:
    root = Path(root).expanduser().resolve()
    pdftotext_path = shutil.which(pdftotext or "pdftotext")
    pdfinfo_path = shutil.which(pdfinfo or "pdfinfo")
    manifest = raw_intake.load_manifest(root)
    by_name: dict[str, dict] = {}
    for row in manifest.values():
        sname = row.get("source_filename", "")
        if sname:
            by_name[sname] = row
        digest = row.get("sha256", "")
        if digest and sname:
            by_name[f"{digest}-{sname}"] = row
    files = _pdf_files(root)
    scanned: dict[str, dict] = {}
    if hash_files and files:
        for item in raw_intake.scan(root, files):
            scanned[item["local_cache_path"]] = item
    rows = []
    for path in files:
        r = rel(path, root)
        if hash_files:
            item = scanned[r]
            status = item["status"]
            known = manifest.get(item["source_id"], {})
            converted = known.get("converted_path") or item["converted_path"]
        else:
            known = by_name.get(path.name, {})
            status = "known_by_name" if known else "not_in_manifest"
            converted = known.get("converted_path") or f"raw-sources/converted/{raw_intake.slugify(path.name)}.md"
        converted_exists = (root / converted).exists()
        needs = not converted_exists and status not in ("conflict", "blocked_zero_byte")
        rows.append({
            "pdf": r,
            "status": status,
            "converted_path": converted,
            "converted_exists": converted_exists,
            "needs_conversion": needs,
            "pages": page_count(pdfinfo_path, path) if needs else None,
            "command": f"{shlex.quote(pdftotext_path or 'pdftotext')} -layout {shlex.quote(r)} -" if needs else "",
        })
    blockers = [{"item": x["pdf"], "issue": x["status"]} for x in rows if x["status"] in ("conflict", "blocked_zero_byte")]
    warnings = []
    pending = [x for x in rows if x["needs_conversion"]]
    if pending and not pdftotext_path:
        warnings.append({"item": "pdftotext", "issue": f"not installed; {len(pending)} PDF(s) cannot be converted"})
    counts = {
        "pdfs": len(rows),
        "needs_conversion": len(pending),
        "converted": sum(1 for x in rows if x["converted_exists"]),
        "pages_pending": sum(x["pages"] or 0 for x in pending),
    }
    return {
        "mode": "dry-run",
        "vault": str(root),
        "tools": {"pdftotext": pdftotext_path or "", "pdfinfo": pdfinfo_path or ""},
        "hashed": hash_files,
        "rows": rows,
        "counts": counts,
        "blockers": blockers,
        "warnings": warnings,
    }


def render_md(report: dict, limit: int) -> str:
    c = report["counts"]
    lines = [
        "# PDF conversion plan (dry-run)", "",
        f"- vault: `{report['vault']}`",
        f"- pdftotext: `{report['tools']['pdftotext'] or 'missing'}` · pdfinfo: `{report['tools']['pdfinfo'] or 'missing'}`",
        f"- PDFs {c['pdfs']} · converted {c['converted']} · needs conversion {c['needs_conversion']} · pending pages {c['pages_pending']}",
    ]
    for w in report["warnings"] + report["blockers"]:
        lines.append(f"- ⚠ {w['item']}: {w['issue']}")
    pending = [x for x in report["rows"] if x["needs_conversion"]]
    if pending:
        lines += ["", markdown_table(["pdf", "status", "pages", "converted_path", "command"], [[x["pdf"], x["status"], x["pages"] or "", x["converted_path"], x["command"]] for x in pending[:limit]])]
        if len(pending) > limit:
            lines.append(f"\n({len(pending) - limit} more not shown)")
    lines += ["", "Dry-run only. Write the output to converted_path with source frontmatter (source_sha256 etc.), then `raw_intake record`."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--pdftotext")
    ap.add_argument("--pdfinfo")
    ap.add_argument("--no-hash", action="store_true", help="match manifest by filename instead of hashing every PDF")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--limit", type=int, default=100)
    args = ap.parse_args(argv)
    report = run(Path(args.vault), args.pdftotext, args.pdfinfo, hash_files=not args.no_hash)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report, args.limit))
    return 0


if __name__ == "__main__":
    sys.exit(main())
