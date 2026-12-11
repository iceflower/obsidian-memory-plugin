#!/usr/bin/env python3
"""Read-only semantic-review candidates for an Obsidian Memory vault wiki.

wiki_lint.py checks structure (links, frontmatter, provenance). This script lists pages an LLM
should *read and judge* for meaning-level quality. Everything it prints is a candidate, not a
finding: open the pages, decide, and edit by hand.

Candidate kinds:
  newer_evidence    entity/concept/synthesis page older than a summary that links to it
                    (a newer source may contradict or supersede what the page says).
                    The page date is max(updated, reviewed): set `reviewed: YYYY-MM-DD` when you
                    checked the newer sources and nothing needed to change.
  oversized         entity/concept page body over --max-chars, or a bullet section over --max-bullets
                    (split dated detail into summaries / sub-pages, keep the page as a digest)
  missing_limits    concept/synthesis page without a limits / counter-view section
  weakly_linked     entity/concept/synthesis page created in the last --recent-days days linking to fewer than
                    --min-links other content pages (domain MOCs and index don't count)

Never writes anything. Usage:
  python3 12-shared/scripts/wiki_review.py [--vault PATH] [--json] [--max-chars 12000]
      [--max-bullets 25] [--recent-days 30] [--min-links 2] [--limit 50]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections import defaultdict
from pathlib import Path, PurePosixPath

from _operator_utils import FRONTMATTER_RE, WIKILINK_RE, markdown_table, read_text, rel, vault_root

CONTENT_FOLDERS = {"summaries", "entities", "concepts", "synthesis"}
REVIEWED_FOLDERS = {"entities", "concepts", "synthesis"}
LIMITS_HEADING_RE = re.compile(
    r"^#{2,4}\s.*(한계|반대|비판|비평|반론|약점|빈 곳|트레이드오프|주의|limit|counter|critic|caveat|trade-?off|risk|weakness)",
    re.IGNORECASE | re.MULTILINE,
)
HEADING_RE = re.compile(r"^#{2,4}\s+(.+)$", re.MULTILINE)
CODE_RE = re.compile(r"^(```|~~~).*?^\1|`[^`\n]+`", re.MULTILINE | re.DOTALL)
SKIP_DIRS = {".obsidian", ".git", ".trash", "graphify-out"}


def frontmatter(text: str) -> dict[str, str]:
    m = FRONTMATTER_RE.match(text)
    out: dict[str, str] = {}
    if not m:
        return out
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith((" ", "-")):
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def body(text: str) -> str:
    m = FRONTMATTER_RE.match(text)
    return text[m.end():] if m else text


def parse_date(value: str) -> dt.date | None:
    m = re.match(r"(\d{4}-\d{2}-\d{2})", value or "")
    if not m:
        return None
    try:
        return dt.date.fromisoformat(m.group(1))
    except ValueError:
        return None


def link_key(target: str) -> str:
    t = re.split(r"\\?\|", target, 1)[0].split("#", 1)[0].strip()
    if not t:
        return ""
    name = PurePosixPath(t).name
    if name.casefold().endswith(".md"):
        name = name[:-3]
    return name.lower()


def bullet_sections(text: str) -> list[tuple[str, int]]:
    """(heading, bullet count) for each ##-section of the body."""
    out: list[tuple[str, int]] = []
    parts = HEADING_RE.split(body(text))
    # parts = [before, heading1, section1, heading2, section2, ...]
    for i in range(1, len(parts) - 1, 2):
        bullets = sum(1 for line in parts[i + 1].splitlines() if re.match(r"\s*([-*]|\d+\.)\s+\S", line))
        out.append((parts[i].strip(), bullets))
    return out


