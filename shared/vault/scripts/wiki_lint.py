#!/usr/bin/env python3
"""Wiki LINT for an Obsidian Memory vault (canonical-read-only + derived graph refresh).

Checks (see wiki/AGENTS.md -> LINT):
  broken wikilinks, orphan pages, incomplete frontmatter, stale pages,
  converted markdown without summary, index drift, duplicate entities,
  provenance gaps between manifest / converted markdown / summaries,
  nonstandard annotation delimiters (standard is `[[link]] (note)`;
  `[[link]] — note` / `[[link]]: note` are findings), and drawer topic
  integrity (one drawer = one topic): drawers bound to or linked from several
  wings, pages citing a wing's drawer without the 0-hop [[wing]] link, wings
  without `topic_keywords`, and drawer items outside the drawer's topic keywords.
  Drawers named in a successor's `supersedes` (or carrying `superseded_by`) are
  retired history and are not checked.

Never modifies canonical vault files (`wiki/`, `raw-sources/`, `12-shared/*.md`,
`review-state.jsonl`). When graph tools (`12-shared/graph/` or `memory/graph/`) are
installed, also refreshes the derived graph (`graphify-out/`) unless `--no-graph` is passed.

Usage:
  python3 12-shared/scripts/wiki_lint.py [--vault PATH] [--json] [--stale-days 180] [--strict] [--no-graph]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path, PurePosixPath

from _operator_utils import (
    FRONTMATTER_RE,
    WIKILINK_RE,
    blank_inline_code,
    drawer_bound_wings,
    frontmatter_list,
    markdown_table,
    off_topic_drawer_items,
    read_text,
    rel,
    retired_drawer_stems,
    strip_markdown_code,
    vault_root,
)

SKIP_DIRS = {".obsidian", ".git", ".trash", "node_modules", "graphify-out"}
PAGE_FOLDERS = {
    "summaries": "summary",
    "entities": "entity",
    "concepts": "concept",
    "synthesis": "synthesis",
    "domains": "domain",
    "wings": "wing",
}
REQUIRED_KEYS = ["title", "type", "created", "updated", "status"]
SYSTEM_PAGES = {"index", "log", "AGENTS", "CLAUDE"}
MANIFEST = Path("raw-sources/provenance/raw-local-manifest.jsonl")
ANNOTATION_DELIM_RE = re.compile(WIKILINK_RE.pattern + r"( — |: )")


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


def _strip_md_ext(name: str) -> str:
    return name[:-3] if name.casefold().endswith(".md") else name


def strip_code(text: str) -> str:
    return strip_markdown_code(text)


INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
QUOTE_PREFIX_RE = re.compile(r"^\s*(?:>\s*)*")
FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})")


def _blank_inline_code(line: str) -> str:
    """Replace inline code spans with equal-length spaces (keeps columns)."""
    return blank_inline_code(line)


def _fence_content(line: str) -> str:
    """Line content after stripping leading whitespace and `>` quote prefixes."""
    return line[QUOTE_PREFIX_RE.match(line).end():]


def annotation_delims(text: str) -> list[tuple[int, str, str]]:
    """Find nonstandard annotation delimiters after a wikilink, line-wise.

    Skips frontmatter, fenced code blocks (``` or ~~~, incl. inside quotes) and
    inline code spans. Returns (1-based line, style, snippet) per finding.
    """
    out: list[tuple[int, str, str]] = []
    fm = FRONTMATTER_RE.match(text)
    skip_lines = text[: fm.end(0)].count("\n") if fm else 0  # closing '---' line
    fence = ""  # opening fence characters, "" when outside a fence
    fence_len = 0
    for i, line in enumerate(text.split("\n"), start=1):
        line = line.rstrip("\r")
        if i <= skip_lines:
            continue
        content = _fence_content(line)
        if fence:
            # Closing fence: same char, at least as long, nothing after (CommonMark).
            if re.fullmatch(rf"{re.escape(fence)}{{{fence_len},}}\s*", content):
                fence = ""
            continue
        open_m = FENCE_OPEN_RE.match(content)
        if open_m:
            fence = open_m.group(1)[0]
            fence_len = len(open_m.group(1))
            continue
        clean = _blank_inline_code(line)
        for m in ANNOTATION_DELIM_RE.finditer(clean):
            style = "em-dash" if m.group(0).endswith(" — ") else "colon"
            # Window of ~80 chars around the first match, not the line head.
            lo = max(0, m.start() - 80)
            snippet = line[lo : m.start() + 80].strip()
            out.append((i, style, snippet))
    return out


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


def refresh_derived_graph(root: Path) -> dict:
    """Rebuild derived graphify-out/ reports when graph scripts are installed."""
    graph_dir = next(
        (
            candidate
            for candidate in (root / "12-shared" / "graph", root / "memory" / "graph")
            if (candidate / "extract_vault.py").is_file() and (candidate / "suggest_wikilinks.py").is_file()
        ),
        None,
    )
    if graph_dir is None:
        return {"refreshed": False, "reason": "graph tools not installed"}

    out_dir = (
        Path(os.environ["GRAPHIFY_OUT"]).expanduser().resolve()
        if os.environ.get("GRAPHIFY_OUT")
        else (graph_dir / "graphify-out").resolve()
    )
    review_state = (
        Path(os.environ["GRAPHIFY_REVIEW_STATE"]).expanduser().resolve()
        if os.environ.get("GRAPHIFY_REVIEW_STATE")
        else (graph_dir / "review-state.jsonl").resolve()
    )
    env = {
        **os.environ,
        "GRAPHIFY_VAULT": str(root),
        "GRAPHIFY_OUT": str(out_dir),
        "GRAPHIFY_GRAPH": str(out_dir / "graph.json"),
        "GRAPHIFY_REVIEW_STATE": str(review_state),
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    outputs: list[subprocess.CompletedProcess[str]] = []
    for script_name in ("extract_vault.py", "suggest_wikilinks.py"):
        try:
            proc = subprocess.run(
                [sys.executable, str(graph_dir / script_name)],
                cwd=str(graph_dir),
                env=env,
                capture_output=True,
                text=True,
            )
        except OSError as exc:
            return {"refreshed": False, "error": f"{script_name}: {exc}"}
        if proc.returncode != 0:
            detail = " ".join(((proc.stderr or "") + " " + (proc.stdout or "")).split())
            msg = f"{script_name} exited {proc.returncode}" + (f": {detail[:200]}" if detail else "")
            return {"refreshed": False, "error": msg}
        outputs.append(proc)

    try:
        graph_data = json.loads(read_text(out_dir / "graph.json") or "{}")
    except json.JSONDecodeError as exc:
        return {"refreshed": False, "error": f"invalid graph.json: {exc}"}

    nodes = len(graph_data.get("nodes", []))
    edges = len(graph_data.get("links", []))
    m = re.search(r"^\s*ready:\s*(\d+)\s*$", outputs[1].stdout, re.MULTILINE)
    ready = int(m.group(1)) if m else 0
    return {
        "refreshed": True,
        "out_dir": rel(out_dir, root),
        "ready_queue": rel(out_dir / "GRAPH_READY.md", root),
        "nodes": nodes,
        "edges": edges,
        "ready": ready,
    }


def lint(root: Path, stale_days: int, *, refresh_graph: bool = True) -> dict:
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
            leaf = PurePosixPath(t).name if "/" in t else t
            key = _strip_md_ext(leaf).lower()
            if path.stem.lower() != key:
                incoming[key] += 1

    index_text = read_text(wiki / "index.md")
    index_links = {_strip_md_ext(PurePosixPath(t.strip()).name).lower() for t in WIKILINK_RE.findall(index_text)}
    today = dt.date.today()
    entities: dict[str, list[str]] = defaultdict(list)
    summaries: list[tuple[Path, dict]] = []
    pages = 0
    # Drawer topic integrity inputs (keys are casefolded stems).
    drawer_pages: dict[str, dict] = {}
    wing_pages: dict[str, dict] = {}
    page_links: dict[str, set[str]] = {}

    for path in iter_md(wiki):
        text = read_text(path)
        fm = frontmatter(text)
        r = rel(path, root)
        stem = path.stem
        folder = path.relative_to(wiki).parts[0] if len(path.relative_to(wiki).parts) > 1 else ""

        for target in WIKILINK_RE.findall(strip_code(text)):
            t = target.strip()
            t_low = t.lower()
            if "/" in t:
                found = t_low in names or f"{t_low}.md" in names or f"wiki/{t_low}" in names or f"wiki/{t_low}.md" in names
            else:
                found = t_low in names or f"{t_low}.md" in names
            if not found:
                findings["broken_wikilinks"].append({"page": r, "target": t})

        if stem in SYSTEM_PAGES and folder == "":
            continue
        pages += 1

        for line_no, style, snippet in annotation_delims(text):
            findings["nonstandard_annotation_delimiters"].append({"page": r, "line": line_no, "style": style, "snippet": snippet})

        missing = [k for k in REQUIRED_KEYS if not fm.get(k)]
        if missing:
            findings["incomplete_frontmatter"].append({"page": r, "missing": ", ".join(missing)})
        expected = PAGE_FOLDERS.get(folder)
        if expected and fm.get("type") and fm.get("type") != expected:
            findings["incomplete_frontmatter"].append({"page": r, "missing": f"type={fm.get('type')} (folder expects {expected})"})
        elif folder == "drawers" and fm.get("type") and fm.get("type") != "drawer":
            findings["incomplete_frontmatter"].append({"page": r, "missing": f"type={fm.get('type')} (folder expects drawer)"})

        is_uncompiled_drawer = folder == "drawers" and fm.get("compiled", "").casefold() == "false"
        if not is_uncompiled_drawer and incoming.get(stem.lower(), 0) == 0:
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

        links = {_strip_md_ext(PurePosixPath(t.strip()).name).casefold() for t in WIKILINK_RE.findall(strip_code(text))}
        if folder == "drawers":
            drawer_pages[stem.casefold()] = {
                "rel": r,
                "text": text,
                "bound": drawer_bound_wings(text),
                "keywords": frontmatter_list(text, "topic_keywords"),
            }
        elif folder == "wings":
            keywords = frontmatter_list(text, "topic_keywords")
            wing_pages[stem.casefold()] = {"stem": stem, "links": links, "keywords": keywords}
            if not keywords:
                findings["wing_topic_keywords_missing"].append({"page": r})
        else:
            page_links[r] = links

    for key, paths in entities.items():
        if len(paths) > 1:
            findings["duplicate_entities"].append({"pages": ", ".join(paths)})

    # One drawer = one topic: a drawer belongs to at most one wing (declared binding plus
    # wings that link it), pages citing it must bridge to that wing, and its items must
    # mention its topic keywords (its own snapshot, else the wing's).
    retired = retired_drawer_stems({key: drawer["text"] for key, drawer in drawer_pages.items()})
    for drawer_key, drawer in sorted(drawer_pages.items()):
        if drawer_key in retired:
            continue  # superseded snapshot kept as history
        linking_wings = {wing for wing, info in wing_pages.items() if drawer_key in info["links"]}
        wings = drawer["bound"] | linking_wings
        if len(wings) > 1:
            findings["mixed_drawers"].append({"drawer": drawer["rel"], "wings": ", ".join(sorted(wings))})
            continue
        owner = next(iter(wings)) if wings else ""
        if owner:
            for page, links in sorted(page_links.items()):
                if drawer_key in links and owner not in links:
                    findings["drawer_wing_bridge_missing"].append({"page": page, "drawer": PurePosixPath(drawer["rel"]).stem, "wing": owner})
        keywords = drawer["keywords"]
        if not keywords and owner:
            keywords = wing_pages.get(owner, {}).get("keywords") or []
        if keywords:
            for line_no, item in off_topic_drawer_items(drawer["text"], keywords):
                findings["drawer_off_topic_items"].append({"drawer": drawer["rel"], "line": line_no, "item": item[:120]})

    # Provenance: converted <-> summary <-> manifest
    manifest = load_manifest(root)
    manifest_shas = {str(row.get("sha256", "")).casefold() for row in manifest.values() if row.get("sha256")}
    summary_sources: set[str] = set()
    for path, fm in summaries:
        r = rel(path, root)
        src = fm.get("source_file", "")
        m = WIKILINK_RE.search(src)
        src_target = (m.group(1) if m else src).strip()
        src_key = _strip_md_ext(PurePosixPath(src_target).name).lower() if src_target else ""
        if src_key:
            summary_sources.add(src_key)
        gaps = []
        if not src_target:
            gaps.append("source_file empty")
        elif ("/" in src_target and src_target.lower() not in names and f"{src_target.lower()}.md" not in names) or ("/" not in src_target and src_key not in names and src_target.lower() not in names):
            gaps.append(f"source_file not found: {src_target}")
        sha = fm.get("source_sha256", "").strip().casefold()
        is_prefix = 12 <= len(sha) < 64 and all(c in "0123456789abcdef" for c in sha) and any(m.startswith(sha) for m in manifest_shas)
        if sha and manifest_shas and sha not in manifest_shas and not is_prefix:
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
    graph = refresh_derived_graph(root) if refresh_graph else {"refreshed": False, "reason": "skipped (--no-graph)"}
    return {"vault": str(root), "wiki_present": True, "pages": pages, "counts": counts, "findings": dict(findings), "graph": graph}


def render_md(report: dict) -> str:
    if not report["wiki_present"]:
        return f"# Wiki LINT\n\nNo `wiki/` folder in `{report['vault']}`. Run setup first."
    lines = [f"# Wiki LINT — {dt.date.today().isoformat()}", "", f"- vault: `{report['vault']}`", f"- wiki pages checked: {report['pages']}"]
    total = sum(report["counts"].values())
    lines.append(f"- findings: {total}")
    graph = report.get("graph") or {}
    if graph.get("refreshed"):
        lines.append(f"- graph: refreshed (`{graph['ready_queue']}`, {graph['nodes']} nodes · {graph['edges']} edges · {graph['ready']} ready)")
    elif graph.get("error"):
        lines.append(f"- graph: refresh failed ({graph['error']})")
    elif graph.get("reason") == "skipped (--no-graph)":
        lines.append("- graph: skipped (--no-graph)")
    if not total:
        lines += ["", "No findings."]
    order = [
        "broken_wikilinks", "nonstandard_annotation_delimiters", "orphans", "incomplete_frontmatter", "stale",
        "converted_without_summary", "index_drift", "duplicate_entities", "provenance_gaps",
        "mixed_drawers", "drawer_wing_bridge_missing", "drawer_off_topic_items", "wing_topic_keywords_missing",
    ]
    for key in order:
        items = report["findings"].get(key) or []
        if not items:
            continue
        headers = list(items[0].keys())
        lines += ["", f"## {key} ({len(items)})", "", markdown_table(headers, [[i.get(h, "") for h in headers] for i in items[:200]])]
    lines += ["", "Canonical files untouched (derived graphify-out/ refreshed when installed). Fix wiki issues intentionally; log meaningful LINT runs in `wiki/log.md`."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--stale-days", type=int, default=180)
    ap.add_argument("--strict", action="store_true", help="exit 1 when there are findings")
    ap.add_argument("--no-graph", action="store_true", help="skip rebuilding derived graph outputs")
    args = ap.parse_args(argv)
    report = lint(Path(args.vault).expanduser().resolve(), args.stale_days, refresh_graph=not args.no_graph)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report))
    has_graph_error = bool((report.get("graph") or {}).get("error"))
    return 1 if args.strict and (sum(report.get("counts", {}).values()) or has_graph_error) else 0


if __name__ == "__main__":
    sys.exit(main())
