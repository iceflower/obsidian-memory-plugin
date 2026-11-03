#!/usr/bin/env python3
"""Read-only wiki LINT for an Obsidian Memory vault.

Checks (see wiki/AGENTS.md -> LINT):
  broken wikilinks, orphan pages, incomplete frontmatter, stale pages,
  converted markdown without summary, index drift, duplicate entities,
  provenance gaps between manifest / converted markdown / summaries.

Never writes anything. Usage:
  python3 12-shared/scripts/wiki_lint.py [--vault PATH] [--json] [--stale-days 180] [--strict]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from _operator_utils import FRONTMATTER_RE, WIKILINK_RE, markdown_table, read_text, rel, vault_root

SKIP_DIRS = {".obsidian", ".git", ".trash", "node_modules", "graphify-out"}
PAGE_FOLDERS = {
    "summaries": "summary",
    "entities": "entity",
    "concepts": "concept",
    "synthesis": "synthesis",
    "domains": "domain",
}
REQUIRED_KEYS = ["title", "type", "created", "updated", "status"]
SYSTEM_PAGES = {"index", "log", "AGENTS", "CLAUDE"}
MANIFEST = Path("raw-sources/provenance/raw-local-manifest.jsonl")


def iter_md(root: Path):
    for path in sorted(root.rglob("*.md")):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        yield path


def frontmatter(text: str) -> dict[str, str]:
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}
    out: dict[str, str] = {}
    for line in m.group(1).splitlines():
        km = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if km:
            out[km.group(1)] = km.group(2).strip().strip('"').strip("'")
    return out


def strip_code(text: str) -> str:
    text = re.sub(r"```[\s\S]*?```", "", text)
    return re.sub(r"`[^`\n]*`", "", text)


def norm_entity(name: str) -> str:
    return re.sub(r"[\s_\-.]+", "", name.lower())


def parse_date(value: str) -> dt.date | None:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value or "")
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def load_manifest(root: Path) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    path = root / MANIFEST
    for line in read_text(path).splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        key = item.get("source_id") or item.get("sha256")
        if key:
            rows[key] = item  # newest row wins
    return rows


def lint(root: Path, stale_days: int) -> dict:
    wiki = root / "wiki"
    findings: dict[str, list] = defaultdict(list)
    if not wiki.is_dir():
        return {"vault": str(root), "wiki_present": False, "findings": {}, "counts": {}}

    # Resolution targets: Obsidian resolves [[x]] by basename or by vault-relative path.
    names: set[str] = set()
    for path in root.rglob("*"):
        if path.is_file() and not any(p in SKIP_DIRS for p in path.relative_to(root).parts):
            r = path.relative_to(root).as_posix()
            names.update({path.name.lower(), path.stem.lower(), r.lower(), re.sub(r"\.md$", "", r).lower()})

    incoming: dict[str, int] = defaultdict(int)
    for path in iter_md(root):
        for target in WIKILINK_RE.findall(strip_code(read_text(path))):
            t = target.strip()
            key = Path(t).stem.lower() if "/" not in t else re.sub(r"\.md$", "", t).lower().rsplit("/", 1)[-1]
            if path.stem.lower() != key:
                incoming[key] += 1

    index_text = read_text(wiki / "index.md")
    index_links = {Path(t.strip()).stem.lower() for t in WIKILINK_RE.findall(index_text)}
    today = dt.date.today()
    entities: dict[str, list[str]] = defaultdict(list)
    summaries: list[tuple[Path, dict]] = []
    pages = 0

    for path in iter_md(wiki):
        text = read_text(path)
        fm = frontmatter(text)
        r = rel(path, root)
        stem = path.stem
        folder = path.relative_to(wiki).parts[0] if len(path.relative_to(wiki).parts) > 1 else ""

        for target in WIKILINK_RE.findall(strip_code(text)):
            t = target.strip()
            if t.lower() not in names and Path(t).name.lower() not in names and f"{t}.md".lower() not in names:
                findings["broken_wikilinks"].append({"page": r, "target": t})

        if stem in SYSTEM_PAGES and folder == "":
            continue
        pages += 1

        missing = [k for k in REQUIRED_KEYS if not fm.get(k)]
        if missing:
            findings["incomplete_frontmatter"].append({"page": r, "missing": ", ".join(missing)})
        expected = PAGE_FOLDERS.get(folder)
        if expected and fm.get("type") and fm.get("type") != expected:
            findings["incomplete_frontmatter"].append({"page": r, "missing": f"type={fm.get('type')} (folder expects {expected})"})

        if incoming.get(stem.lower(), 0) == 0:
            findings["orphans"].append({"page": r})

        updated = parse_date(fm.get("updated", ""))
        if fm.get("status") == "stale" or (updated and (today - updated).days > stale_days):
            findings["stale"].append({"page": r, "updated": fm.get("updated", ""), "status": fm.get("status", "")})

        if folder in PAGE_FOLDERS and stem.lower() not in index_links:
            findings["index_drift"].append({"page": r, "folder": folder})

        if folder == "entities":
            entities[norm_entity(stem)].append(r)
        if folder == "summaries":
            summaries.append((path, fm))

    for key, paths in entities.items():
        if len(paths) > 1:
            findings["duplicate_entities"].append({"pages": ", ".join(paths)})

    # Provenance: converted <-> summary <-> manifest
    manifest = load_manifest(root)
    summary_sources: set[str] = set()
    for path, fm in summaries:
        r = rel(path, root)
        src = fm.get("source_file", "")
        m = WIKILINK_RE.search(src)
        src_target = (m.group(1) if m else src).strip()
        if src_target:
            summary_sources.add(Path(src_target).stem.lower())
        gaps = []
        if not src_target:
            gaps.append("source_file empty")
        elif Path(src_target).stem.lower() not in names and src_target.lower() not in names:
            gaps.append(f"source_file not found: {src_target}")
        sha = fm.get("source_sha256", "")
        if sha and manifest and not any(row.get("sha256") == sha for row in manifest.values()):
            gaps.append("source_sha256 not in manifest")
        if gaps:
            findings["provenance_gaps"].append({"item": r, "gap": "; ".join(gaps)})

    for row in manifest.values():
        conv = row.get("converted_path", "")
        if conv and not (root / conv).exists():
            findings["provenance_gaps"].append({"item": MANIFEST.as_posix(), "gap": f"converted_path missing: {conv}"})
        if row.get("archive_status") == "blocked_zero_byte":
            findings["provenance_gaps"].append({"item": row.get("source_filename", "?"), "gap": "blocked_zero_byte source"})

    converted = root / "raw-sources" / "converted"
    if converted.is_dir():
        for path in iter_md(converted):
            if path.stem.lower() not in summary_sources:
                findings["converted_without_summary"].append({"converted": rel(path, root)})

    counts = {k: len(v) for k, v in findings.items()}
    return {"vault": str(root), "wiki_present": True, "pages": pages, "counts": counts, "findings": dict(findings)}


def render_md(report: dict) -> str:
    if not report["wiki_present"]:
        return f"# Wiki LINT\n\nNo `wiki/` folder in `{report['vault']}`. Run setup first."
    lines = [f"# Wiki LINT — {dt.date.today().isoformat()}", "", f"- vault: `{report['vault']}`", f"- wiki pages checked: {report['pages']}"]
    total = sum(report["counts"].values())
    lines.append(f"- findings: {total}")
    if not total:
        lines += ["", "No findings."]
    order = ["broken_wikilinks", "orphans", "incomplete_frontmatter", "stale", "converted_without_summary", "index_drift", "duplicate_entities", "provenance_gaps"]
    for key in order:
        items = report["findings"].get(key) or []
        if not items:
            continue
        headers = list(items[0].keys())
        lines += ["", f"## {key} ({len(items)})", "", markdown_table(headers, [[i.get(h, "") for h in headers] for i in items[:200]])]
    lines += ["", "Read-only report. Fix by editing wiki pages intentionally; log meaningful LINT runs in `wiki/log.md`."]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--stale-days", type=int, default=180)
    ap.add_argument("--strict", action="store_true", help="exit 1 when there are findings")
    args = ap.parse_args()
    report = lint(Path(args.vault).expanduser().resolve(), args.stale_days)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report))
    return 1 if args.strict and sum(report.get("counts", {}).values()) else 0


if __name__ == "__main__":
    sys.exit(main())
