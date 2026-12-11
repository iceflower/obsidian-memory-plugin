#!/usr/bin/env python3
"""Plan-first import of RAW inbox files into the provenance manifest and converted Markdown.

  plan  (default, read-only) list `new` inbox files with the manifest row that would be
        appended, the converted path, and whether a converter is available.
  apply append manifest rows for every `new` file and write converted Markdown (with source
        frontmatter) for text-like formats (md, txt, html) whose converted target does not
        exist yet. Requires `--apply` AND MEMORY_OPERATOR_APPROVED=1.

RAW files stay where they are: never moved, overwritten, or deleted. A conflict
(same filename, different hash), a zero-byte file, or a converted-path collision
aborts the whole batch. Non-text formats (pdf, docx, images, audio) only get a
manifest row; convert them with pdf_conversion_plan / multimodal_ingest and then
`raw_intake record`.

Import API: `plan(root, paths=None) -> dict`, `apply(root, paths=None) -> dict`.

Usage:
  python3 12-shared/scripts/raw_inbox_import.py [plan] [PATH ...] [--json]
  MEMORY_OPERATOR_APPROVED=1 python3 12-shared/scripts/raw_inbox_import.py apply [PATH ...] --apply
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

import multimodal_ingest
import raw_intake
from _operator_utils import markdown_table, vault_root

INBOX = Path("raw-sources/00 RAW INBOX")
TEXT_SUFFIXES = {".md", ".txt", ".html", ".htm"}


class ImportError_(RuntimeError):
    """The batch cannot be imported safely."""


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "template"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "pre", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):  # noqa: ANN001
        if not self.skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def converter_for(path: str) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in (".html", ".htm"):
        return "html-text"
    if suffix in TEXT_SUFFIXES:
        return "text"
    if suffix in multimodal_ingest.SOURCE_TYPES:
        return "external (pdf_conversion_plan / multimodal_ingest)"
    return "none"


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_raw_cache_file(root: Path, rel_str: str) -> Path | None:
    raw_val = str(rel_str or "").strip()
    if not raw_val or "\\" in raw_val:
        return None
    pure = PurePosixPath(raw_val)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        return None
    if pure.parts[0] != "raw-sources":
        return None
    if len(pure.parts) >= 2 and pure.parts[1] in {"converted", "provenance", "quarantine"}:
        return None
    cur = root
    for part in pure.parts:
        cur = cur / part
        if cur.is_symlink():
            return None
    raw_root = (root / "raw-sources").resolve()
    resolved = (root / Path(*pure.parts)).resolve()
    if resolved == raw_root or raw_root not in resolved.parents:
        return None
    return resolved if resolved.is_file() else None


def plan(root: Path, paths: list[Path] | None = None) -> dict:
    root = Path(root).expanduser().resolve()
    manifest = raw_intake.load_manifest(root)
    manifest_owners: dict[str, str] = {}
    for mrow in manifest.values():
        if mrow.get("converted_path") and mrow.get("sha256"):
            manifest_owners.setdefault(mrow["converted_path"], mrow["sha256"])
    scanned = raw_intake.scan(root, paths or [INBOX])
    blockers = [
        {"item": r["local_cache_path"], "issue": r["status"]}
        for r in scanned if r["status"] in ("conflict", "blocked_zero_byte")
    ]
    items: list[dict] = []
    seen_ids: set[str] = set()
    converted_owner: dict[str, str] = dict(manifest_owners)
    for row in scanned:
        if row["status"] != "new" or row["source_id"] in seen_ids:
            continue
        if _safe_raw_cache_file(root, row.get("local_cache_path", "")) is None:
            blockers.append({"item": row.get("local_cache_path", ""), "issue": "unsafe_local_cache_path"})
            continue
        seen_ids.add(row["source_id"])
        owner = converted_owner.get(row["converted_path"])
        if owner and owner != row["sha256"]:
            blockers.append({"item": row["local_cache_path"], "issue": f"converted path collision: {row['converted_path']}"})
        converted_owner[row["converted_path"]] = row["sha256"]
        converter = converter_for(row["local_cache_path"])
        converted_file = root / row["converted_path"]
        converted_exists = converted_file.exists()
        if converted_exists and converted_file.is_file():
            existing_sha = ""
            txt = converted_file.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"^source_sha256:[ \t]*(.+)$", txt, re.M)
            if m:
                existing_sha = m.group(1).strip().strip('"').strip("'")
            if existing_sha and existing_sha != row["sha256"]:
                blockers.append({"item": row["local_cache_path"], "issue": f"converted path collision: {row['converted_path']}"})
        items.append({
            "manifest_row": {k: v for k, v in row.items() if k != "status"},
            "local_cache_path": row["local_cache_path"],
            "converted_path": row["converted_path"],
            "converter": converter,
            "converted_exists": converted_exists,
            "write_converted": converter in ("text", "html-text") and not converted_exists,
        })
    return {"mode": "plan", "vault": str(root), "items": items, "blockers": blockers, "skipped_known": sum(1 for r in scanned if r["status"] == "known")}


def _converted_text(root: Path, item: dict) -> str:
    row = dict(item["manifest_row"])
    source = _safe_raw_cache_file(root, row.get("local_cache_path", ""))
    if source is None:
        raise ImportError_(f"unsafe local_cache_path: {row.get('local_cache_path', '')}")
    body = source.read_text(encoding="utf-8", errors="replace")
    if item["converter"] == "html-text":
        body = html_to_text(body)
    row.update({
        "source_collected_at": _now(),
        "source_original_path": row["local_cache_path"],
        "source_converter": item["converter"],
    })
    return multimodal_ingest._converted_markdown(row, body)


def apply(root: Path, paths: list[Path] | None = None) -> dict:
    if os.environ.get("MEMORY_OPERATOR_APPROVED") != "1":
        raise ImportError_("apply requires MEMORY_OPERATOR_APPROVED=1")
    root = Path(root).expanduser().resolve()
    report = plan(root, paths)
    if report["blockers"]:
        raise ImportError_("batch aborted: " + "; ".join(f"{b['issue']}: {b['item']}" for b in report["blockers"]))
    writes: list[tuple[Path, str]] = []
    for item in report["items"]:
        if item["write_converted"]:
            target = multimodal_ingest._destination(root, item["converted_path"])
            writes.append((target, _converted_text(root, item)))
    manifest_path = root / raw_intake.MANIFEST
    manifest_before = manifest_path.read_bytes() if manifest_path.exists() else None
    created: list[Path] = []
    try:
        for target, text in writes:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("x", encoding="utf-8") as handle:
                created.append(target)
                handle.write(text)
        raw_intake.append_rows(root, [item["manifest_row"] for item in report["items"]])
    except Exception:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        if manifest_before is None:
            manifest_path.unlink(missing_ok=True)
        else:
            manifest_path.write_bytes(manifest_before)
        raise
    report["mode"] = "apply"
    report["manifest_rows_appended"] = len(report["items"])
    report["converted_written"] = [str(t.relative_to(root)) for t, _ in writes]
    return report


def render_md(report: dict) -> str:
    lines = [f"# RAW inbox import — {report['mode']}", "", f"- vault: `{report['vault']}`", f"- new files: {len(report['items'])} · already known: {report['skipped_known']}"]
    if report["blockers"]:
        lines += ["", "## Blockers (whole batch aborts on apply)", "", markdown_table(["item", "issue"], [[b["item"], b["issue"]] for b in report["blockers"]])]
    if report["items"]:
        lines += ["", markdown_table(
            ["file", "converter", "converted_path", "converted"],
            [[i["local_cache_path"], i["converter"], i["converted_path"], "write" if i["write_converted"] else ("exists" if i["converted_exists"] else "later")] for i in report["items"]],
        )]
    if report["mode"] == "plan":
        lines += ["", "Plan only. Apply with MEMORY_OPERATOR_APPROVED=1 and `apply --apply` after user approval. RAW files are never moved or overwritten."]
    else:
        lines += ["", f"Appended {report['manifest_rows_appended']} manifest row(s); wrote {len(report['converted_written'])} converted file(s)."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", default="plan", help="plan (default) or apply")
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--apply", action="store_true", help="required together with the apply command")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    paths = list(args.paths)
    if args.command not in ("plan", "apply"):
        paths.insert(0, args.command)
        args.command = "plan"
    targets = [Path(p).expanduser() for p in paths] or None
    try:
        if args.command == "apply":
            if not args.apply:
                print("apply requires --apply (and MEMORY_OPERATOR_APPROVED=1)", file=sys.stderr)
                return 2
            report = apply(Path(args.vault), targets)
        else:
            report = plan(Path(args.vault), targets)
    except (ImportError_, multimodal_ingest.IngestError) as exc:
        print(f"raw_inbox_import: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report))
    return 1 if report["blockers"] else 0


if __name__ == "__main__":
    sys.exit(main())
