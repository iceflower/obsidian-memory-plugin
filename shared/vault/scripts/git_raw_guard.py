#!/usr/bin/env python3
"""Pre-commit guard: keep RAW binaries and generated artifacts out of the vault's Git history.

Checks staged files (or every tracked file with --tracked). Read-only.

Blockers:
  - RAW binaries under raw-sources/pdfs/ or raw-sources/00 RAW INBOX/ (pdf, docx, zip, epub, media ...)
  - anything under raw-sources/quarantine/
  - files larger than --max-mb (default 20)
  - generated artifacts: graphify-out/, __pycache__/, *.pyc, .DS_Store, *.tmp, *.lock
Warnings:
  - files in another agent's private root (12-<agent>/) when OBSIDIAN_AGENT_ID or
    OBSIDIAN_PRIVATE_ROOT identifies the current agent

If the vault is not inside a Git repository the check is skipped (exit 0).

Import API: `run(root, tracked=False, max_mb=20, agent_id=None) -> dict`
with keys skipped, checked, blockers, warnings.

Usage:
  python3 12-shared/scripts/git_raw_guard.py [--tracked] [--max-mb N] [--json]
Exit 1 when blockers exist.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path, PurePosixPath

from _operator_utils import _safe_private_rel, load_json, markdown_table, resolve_private_root, validate_agent_id, vault_root

RAW_BINARY_EXT = {
    ".pdf", ".docx", ".doc", ".odt", ".zip", ".epub", ".mobi", ".pptx", ".ppt", ".xlsx", ".xls",
    ".mp4", ".mov", ".mkv", ".webm", ".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac",
    ".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".bmp", ".webp", ".heic",
    ".7z", ".rar", ".tar", ".gz", ".tgz",
}
RAW_BINARY_DIRS = (("raw-sources", "pdfs"), ("raw-sources", "00 RAW INBOX"))
GENERATED_DIRS = {"graphify-out", "__pycache__"}
GENERATED_NAMES = {".DS_Store"}
GENERATED_EXT = {".pyc", ".tmp", ".lock"}


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True)


def _private_root(root: Path, agent_id: str | None) -> str:
    explicit = agent_id.strip() if agent_id is not None else ""
    env_agent = os.environ.get("OBSIDIAN_AGENT_ID", "").strip()
    env_priv = os.environ.get("OBSIDIAN_PRIVATE_ROOT", "").strip()
    if agent_id is None and env_priv:
        try:
            return _safe_private_rel(env_priv)
        except ValueError:
            return ""
    agent = explicit if agent_id is not None else env_agent
    if not agent:
        return ""
    try:
        validate_agent_id(agent)
        resolved_priv = resolve_private_root(root, agent)
        return resolved_priv.relative_to(root.expanduser().resolve()).as_posix().rstrip("/")
    except ValueError:
        return ""


def _other_private_roots(root: Path, own_root: str) -> list[str]:
    out: list[str] = []
    routing = load_json(root / "12-shared/memory_routing.json")
    agents = routing.get("agents") if isinstance(routing, dict) else None
    if isinstance(agents, dict):
        for info in agents.values():
            if not isinstance(info, dict):
                continue
            raw = str(info.get("vault_private_root") or "").strip()
            if not raw:
                continue
            try:
                norm = _safe_private_rel(raw)
            except ValueError:
                continue
            if norm != own_root and norm not in out:
                out.append(norm)
    return out


def _matches_prefix(rel_path: str, prefix: str) -> bool:
    clean = prefix.strip("/")
    return bool(clean) and (rel_path == clean or rel_path.startswith(clean + "/"))


def classify(path: str, size: int | None, max_bytes: int, own_root: str, other_roots: tuple[str, ...] = ()) -> tuple[list[str], list[str]]:
    parts = PurePosixPath(path).parts
    suffix = PurePosixPath(path).suffix.lower()
    blockers: list[str] = []
    warnings: list[str] = []
    if any(parts[: len(d)] == d for d in RAW_BINARY_DIRS) and suffix in RAW_BINARY_EXT:
        blockers.append("RAW binary in local-only cache")
    if parts[:2] == ("raw-sources", "quarantine"):
        blockers.append("quarantined RAW file")
    if size is not None and size > max_bytes:
        blockers.append(f"file larger than {max_bytes // (1024 * 1024)} MB ({size // (1024 * 1024)} MB)")
    if GENERATED_DIRS.intersection(parts) or (parts and parts[-1] in GENERATED_NAMES) or suffix in GENERATED_EXT:
        blockers.append("generated runtime/cache artifact")
    if own_root and not _matches_prefix(path, own_root):
        matched_other = next((pref for pref in other_roots if _matches_prefix(path, pref)), "")
        if matched_other and path != matched_other:
            warnings.append(f"another agent's private root: {matched_other}/")
        elif parts and parts[0].startswith("12-") and parts[0] != "12-shared" and len(parts) > 1:
            warnings.append(f"another agent's private root: {parts[0]}/")
    return blockers, warnings


def _staged_blob_size(root: Path, git_rel: str) -> int | None:
    res = _git(root, "cat-file", "-s", f":{git_rel}")
    if res.returncode == 0:
        try:
            return int(res.stdout.decode().strip())
        except ValueError:
            return None
    return None


def run(root: Path, tracked: bool = False, max_mb: float = 20, agent_id: str | None = None) -> dict:
    root = Path(root).expanduser().resolve()
    top = _git(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        return {"mode": "read-only", "vault": str(root), "skipped": True, "reason": "vault is not a Git repository", "checked": 0, "blockers": [], "warnings": []}
    git_top = Path(top.stdout.decode().strip()).resolve()
    args = ["ls-files", "--full-name", "-z"] if tracked else ["diff", "--cached", "--no-relative", "--name-only", "-z", "--diff-filter=ACMR"]
    listed = _git(root, *args)
    if listed.returncode != 0:
        return {"mode": "read-only", "vault": str(root), "skipped": True, "reason": listed.stderr.decode().strip(), "checked": 0, "blockers": [], "warnings": []}
    names = [n for n in listed.stdout.decode("utf-8", "surrogateescape").split("\0") if n]
    own_root = _private_root(root, agent_id)
    other_roots = tuple(_other_private_roots(root, own_root)) if own_root else ()
    max_bytes = int(max_mb * 1024 * 1024)
    blockers: list[dict] = []
    warnings: list[dict] = []
    checked = 0
    for name in names:
        full = (git_top / name).resolve() if (git_top / name).exists() else git_top / name
        try:
            vault_rel = full.relative_to(root).as_posix()
        except ValueError:
            try:
                vault_rel = (git_top / name).relative_to(root).as_posix()
            except ValueError:
                continue  # outside the vault
        checked += 1
        size = full.stat().st_size if full.is_file() and not full.is_symlink() else None
        if not tracked:
            staged_size = _staged_blob_size(root, name)
            if staged_size is not None:
                size = staged_size
        b, w = classify(vault_rel, size, max_bytes, own_root, other_roots)
        blockers.extend({"path": vault_rel, "issue": issue} for issue in b)
        warnings.extend({"path": vault_rel, "issue": issue} for issue in w)
    return {
        "mode": "read-only",
        "vault": str(root),
        "skipped": False,
        "scope": "tracked" if tracked else "staged",
        "checked": checked,
        "blockers": blockers,
        "warnings": warnings,
    }


def render_md(report: dict) -> str:
    lines = ["# Git RAW guard", "", f"- vault: `{report['vault']}`"]
    if report["skipped"]:
        lines.append(f"- skipped: {report['reason']}")
        return "\n".join(lines)
    lines.append(f"- scope: {report['scope']} · files checked: {report['checked']} · blockers {len(report['blockers'])} · warnings {len(report['warnings'])}")
    for title, items in (("Blockers", report["blockers"]), ("Warnings", report["warnings"])):
        if items:
            lines += ["", f"## {title}", "", markdown_table(["path", "issue"], [[i["path"], i["issue"]] for i in items[:200]])]
    if report["blockers"]:
        lines += ["", "Unstage these files (`git restore --staged <path>`) or extend .gitignore. Do not commit RAW binaries."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--tracked", action="store_true", help="check every tracked file instead of the staged set")
    ap.add_argument("--max-mb", type=float, default=20)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    report = run(Path(args.vault), tracked=args.tracked, max_mb=args.max_mb)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report))
    return 1 if report["blockers"] else 0


if __name__ == "__main__":
    sys.exit(main())
