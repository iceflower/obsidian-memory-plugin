#!/usr/bin/env python3
"""Read-only operator readiness check: prerequisites and routing before mutating vault files.

Checks Python version, vault layout (setup dirs), installed core scripts, the agent's private
memory files, routing registration, runtime root placement, optional converters, and Git.
Never creates or edits anything. Exit 1 when there are blockers.

Public function: readiness_report(vault_root, agent, runtime_root=None) -> dict with keys
blockers, warnings, info, checks.

Usage:
  python3 12-shared/scripts/operator_readiness.py [--agent A] [--runtime-root DIR] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from _operator_utils import load_json, resolve_private_root, vault_root

# Mirrors claude/scripts/setup.js DIRS.
SETUP_DIRS = [
    "wiki/summaries", "wiki/entities", "wiki/concepts", "wiki/synthesis", "wiki/domains",
    "wiki/wings", "wiki/drawers",
    "raw-sources/converted", "raw-sources/provenance", "raw-sources/pdfs", "raw-sources/00 RAW INBOX",
    "raw-sources/quarantine", "templates", "12-shared/scripts", "12-shared/graph",
]
REQUIRED_SCRIPTS = [
    "_operator_utils.py", "promotion.py", "raw_intake.py", "wiki_lint.py", "wiki_review.py", "wiki_reconcile.py",
    "wiki_promote.py", "memory_recall.py", "memory_consolidate.py", "memory_activity.py", "multimodal_ingest.py",
    "lesson_lint.py", "bridge_health.py", "operation_registry.py", "memory_gates.py", "vault_lock.py", "auto_apply.py",
]
REQUIRED_GRAPH = ["_graph_utils.py", "extract_vault.py", "suggest_wikilinks.py", "hybrid_retrieval.py"]
PRIVATE_FILES = ["memory_active.md", "memory_corrections.md", "memory_improvements_backlog.md"]
OPTIONAL_TOOLS = {"pdftotext": "PDF conversion (multimodal_ingest)", "tesseract": "image OCR (multimodal_ingest)", "git": "release/RAW guards"}


def _runtime_default(root: Path) -> Path:
    try:
        import promotion  # local module; optional for readiness itself
        return promotion.default_runtime_root(root)
    except Exception:  # pragma: no cover - promotion missing is reported separately
        import hashlib
        key = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
        return Path(os.environ.get("OBSIDIAN_MEMORY_RUNTIME_ROOT") or Path.home() / ".obsidian-memory" / "runtime" / key)


def readiness_report(vault_root: Path, agent: str, runtime_root: Path | None = None) -> dict:
    root = vault_root.expanduser().resolve()
    agent = (agent or os.environ.get("OBSIDIAN_AGENT_ID", "")).strip()
    blockers: list[str] = []
    warnings: list[str] = []
    info: list[str] = []
    checks: list[dict] = []

    def check(name: str, ok: bool, level: str, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "level": level, "detail": detail})
        if not ok:
            {"blocker": blockers, "warn": warnings, "info": info}[level].append(f"{name}: {detail}")

    check("python>=3.9", sys.version_info >= (3, 9), "blocker", sys.version.split()[0])
    check("vault exists", root.is_dir(), "blocker", str(root))
    if not root.is_dir():
        return {"mode": "read-only", "vault": str(root), "agent": agent, "blockers": blockers, "warnings": warnings, "info": info, "checks": checks}

    missing_dirs = [d for d in SETUP_DIRS if not (root / d).is_dir()]
    check("setup dirs", not missing_dirs, "blocker", "missing: " + ", ".join(missing_dirs) if missing_dirs else f"{len(SETUP_DIRS)} present")
    scripts_dir = root / "12-shared/scripts"
    missing_scripts = [s for s in REQUIRED_SCRIPTS if not (scripts_dir / s).is_file()]
    check("core scripts", not missing_scripts, "blocker", "missing: " + ", ".join(missing_scripts) if missing_scripts else f"{len(REQUIRED_SCRIPTS)} present")
    extras = sorted(p.name for p in scripts_dir.glob("*.py") if p.name not in REQUIRED_SCRIPTS) if scripts_dir.is_dir() else []
    info.append(f"additional scripts: {len(extras)}")
    missing_graph = [s for s in REQUIRED_GRAPH if not (root / "12-shared/graph" / s).is_file()]
    check("graph scripts", not missing_graph, "warn", "missing: " + ", ".join(missing_graph) if missing_graph else f"{len(REQUIRED_GRAPH)} present")
    check("wiki/AGENTS.md", (root / "wiki/AGENTS.md").is_file(), "blocker", "vault rules file")

    if not agent:
        check("agent id", False, "blocker", "pass --agent or set OBSIDIAN_AGENT_ID")
    else:
        try:
            private_root = resolve_private_root(root, agent)
        except ValueError as exc:
            check("agent id", False, "blocker", str(exc))
            private_root = None
        routing_path = root / "12-shared/memory_routing.json"
        agents_map: dict = {}
        if routing_path.is_file():
            try:
                routing = json.loads(routing_path.read_text(encoding="utf-8"))
                if not isinstance(routing, dict):
                    check("routing json", False, "blocker", f"invalid {routing_path.name}: top-level must be an object")
                elif routing.get("agents") is not None and not isinstance(routing.get("agents"), dict):
                    check("routing json", False, "blocker", f"invalid {routing_path.name}: 'agents' must be an object")
                else:
                    agents_map = routing.get("agents") or {}
            except (json.JSONDecodeError, OSError, ValueError) as exc:
                check("routing json", False, "blocker", f"invalid {routing_path.name}: {exc}")
        if private_root is not None:
            check("private root", private_root.is_dir(), "blocker", private_root.name)
            missing_private = [f for f in PRIVATE_FILES if not (private_root / f).is_file()]
            check("private memory files", not missing_private, "warn", "missing: " + ", ".join(missing_private) if missing_private else "ok")
        check("routing registration", agent in agents_map, "warn", f"{agent} in 12-shared/memory_routing.json")
        check("decisions log", (root / "12-shared/memory_decisions.md").is_file(), "warn", "12-shared/memory_decisions.md")

    runtime = (runtime_root or _runtime_default(root)).expanduser().resolve()
    inside = runtime == root or root in runtime.parents
    check("runtime root outside vault", not inside, "blocker", str(runtime))
    if runtime.exists():
        if not runtime.is_dir():
            check("runtime root directory", False, "blocker", f"not a directory: {runtime}")
        else:
            check("runtime root writable", os.access(runtime, os.W_OK), "blocker", str(runtime))
    else:
        info.append(f"runtime root not created yet: {runtime} (created on first proposal)")

    for tool, purpose in OPTIONAL_TOOLS.items():
        found = shutil.which(tool)
        check(f"tool {tool}", bool(found), "warn", found or f"not found — needed for {purpose}")
    is_git = False
    if shutil.which("git"):
        try:
            is_git = subprocess.run(["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True, timeout=10).stdout.strip() == "true"
        except (OSError, subprocess.SubprocessError):
            is_git = False
    info.append(f"vault git repo: {'yes' if is_git else 'no'}")
    checks.append({"check": "vault git repo", "ok": is_git, "level": "info", "detail": "yes" if is_git else "no"})
    return {"mode": "read-only", "vault": str(root), "agent": agent, "runtime_root": str(runtime),
            "blockers": blockers, "warnings": warnings, "info": info, "checks": checks}


def render_md(report: dict) -> str:
    lines = ["# Operator readiness", "", f"- vault: `{report['vault']}`", f"- agent: `{report['agent'] or '-'}`",
             f"- result: {'BLOCKED' if report['blockers'] else 'ready'} ({len(report['blockers'])} blocker(s), {len(report['warnings'])} warning(s))", ""]
    lines += ["| check | result | detail |", "| --- | --- | --- |"]
    for c in report["checks"]:
        mark = "ok" if c["ok"] else {"blocker": "BLOCKER", "warn": "warn", "info": "info"}[c["level"]]
        lines.append(f"| {c['check']} | {mark} | {str(c['detail']).replace('|', '/')} |")
    if report["info"]:
        lines += ["", *[f"- {i}" for i in report["info"]]]
    lines += ["", "Read-only. Nothing was created or modified."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check operator prerequisites and routing readiness")
    parser.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    parser.add_argument("--agent", "--agent-id", dest="agent", default=os.environ.get("OBSIDIAN_AGENT_ID", ""))
    parser.add_argument("--runtime-root", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = readiness_report(Path(args.vault), args.agent, args.runtime_root)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report))
    return 1 if report["blockers"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
