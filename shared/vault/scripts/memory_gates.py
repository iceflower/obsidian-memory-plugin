#!/usr/bin/env python3
"""Memory-core release gates in one command (upstream "memory_operator.py check-all").

Runs, in process and read-only:
  blocking  git_raw_guard (staged RAW/large/generated files), raw_provenance (manifest vs files),
            lesson_lint (blockers), operation_registry (validation), git diff --check (staged)
  advisory  wiki_lint counts, pdf_conversion_plan, bridge_health, operator_readiness,
            session_registry, script_auditor
Exit 1 when any blocking gate fails (exit 0 with --advisory). Never writes, never converts,
never rewrites canonical memory; `wiki_lint` refreshes derived `graphify-out/` when installed
(pass `--no-graph` to skip).

Public functions: run_gates(root, agent, ...) -> {"gates": [...], "blockers": n, "warnings": n},
GATES (ordered names).

Usage:
  python3 12-shared/scripts/memory_gates.py [check-all] [--agent A] [--no-hash] [--no-graph] [--only g1,g2] [--advisory] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable

from _operator_utils import markdown_table, resolve_private_root, vault_root

BLOCKING = ["git_raw_guard", "raw_provenance", "lesson_lint", "operation_registry", "git_diff_check"]
ADVISORY = ["wiki_lint", "pdf_conversion_plan", "bridge_health", "operator_readiness", "session_registry", "script_auditor"]
GATES = BLOCKING + ADVISORY


def _example(item: object) -> str:
    if isinstance(item, dict):
        return ": ".join(str(v) for v in item.values() if v not in (None, ""))[:200]
    return str(item)[:200]


def _gate(name: str, blockers: list, warnings: list, summary: str, command: str) -> dict:
    blocking = name in BLOCKING
    status = "fail" if blockers and blocking else ("warn" if blockers or warnings else "pass")
    return {
        "gate": name,
        "kind": "blocking" if blocking else "advisory",
        "status": status,
        "blockers": len(blockers),
        "warnings": len(warnings),
        "summary": summary,
        "examples": [_example(x) for x in (blockers or warnings)[:3]],
        "command": command,
    }


def _g_git_raw_guard(root: Path, agent: str, opts: dict) -> dict:
    import git_raw_guard
    r = git_raw_guard.run(root, agent_id=agent or None)
    summary = "skipped (vault is not a Git repo)" if r.get("skipped") else f"{r.get('checked', 0)} staged file(s) checked"
    return _gate("git_raw_guard", r.get("blockers", []), r.get("warnings", []), summary, "python3 12-shared/scripts/git_raw_guard.py")


def _g_raw_provenance(root: Path, agent: str, opts: dict) -> dict:
    import raw_provenance
    r = raw_provenance.run(root, hash_files=not opts.get("no_hash"))
    counts = r.get("counts", {})
    summary = ", ".join(f"{k} {v}" for k, v in counts.items()) if isinstance(counts, dict) else ""
    return _gate("raw_provenance", r.get("blockers", []), r.get("warnings", []), summary, "python3 12-shared/scripts/raw_provenance.py" + (" --no-hash" if opts.get("no_hash") else ""))


def _lesson_agent_scan(root: Path, agent: str) -> tuple[list[str], list[str]]:
    resolved = (agent or os.environ.get("OBSIDIAN_AGENT_ID", "")).strip()
    if resolved:
        return [resolved], []
    candidates: list[str] = []
    routing_errors: list[str] = []
    routing_path = root / "12-shared/memory_routing.json"
    if routing_path.is_file():
        try:
            routing = json.loads(routing_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(routing, dict) and isinstance(routing.get("agents"), dict):
                candidates.extend(str(k).strip() for k in routing["agents"] if str(k).strip())
        except (OSError, json.JSONDecodeError) as exc:
            routing_errors.append(f"12-shared/memory_routing.json: invalid JSON ({exc})")
    for item in sorted(root.glob("12-*")):
        if item.is_dir() and item.name != "12-shared" and (item / "lessons").is_dir():
            name = item.name[3:]
            if name and name not in candidates:
                candidates.append(name)
    seen: list[str] = []
    for name in candidates:
        try:
            priv = resolve_private_root(root, name)
        except ValueError as exc:
            routing_errors.append(f"12-shared/memory_routing.json ({name}): {exc}")
            continue
        if (priv / "lessons").is_dir() and name not in seen:
            seen.append(name)
    return seen, routing_errors


def _lesson_agents(root: Path, agent: str) -> list[str]:
    agents, _errors = _lesson_agent_scan(root, agent)
    return agents


def _g_lesson_lint(root: Path, agent: str, opts: dict) -> dict:
    import lesson_lint
    agents, routing_errors = _lesson_agent_scan(root, agent)
    findings = []
    if not agents:
        # Empty/unconfigured vault: run single default check only if caller named an agent.
        findings = []
    else:
        for name in agents:
            findings.extend(lesson_lint.lint(root, name))
    blockers = [*routing_errors, *(f"{f.file}: {f.issue}" for f in findings if f.severity == "blocker")]
    warnings = [f"{f.file}: {f.issue}" for f in findings if f.severity != "blocker"]
    return _gate("lesson_lint", blockers, warnings, f"{len(findings) + len(routing_errors)} finding(s)", f"python3 12-shared/scripts/lesson_lint.py --agent {agent or '<agent>'}")


def _g_operation_registry(root: Path, agent: str, opts: dict) -> dict:
    import operation_registry
    scripts_dir = (root / "12-shared/scripts") if (root / "12-shared/scripts").is_dir() else None
    issues = operation_registry.validate_registry(scripts_dir=scripts_dir)
    return _gate("operation_registry", issues, [], f"{len(operation_registry.OPERATIONS)} operation(s)", "python3 12-shared/scripts/operation_registry.py")


def _g_git_diff_check(root: Path, agent: str, opts: dict) -> dict:
    try:
        probe = subprocess.run(["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True)
    except FileNotFoundError:
        return _gate("git_diff_check", [], [], "skipped (git executable not found)", "git diff --cached --check")
    if probe.returncode != 0:
        return _gate("git_diff_check", [], [], "skipped (vault is not a Git repo)", "git diff --cached --check")
    try:
        out = subprocess.run(["git", "-C", str(root), "diff", "--cached", "--check"], capture_output=True, text=True)
    except FileNotFoundError:
        return _gate("git_diff_check", [], [], "skipped (git executable not found)", "git diff --cached --check")
    problems = [line for line in out.stdout.splitlines() if line.strip()]
    return _gate("git_diff_check", problems, [], "staged whitespace/conflict-marker check", "git diff --cached --check")


def _g_wiki_lint(root: Path, agent: str, opts: dict) -> dict:
    import wiki_lint
    report = wiki_lint.lint(root, opts.get("stale_days", 180), refresh_graph=not opts.get("no_graph"))
    counts = report.get("counts", {})
    debt = [f"{k}: {v}" for k, v in counts.items() if v]
    graph = report.get("graph") or {}
    if graph.get("error"):
        debt.append(f"graph_refresh: {graph['error']}")
    summary = f"{report.get('pages', 0)} page(s), {sum(counts.values())} finding(s)"
    if graph.get("refreshed"):
        summary += ", graph refreshed"
    return _gate("wiki_lint", [], debt, summary, "python3 12-shared/scripts/wiki_lint.py")


def _g_pdf_conversion_plan(root: Path, agent: str, opts: dict) -> dict:
    import pdf_conversion_plan
    r = pdf_conversion_plan.run(root, hash_files=not opts.get("no_hash"))
    counts = r.get("counts", {})
    summary = ", ".join(f"{k} {v}" for k, v in counts.items()) if isinstance(counts, dict) else ""
    return _gate("pdf_conversion_plan", r.get("blockers", []), r.get("warnings", []), summary, "python3 12-shared/scripts/pdf_conversion_plan.py")


def _g_bridge_health(root: Path, agent: str, opts: dict) -> dict:
    import bridge_health
    findings = bridge_health.collect(root, agent=agent or None)
    blockers = [f"{f.bridge}: {f.issue}" for f in findings if f.severity == "blocker"]
    warnings = [f"{f.bridge}: {f.issue}" for f in findings if f.severity != "blocker"]
    return _gate("bridge_health", blockers, warnings, f"{len(findings)} bridge finding(s)", "python3 12-shared/scripts/bridge_health.py --status")


def _g_operator_readiness(root: Path, agent: str, opts: dict) -> dict:
    import operator_readiness
    r = operator_readiness.readiness_report(root, agent)
    return _gate("operator_readiness", r.get("blockers", []), r.get("warnings", []), f"{len(r.get('checks', []))} check(s)", "python3 12-shared/scripts/operator_readiness.py")


def _g_session_registry(root: Path, agent: str, opts: dict) -> dict:
    import session_registry
    r = session_registry.session_report(root, agent)
    counts = r.get("counts", {})
    summary = ", ".join(f"{k} {v}" for k, v in counts.items()) if isinstance(counts, dict) else ""
    return _gate("session_registry", r.get("blockers", []), r.get("warnings", []), summary, "python3 12-shared/scripts/session_registry.py")


def _g_script_auditor(root: Path, agent: str, opts: dict) -> dict:
    import script_auditor
    dirs = [d for d in (root / "12-shared/scripts", root / "12-shared/graph") if d.is_dir()]
    r = script_auditor.audit_scripts(dirs)
    return _gate("script_auditor", r.get("blockers", []), r.get("warnings", []), f"{len(r.get('scripts', []))} script(s)", "python3 12-shared/scripts/script_auditor.py")


RUNNERS: dict[str, Callable[[Path, str, dict], dict]] = {
    "git_raw_guard": _g_git_raw_guard,
    "raw_provenance": _g_raw_provenance,
    "lesson_lint": _g_lesson_lint,
    "operation_registry": _g_operation_registry,
    "git_diff_check": _g_git_diff_check,
    "wiki_lint": _g_wiki_lint,
    "pdf_conversion_plan": _g_pdf_conversion_plan,
    "bridge_health": _g_bridge_health,
    "operator_readiness": _g_operator_readiness,
    "session_registry": _g_session_registry,
    "script_auditor": _g_script_auditor,
}


def run_gates(root: Path, agent: str, *, only: list[str] | None = None, no_hash: bool = False, no_graph: bool = False, stale_days: int = 180) -> dict:
    agent = (agent or os.environ.get("OBSIDIAN_AGENT_ID", "")).strip()
    opts = {"no_hash": no_hash, "no_graph": no_graph, "stale_days": stale_days}
    gates = []
    for name in GATES:
        if only and name not in only:
            continue
        try:
            gates.append(RUNNERS[name](root, agent, opts))
        except Exception as exc:  # a crashing gate must be visible, never silently pass
            gates.append({"gate": name, "kind": "blocking" if name in BLOCKING else "advisory", "status": "error", "blockers": 1, "warnings": 0, "summary": f"{type(exc).__name__}: {exc}", "examples": [], "command": ""})
    failing = [g for g in gates if g["kind"] == "blocking" and g["status"] in {"fail", "error"}]
    advisory_errors = [g for g in gates if g["kind"] == "advisory" and g["status"] == "error"]
    return {
        "vault": str(root),
        "agent": agent,
        "gates": gates,
        "blocking_failures": len(failing),
        "advisory_errors": len(advisory_errors),
        "blockers": sum(g["blockers"] for g in gates if g["kind"] == "blocking"),
        "warnings": sum(g["warnings"] + (g["blockers"] if g["kind"] == "advisory" else 0) for g in gates),
        "passed": not failing,
    }


def render_md(report: dict) -> str:
    rows = [[g["gate"], g["kind"], g["status"], g["blockers"], g["warnings"], g["summary"], "; ".join(g["examples"])[:300]] for g in report["gates"]]
    head = "PASS" if report["passed"] else f"FAIL ({report['blocking_failures']} blocking gate(s))"
    return "\n".join([
        f"# Memory gates (check-all) — {head}",
        "",
        f"- vault: `{report['vault']}` · agent: `{report['agent'] or '-'}`",
        "",
        markdown_table(["gate", "kind", "status", "blockers", "warnings", "summary", "examples"], rows),
        "",
        "Read-only. Fix blockers intentionally; advisory gates are debt, not release blockers.",
    ])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", default="check-all", choices=["check-all", "list"])
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--agent", default=os.environ.get("OBSIDIAN_AGENT_ID", ""))
    ap.add_argument("--only", default="", help="comma-separated gate names")
    ap.add_argument("--no-hash", action="store_true", help="skip re-hashing RAW files (existence checks only)")
    ap.add_argument("--no-graph", action="store_true", help="skip derived graph refresh in wiki_lint")
    ap.add_argument("--stale-days", type=int, default=180)
    ap.add_argument("--advisory", action="store_true", help="always exit 0")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.command == "list":
        print("\n".join(f"{name}\t{'blocking' if name in BLOCKING else 'advisory'}" for name in GATES))
        return 0
    only = [x.strip() for x in args.only.split(",") if x.strip()]
    unknown = [x for x in only if x not in RUNNERS]
    if unknown:
        print(f"ERROR: unknown gate(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    report = run_gates(Path(args.vault).expanduser().resolve(), args.agent, only=only or None, no_hash=args.no_hash, no_graph=args.no_graph, stale_days=args.stale_days)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report))
    return 0 if report["passed"] or args.advisory else 1


if __name__ == "__main__":
    raise SystemExit(main())