def review(root: Path, max_chars: int, max_bullets: int, recent_days: int, min_links: int) -> dict:
    wiki = root / "wiki"
    if not wiki.is_dir():
        return {"vault": str(root), "wiki_present": False, "candidates": {}, "counts": {}}
    pages: dict[str, dict] = {}
    for path in sorted(wiki.rglob("*.md")):
        parts = path.relative_to(wiki).parts
        if len(parts) < 2 or any(p in SKIP_DIRS for p in parts):
            continue
        text = read_text(path)
        fm = frontmatter(text)
        links = {link_key(t) for t in WIKILINK_RE.findall(CODE_RE.sub(" ", text))} - {"", path.stem.lower()}
        pages[path.stem.lower()] = {"path": path, "folder": parts[0], "text": text, "fm": fm, "links": links}

    linked_by_summary: dict[str, list[tuple[dt.date, str]]] = defaultdict(list)
    for key, p in pages.items():
        if p["folder"] != "summaries":
            continue
        d = parse_date(p["fm"].get("updated", "")) or parse_date(p["fm"].get("created", ""))
        if d:
            for target in p["links"]:
                linked_by_summary[target].append((d, rel(p["path"], root)))

    cands: dict[str, list] = defaultdict(list)
    today = dt.date.today()
    for key, p in pages.items():
        r = rel(p["path"], root)
        fm, text, folder = p["fm"], p["text"], p["folder"]
        updated = max(filter(None, [parse_date(fm.get("updated", "")), parse_date(fm.get("reviewed", ""))]), default=None)

        if folder in REVIEWED_FOLDERS and updated:
            newer = sorted((d, s) for d, s in linked_by_summary.get(key, []) if d > updated)
            if newer:
                cands["newer_evidence"].append({
                    "page": r, "updated": updated.isoformat(), "newer_summaries": len(newer),
                    "latest": f"{newer[-1][1]} ({newer[-1][0].isoformat()})",
                })

        if folder in {"entities", "concepts"}:
            size = len(body(text))
            big = [(h, n) for h, n in bullet_sections(text) if n > max_bullets]
            if size > max_chars or big:
                detail = f"{size} chars" + "".join(f"; '{h[:40]}' {n} bullets" for h, n in big[:3])
                cands["oversized"].append({"page": r, "detail": detail})

        if folder in {"concepts", "synthesis"} and not LIMITS_HEADING_RE.search(text):
            cands["missing_limits"].append({"page": r, "type": fm.get("type", folder)})

        created = parse_date(fm.get("created", ""))
        if folder in REVIEWED_FOLDERS and created and (today - created).days <= recent_days:
            content_links = {t for t in p["links"] if t in pages and pages[t]["folder"] in CONTENT_FOLDERS}
            if len(content_links) < min_links:
                cands["weakly_linked"].append({"page": r, "content_links": len(content_links)})

    counts = {k: len(v) for k, v in cands.items()}
    return {"vault": str(root), "wiki_present": True, "pages": len(pages), "counts": counts, "candidates": dict(cands)}


def render_md(report: dict, limit: int) -> str:
    lines = [f"# Wiki semantic-review candidates — {dt.date.today().isoformat()}", ""]
    if not report.get("wiki_present"):
        return "\n".join(lines + ["No wiki/ folder found."])
    lines += [f"- vault: `{report['vault']}`", f"- wiki pages scanned: {report['pages']}",
              f"- candidates: {sum(report['counts'].values())}"]
    hints = {
        "newer_evidence": "read the newer summaries; update the page or note the contradiction",
        "oversized": "split dated detail into summaries/sub-pages; keep the page a digest",
        "missing_limits": "add a limits / counter-view section (what argues against this?)",
        "weakly_linked": "link to related content pages (MOC/index links don't count)",
    }
    for key in ["newer_evidence", "oversized", "missing_limits", "weakly_linked"]:
        items = report["candidates"].get(key) or []
        if not items:
            continue
        headers = list(items[0].keys())
        lines += ["", f"## {key} ({len(items)}) — {hints[key]}", "",
                  markdown_table(headers, [[i.get(h, "") for h in headers] for i in items[:limit]])]
        if len(items) > limit:
            lines.append(f"\n… {len(items) - limit} more (use --limit or --json)")
    lines += ["", "Candidates, not findings. Read the pages and decide; this script never edits the wiki."]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--max-chars", type=int, default=12000)
    ap.add_argument("--max-bullets", type=int, default=25)
    ap.add_argument("--recent-days", type=int, default=30)
    ap.add_argument("--min-links", type=int, default=2)
    ap.add_argument("--limit", type=int, default=50)
    args = ap.parse_args()
    report = review(Path(args.vault).expanduser().resolve(), args.max_chars, args.max_bullets, args.recent_days, args.min_links)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report, args.limit))
    return 0


if __name__ == "__main__":
    sys.exit(main())
