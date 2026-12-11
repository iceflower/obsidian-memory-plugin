#!/usr/bin/env python3
"""Suggest the next safety checks for the memory system from its current state (read-only).

Derives a prioritized list from:
  - memory_gates results (failing blocking gates first, then advisory debt)
  - auto-apply state: auto-activated lessons still waiting for human review, recent auto-apply audit
  - vault locks with contenders (sync-file mode races that need `vault_lock.py verify`)
  - retrieval_eval baseline presence (QUALIFY needs a measured baseline before new layers)
  - Git availability of the vault (git_raw_guard and git_diff_check are skipped without it)

Public function: suggest(root, agent, gates_report=None, runtime_root=None) -> {"suggestions": [...]}.

Usage:
  python3 12-shared/scripts/next_best_tests.py [--agent A] [--hash | --no-hash] [--limit N] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from _operator_utils import FRONTMATTER_RE, markdown_table, resolve_private_root, vault_root


def _s(priority: int, area: str, why: str, command: str) -> dict:
    return {"priority": priority, "area": area, "why": why, "command": command}


def _agent_private_dir(root: Path, agent: str) -> Path | None:
    target_agent = (agent or os.environ.get("OBSIDIAN_AGENT_ID", "")).strip()
    if not target_agent:
        return None
    try:
        return resolve_private_root(root, target_agent)
    except ValueError:
        return None


def _auto_lessons(root: Path, agent: str) -> list[str]:
    priv = _agent_private_dir(root, agent)
    if priv is None:
        return []
    directory = priv / "lessons"
    out = []
    if not directory.is_dir():
        return out
    for path in sorted(directory.rglob("*.md")):
        if path.is_symlink() or path.name.casefold() == "readme.md":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")[:8192]
        m = FRONTMATTER_RE.match(text)
        if not m:
            continue
        fm_block = m.group(1)
        if re.search(r"(?m)^auto_activated:\s*true\s*$", fm_block) and not re.search(r"(?m)^human_reviewed:\s*true\s*$", fm_block):
            out.append(path.stem)
    return out


def suggest(root: Path, agent: str, gates_report: dict | None = None, runtime_root: Path | None = None, no_hash: bool = True, no_graph: bool = True) -> dict:
    items: list[dict] = []
    if gates_report is None:
        import memory_gates
        gates_report = memory_gates.run_gates(root, agent, no_hash=no_hash, no_graph=no_graph)
    for gate in gates_report.get("gates", []):
        if gate["kind"] == "blocking" and gate["status"] in {"fail", "error"}:
            items.append(_s(1, gate["gate"], f"blocking gate {gate['status']}: {gate['blockers']} blocker(s) — {gate['summary']}", gate["command"] or f"memory_gates.py --only {gate['gate']}"))
        elif gate["status"] == "error":
            items.append(_s(2, gate["gate"], f"advisory gate error: {gate['blockers']} blocker(s) — {gate['summary']}", gate["command"] or f"memory_gates.py --only {gate['gate']}"))
        elif gate["status"] == "warn":
            items.append(_s(3, gate["gate"], f"advisory debt: {gate['warnings'] + gate['blockers']} item(s) — {gate['summary']}", gate["command"]))
        elif "skipped" in gate.get("summary", "") and gate["gate"] in {"git_raw_guard", "git_diff_check"}:
            items.append(_s(4, gate["gate"], "skipped because the vault is not a Git repo; RAW/commit guards cannot protect history", "git -C <vault> init (or wait for the dedicated memory repo), then rerun memory_gates.py"))

    pending = _auto_lessons(root, agent)
    if pending:
        items.append(_s(2, "lessons", f"{len(pending)} auto-activated lesson(s) not human-reviewed: {', '.join(pending[:5])}", "lesson_review_board.py --md, then set human_reviewed: true or roll back"))

    try:
        import promotion
        import auto_apply
        runtime = runtime_root or promotion.default_runtime_root(root)
        audit = auto_apply.read_audit(runtime, 200)
        applied = [r for r in audit if r.get("decision") == "applied"]
        failed = [r for r in audit if r.get("decision") == "failed"]
        if failed:
            items.append(_s(1, "auto_apply", f"{len(failed)} auto-apply attempt(s) failed", "auto_apply.py audit"))
        if applied:
            items.append(_s(3, "auto_apply", f"{len(applied)} auto-applied proposal(s) in the audit log; spot-check them", "auto_apply.py audit"))
    except Exception:
        pass

    try:
        import vault_lock
        for lock in vault_lock.list_locks(root):
            if lock["contenders"]:
                items.append(_s(1, "locks", f"lock {lock['name']} has contenders {', '.join(lock['contenders'])} (winner {lock['holder']})", f"vault_lock.py verify --name '{lock['name']}' on each contender"))
    except Exception:
        pass

    priv = _agent_private_dir(root, agent)
    eval_dir = (priv / "retrieval-eval") if priv is not None else None
    has_baseline = bool(eval_dir and (eval_dir / "baselines").is_dir() and any((eval_dir / "baselines").glob("*.jsonl")))
    if not has_baseline:
        items.append(_s(4, "retrieval", "no retrieval_eval baseline yet; QUALIFY requires measured failures before any new retrieval/context layer", "retrieval_eval.py report, then export-baseline"))

    try:
        git = subprocess.run(["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True)
        if git.returncode == 0:
            dirty = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True).stdout.splitlines()
            if len(dirty) > 200:
                items.append(_s(3, "git", f"{len(dirty)} uncommitted vault changes; large unsynced diffs weaken sync-file locks", "commit/sync the vault, then rerun git_raw_guard.py --tracked"))
    except FileNotFoundError:
        pass

    items.sort(key=lambda x: (x["priority"], x["area"]))
    return {"vault": str(root), "agent": agent, "suggestions": items, "gates_passed": gates_report.get("passed")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--agent", default=os.environ.get("OBSIDIAN_AGENT_ID", ""))
    ap.add_argument("--runtime-root", type=Path)
    ap.add_argument("--hash", dest="hash", action="store_true", help="re-hash RAW files in raw_provenance (slow)")
    ap.add_argument("--no-hash", dest="hash", action="store_false", help="skip re-hashing RAW files (default)")
    ap.add_argument("--refresh-graph", dest="no_graph", action="store_false", help="rebuild derived graph when running wiki_lint gate")
    ap.add_argument("--no-graph", dest="no_graph", action="store_true", default=True, help="skip rebuilding derived graph (default)")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    report = suggest(Path(args.vault).expanduser().resolve(), args.agent, runtime_root=args.runtime_root, no_hash=not args.hash, no_graph=args.no_graph)
    if args.limit is not None and args.limit >= 0:
        report["suggestions"] = report["suggestions"][: args.limit]
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    rows = [[s["priority"], s["area"], s["why"], s["command"]] for s in report["suggestions"]]
    print("# Next best checks\n")
    print(markdown_table(["priority", "area", "why", "command"], rows) if rows else "Nothing to suggest — gates pass and no pending review state.")
    print("\nRead-only suggestions; nothing was run beyond read-only gates.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
