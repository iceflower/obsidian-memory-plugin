#!/usr/bin/env python3
"""RAW intake + provenance manifest for INGEST (steps 1-3 of wiki/AGENTS.md).

  scan    (default, dry-run) hash RAW files in intake/cache and classify them:
          new | known | conflict (same filename, different hash) | blocked_zero_byte
  scan --apply   append manifest rows for `new` files only. Conflicts are reported, never overwritten.
  record  update a manifest row after conversion / summary creation.

The manifest is append-only JSONL; the newest row per source_id wins.
RAW files themselves are never modified, moved, or deleted.

Usage:
  python3 12-shared/scripts/raw_intake.py scan [PATH ...] [--apply] [--json]
  python3 12-shared/scripts/raw_intake.py record --sha <sha256> [--converted P] [--summary P] [--status S]
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath

from _operator_utils import markdown_table, read_text, rel, vault_root

MANIFEST = Path("raw-sources/provenance/raw-local-manifest.jsonl")


def source_availability() -> str:
    # Where the RAW binary lives, e.g. "local_macbook". The plugins pass OBSIDIAN_DEVICE_ID from their config.
    return os.environ.get("OBSIDIAN_SOURCE_AVAILABILITY") or f"local_{os.environ.get('OBSIDIAN_DEVICE_ID') or 'device'}"


SOURCE_AVAILABILITY = source_availability()
DEFAULT_DIRS = [Path("raw-sources/00 RAW INBOX"), Path("raw-sources/pdfs")]
TYPES = {
    ".pdf": "pdf", ".docx": "docx", ".doc": "docx", ".md": "note", ".txt": "note",
    ".html": "article", ".htm": "article", ".epub": "book", ".mp4": "video", ".zip": "archive",
}


def now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%dT%H:%M")


def slugify(name: str) -> str:
    s = re.sub(r"[^\w가-힣]+", "-", Path(name).stem.lower(), flags=re.UNICODE)
    return re.sub(r"-{2,}", "-", s).strip("-") or "source"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(root: Path) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    for line in read_text(root / MANIFEST).splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("source_id"):
            rows[item["source_id"]] = item
    return rows


def append_rows(root: Path, rows: list[dict]) -> None:
    if not rows:
        return
    path = root / MANIFEST
    path.parent.mkdir(parents=True, exist_ok=True)
    needs_nl = False
    if path.exists() and path.stat().st_size > 0:
        with path.open("rb") as rb:
            rb.seek(-1, os.SEEK_END)
            needs_nl = rb.read(1) != b"\n"
    with path.open("a", encoding="utf-8") as f:
        if needs_nl:
            f.write("\n")
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _safe_rel_target(root: Path, value: str) -> str:
    pure = PurePosixPath(str(value or "").strip())
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise ValueError(f"unsafe vault-relative path: {value}")
    resolved_root = root.expanduser().resolve()
    cursor = resolved_root
    for part in pure.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"path contains a symlink component: {value}")
    target = (resolved_root / Path(*pure.parts)).resolve()
    if target != resolved_root and resolved_root not in target.parents:
        raise ValueError(f"path escapes vault root: {value}")
    return pure.as_posix()


def _has_hidden_part(path: Path, base: Path) -> bool:
    try:
        parts = path.relative_to(base).parts
    except ValueError:
        parts = path.parts
    return any(p.startswith(".") for p in parts)


def _has_symlink_ancestor(path: Path, anchor: Path) -> bool:
    if path.is_symlink() or anchor.is_symlink():
        return True
    try:
        rel_parts = path.relative_to(anchor).parts
    except ValueError:
        return True
    cur = anchor
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def _is_lex_inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _within_resolved(path: Path, resolved_parent: Path) -> bool:
    try:
        res = path.resolve()
    except OSError:
        return False
    return res != resolved_parent and resolved_parent in res.parents


def scan(root: Path, targets: list[Path]) -> list[dict]:
    root = root.expanduser().resolve()
    raw_root = root / "raw-sources"
    raw_resolved = raw_root.resolve()
    manifest = load_manifest(root)
    by_name: dict[str, list[dict]] = {}
    for row in manifest.values():
        by_name.setdefault(row.get("source_filename", ""), []).append(row)
    batch = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    avail = source_availability()
    results = []
    files: list[Path] = []
    for t in targets:
        raw_t = t if t.is_absolute() else root / t
        if raw_t.is_symlink():
            continue
        lex_in_vault = _is_lex_inside(raw_t, root)
        if lex_in_vault:
            if _has_symlink_ancestor(raw_t, root) or (raw_t.resolve() != raw_resolved and not _within_resolved(raw_t, raw_resolved)):
                continue
        anchor = root if lex_in_vault else raw_t.parent
        if raw_t.is_file():
            if not _has_symlink_ancestor(raw_t, anchor):
                if not lex_in_vault or _within_resolved(raw_t, raw_resolved):
                    files.append(raw_t)
        elif raw_t.is_dir():
            for p in sorted(raw_t.rglob("*")):
                if _has_symlink_ancestor(p, anchor) or not p.is_file() or _has_hidden_part(p, raw_t):
                    continue
                if lex_in_vault and not _within_resolved(p, raw_resolved):
                    continue
                files.append(p)
    for path in files:
        size = path.stat().st_size
        digest = sha256(path) if size else ""
        source_id = f"sha256:{digest}" if digest else ""
        slug = slugify(path.name)
        if size == 0:
            status = "blocked_zero_byte"
        elif source_id in manifest:
            status = "known"
        elif any(r.get("sha256") != digest for r in by_name.get(path.name, [])):
            status = "conflict"
        else:
            status = "new"
        results.append({
            "status": status,
            "source_id": source_id,
            "source_filename": path.name,
            "source_type": TYPES.get(path.suffix.lower(), "unknown"),
            "sha256": digest,
            "size_bytes": size,
            "local_cache_path": rel(path, root),
            "source_availability": avail,
            "archive_status": "blocked_zero_byte" if size == 0 else "local_verified",
            "external_archive_uri": "",
            "converted_path": f"raw-sources/converted/{slug}.md",
            "wiki_summary_path": f"wiki/summaries/summary-{slug}.md",
            "import_batch_id": batch,
            "updated_at": now(),
        })
    return results


def record(root: Path, sha: str, converted: str | None, summary: str | None, status: str | None) -> dict:
    root = root.expanduser().resolve()
    manifest = load_manifest(root)
    key = sha if sha.startswith("sha256:") else f"sha256:{sha}"
    if key not in manifest:
        raise SystemExit(f"source not in manifest: {key}")
    row = dict(manifest[key])
    if converted:
        row["converted_path"] = _safe_rel_target(root, converted)
    if summary:
        row["wiki_summary_path"] = _safe_rel_target(root, summary)
    if status:
        row["archive_status"] = status
    row["updated_at"] = now()
    append_rows(root, [row])
    return row


def main() -> int:
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument("--vault", "--root", dest="vault", default=argparse.SUPPRESS)

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("scan", parents=[sub_common])
    s.add_argument("paths", nargs="*")
    s.add_argument("--apply", action="store_true", help="append manifest rows for new files")
    s.add_argument("--json", action="store_true")
    r = sub.add_parser("record", parents=[sub_common])
    r.add_argument("--sha", required=True)
    r.add_argument("--converted")
    r.add_argument("--summary")
    r.add_argument("--status")
    args = ap.parse_args()
    root = Path(args.vault).expanduser().resolve()

    if args.cmd == "record":
        print(json.dumps(record(root, args.sha, args.converted, args.summary, args.status), ensure_ascii=False, indent=2))
        return 0

    raw_resolved = (root / "raw-sources").resolve()
    raw_paths = [Path(p).expanduser() for p in getattr(args, "paths", [])]
    for p in raw_paths:
        cand = p if p.is_absolute() else root / p
        if not (cand.resolve() == raw_resolved or _within_resolved(cand, raw_resolved)):
            print(f"raw_intake: target escapes raw-sources/: {p}", file=sys.stderr)
            return 2
    paths = raw_paths or DEFAULT_DIRS
    results = scan(root, paths)
    applied = []
    if getattr(args, "apply", False):
        applied = [{k: v for k, v in row.items() if k != "status"} for row in results if row["status"] == "new"]
        append_rows(root, applied)
    if getattr(args, "json", False):
        print(json.dumps({"results": results, "applied": len(applied)}, ensure_ascii=False, indent=2))
        return 0
    print(f"# RAW intake — {'APPLY' if applied or getattr(args, 'apply', False) else 'dry-run'}\n")
    if not results:
        print("No RAW files found in: " + ", ".join(p.as_posix() for p in paths))
        return 0
    print(markdown_table(
        ["status", "file", "type", "size", "sha256", "converted_path"],
        [[x["status"], x["local_cache_path"], x["source_type"], x["size_bytes"], x["sha256"][:12], x["converted_path"]] for x in results],
    ))
    conflicts = [x for x in results if x["status"] in ("conflict", "blocked_zero_byte")]
    if conflicts:
        print("\n⚠ conflict/zero-byte files must NOT be ingested or overwritten. Report to the user; move to raw-sources/quarantine/ only with approval.")
    if getattr(args, "apply", False):
        print(f"\nmanifest: appended {len(applied)} row(s) → {MANIFEST.as_posix()}")
    else:
        print("\nDry-run. Re-run with --apply to record `new` files in the manifest.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
