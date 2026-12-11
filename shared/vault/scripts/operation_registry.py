#!/usr/bin/env python3
"""Declarative registry for memory-operator commands.

The registry is descriptive by design: scripts remain the implementation
source of truth, while this file makes safety posture and verification visible.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from _operator_utils import markdown_table, vault_root


@dataclass(frozen=True)
class Operation:
    name: str
    purpose: str
    mode: str
    approval_required: bool
    touched_areas: list[str]
    artifact_class: str
    verification: list[str]
    # Implementation that backs the operation: a sibling script ("wiki_lint.py", optionally with a
    # subcommand), a graph script ("graph/<file>.py") or a plugin CLI command ("cli:<command>").
    backend: str = ""


S = "python3 12-shared/scripts/"

OPERATIONS: tuple[Operation, ...] = (
    Operation("inbox_triage", "Classify local inbox items before ingest.", "read_only", False, ["raw-sources"], "advisory_report", [S + "inbox_triage.py --json"], "inbox_triage.py"),
    Operation("wiki_lint", "Check wiki schema, links, index visibility, and evidence hygiene (and refresh derived graph outputs).", "read_only", False, ["wiki", "12-shared/graph/graphify-out"], "advisory_report", [S + "wiki_lint.py --json"], "wiki_lint.py"),
    Operation("wiki_review", "List semantic-review candidates (newer evidence, oversized pages, missing limits sections, weak links) for LLM judgement.", "read_only", False, ["wiki"], "advisory_report", [S + "wiki_review.py --json"], "wiki_review.py"),
    Operation("graph_review", "Prepare graph action review batches; mark decisions and propose approved wikilinks.", "mutating", True, ["12-shared/graph", "wiki"], "review_state", [S + "graph_review.py list", "mark/propose only with MEMORY_OPERATOR_APPROVED=1; wiki edits go through promotion"], "graph_review.py"),
    Operation("promotion", "Inspect, approve, reject, and apply immutable canonical change proposals.", "mutating", True, ["wiki", "12-shared", "12-{agent}"], "promotion_records", ["show the exact patch; approve and apply only with MEMORY_OPERATOR_APPROVED=1"], "promotion.py"),
    Operation("wiki_reconcile", "Build evidence-bound Wiki update, conflict, and supersession proposals.", "mutating", True, ["wiki"], "proposal", ["verify path+line+quote evidence and keep canonical files unchanged before apply"], "wiki_reconcile.py"),
    Operation("wiki_promote", "Discover memory-to-wiki candidates, build drawer/wing/core Wiki promotion proposals, and mark memory-only items.", "mutating", True, ["wiki", "12-shared", "12-{agent}"], "proposal", [S + "wiki_promote.py candidates --json", "apply proposals via promotion.py and mark only with MEMORY_OPERATOR_APPROVED=1"], "wiki_promote.py"),
    Operation("memory_consolidate", "Build session/drawer promotion proposals without activating lessons or rewriting memory automatically.", "mutating", True, ["12-{agent}", "12-shared", "wiki"], "proposal", ["review exact changes and preserve source drafts and drawers"], "memory_consolidate.py"),
    Operation("memory_recall", "Recall scoped lexical and metadata candidates from approved memory and Wiki pages.", "read_only", False, ["12-{agent}", "12-shared", "wiki"], "advisory_report", ["exclude other private roots, drafts, RAW, and superseded memory by default"], "memory_recall.py"),
    Operation("memory_activity", "Record private activity, build approved shared activity proposals, and claim handoffs once (cross-device lease via vault_lock).", "mutating", True, ["12-shared/memory_activity.jsonl", "12-shared/locks"], "proposal", ["deduplicate events, reject secrets, and claim handoffs once"], "memory_activity.py"),
    Operation("multimodal_ingest", "Convert allowed local documents and media into RAW plus converted inputs for normal INGEST.", "mutating", True, ["raw-sources"], "raw_provenance", ["require allow roots and MEMORY_OPERATOR_APPROVED=1 for apply; never overwrite RAW"], "multimodal_ingest.py"),
    Operation("compile_drawers", "Review drawer-to-wing compile candidates and build memory_consolidate proposals.", "mutating", True, ["wiki/drawers", "wiki/wings"], "proposal", [S + "compile_drawers.py list", "apply only through promotion after review"], "compile_drawers.py"),
    Operation("skill_repo_audit", "Audit clean skill repos against installed skills.", "read_only", False, ["codex-skills", "agent-skills"], "advisory_report", [S + "skill_repo_audit.py --repo-path /path/to/repo --installed /path/to/installed"], "skill_repo_audit.py"),
    Operation("operator_readiness", "Check operator prerequisites and routing readiness.", "read_only", False, ["12-shared", "12-{agent}"], "advisory_report", [S + "operator_readiness.py --json"], "operator_readiness.py"),
    Operation("raw_inbox_import", "Import approved raw inbox files into manifest rows and converted inputs without moving RAW.", "mutating", True, ["raw-sources"], "raw_provenance", [S + "raw_inbox_import.py plan", "apply only with --apply and MEMORY_OPERATOR_APPROVED=1"], "raw_inbox_import.py"),
    Operation("pdf_conversion_plan", "Plan PDF conversion backlog without converting files.", "read_only", False, ["raw-sources"], "advisory_report", [S + "pdf_conversion_plan.py --no-hash"], "pdf_conversion_plan.py"),
    Operation("raw_provenance", "Verify RAW provenance manifest and source hashes.", "read_only", False, ["raw-sources/provenance"], "release_gate", [S + "raw_provenance.py"], "raw_provenance.py"),
    Operation("git_raw_guard", "Prevent tracked RAW binaries from entering Git history.", "read_only", False, ["raw-sources"], "release_gate", [S + "git_raw_guard.py"], "git_raw_guard.py"),
    Operation("lesson_lint", "Validate private agent lesson schema without activating lessons.", "read_only", False, ["12-{agent}/lessons"], "release_gate", ["lint lesson files before surfacing lesson candidates"], "lesson_lint.py"),
    Operation("memory_gates", "Run advisory memory-core release gates.", "read_only", False, ["12-{agent}", "12-shared", "wiki"], "release_gate", [S + "memory_gates.py check-all"], "memory_gates.py"),
    Operation("session_registry", "Report session diagnostics and draft continuity state.", "read_only", False, ["12-{agent}/session-drafts"], "advisory_report", [S + "session_registry.py --json"], "session_registry.py"),
    Operation("retrieval_eval", "Measure retrieval candidates, misses, baselines, and replay stability.", "mutating", True, ["12-{agent}/retrieval-eval", "wiki", "12-shared"], "derived_reports", [S + "retrieval_eval.py report", "export-baseline/replay/record-miss/record-skip --apply require MEMORY_OPERATOR_APPROVED=1"], "retrieval_eval.py"),
    Operation("bridge_health", "Report practical bridges between RAW, wiki, graph, lessons, and sessions.", "read_only", False, ["raw-sources", "wiki", "12-shared/graph", "12-{agent}"], "advisory_report", [S + "bridge_health.py --json"], "bridge_health.py"),
    Operation("next-best-tests", "Suggest next safety checks for the memory system.", "read_only", False, ["12-shared/scripts"], "advisory_report", [S + "next_best_tests.py"], "next_best_tests.py"),
    Operation("script_auditor", "Audit memory scripts for maintenance risks.", "read_only", False, ["12-shared/scripts"], "advisory_report", [S + "script_auditor.py"], "script_auditor.py"),
    Operation("vault_lock", "Cross-device lease locks carried by the synced vault (sync-file mode; Git push lease is a TODO).", "mutating", True, ["12-shared/locks"], "review_state", [S + "vault_lock.py list", "acquire/release/complete only with --apply and MEMORY_OPERATOR_APPROVED=1; verify after sync"], "vault_lock.py"),
    Operation("auto_apply", "Opt-in policy auto-apply of eligible own proposals and lesson activation, audited and reversible.", "mutating", True, ["wiki", "12-shared", "12-{agent}"], "promotion_records", [S + "auto_apply.py plan", "enabled only by config autoApply.enabled; rollback needs MEMORY_OPERATOR_APPROVED=1"], "auto_apply.py"),
    Operation("release-status", "Build a read-only release/push packet with repo, branch, surface, risks, checks, and post-push obligations.", "read_only", False, ["git", "12-{agent}", "12-shared", "wiki"], "advisory_report", [S + "release_status.py --repo . --intent public-obsidian-memory"], "release_status.py"),
    Operation("branch-close", "Build a read-only branch close handoff with repo state, memory context, backlog, risks, and verification commands.", "read_only", False, ["git", "12-{agent}", "12-shared/graph"], "advisory_report", [S + "branch_close_pack.py --md"], "branch_close_pack.py"),
    Operation("lesson-review", "Render a review board for private agent operational lessons before promotion or activation.", "read_only", False, ["12-{agent}/lessons"], "advisory_report", [S + "lesson_review_board.py --md"], "lesson_review_board.py"),
    Operation("release-surface-check", "Check selected release surface markers, remotes, dirty state, and public readiness without external calls.", "read_only", False, ["git", "12-shared", "public repos"], "advisory_report", [S + "release_surface_check.py --profile public-skill --md"], "release_surface_check.py"),
    Operation("decision-review", "Render a read-only board of decisions that may need durable routing into memory, wiki, lessons, runbooks, or public surfaces.", "read_only", False, ["git", "12-{agent}", "12-shared", "wiki"], "advisory_report", [S + "decision_review_board.py --md"], "decision_review_board.py"),
    Operation("decision-review-mark", "Append an approved decision-review lifecycle record for a candidate id.", "mutating", True, ["12-{agent}/decision-review"], "review_state", ["MEMORY_OPERATOR_APPROVED=1 " + S + "decision_review_board.py --mark <id> --status skipped --note '<reason>'"], "decision_review_board.py --mark"),
    Operation("session-start", "Render local memory context fallback.", "read_only", False, ["12-{agent}", "12-shared", "wiki"], "advisory_report", ["node <plugin>/scripts/memory.js context"], "cli:context"),
    Operation("session-end", "Write a non-canonical session draft (runtime hooks: PreCompact/SessionEnd/Stop).", "mutating", True, ["12-{agent}/session-drafts"], "derived_reports", ["node <plugin>/scripts/autosave.js"], "hook:autosave.js"),
    Operation("check-all", "Run release gates without mutating canonical memory.", "read_only", False, ["12-{agent}", "12-shared", "wiki", "raw-sources"], "release_gate", [S + "memory_gates.py check-all"], "memory_gates.py check-all"),
)


CLI_BACKENDS = {
    "status", "init", "done", "focus", "decision", "correction", "backlog", "search",
    "context", "drafts", "retrieve", "promote", "consolidate", "lint", "gates", "auto-apply", "setup", "op",
}
HOOK_BACKENDS = {"autosave.js"}


def backend_issues(scripts_dir: Path | None = None) -> list[str]:
    """Every operation must name an implementation that exists (sibling script, hook, or plugin CLI command)."""
    scripts_dir = scripts_dir or Path(__file__).resolve().parent
    issues = []
    for operation in OPERATIONS:
        backend = operation.backend.strip()
        if not backend:
            issues.append(f"{operation.name}: missing backend")
            continue
        if backend.startswith("cli:"):
            if backend[4:] not in CLI_BACKENDS:
                issues.append(f"{operation.name}: unknown CLI backend {backend}")
            continue
        if backend.startswith("hook:"):
            hook_name = backend[5:]
            if hook_name not in HOOK_BACKENDS:
                issues.append(f"{operation.name}: unknown hook backend {backend}")
            else:
                resolved_self = Path(__file__).resolve()
                if len(resolved_self.parents) > 3 and (resolved_self.parents[3] / "claude" / ".claude-plugin" / "plugin.json").is_file():
                    repo_scripts = resolved_self.parents[3] / "claude/scripts"
                    if repo_scripts.is_dir() and not (repo_scripts / hook_name).is_file():
                        issues.append(f"{operation.name}: hook script not found: {hook_name}")
            continue
        script = backend.split()[0]
        if not (scripts_dir / script).is_file() and not (scripts_dir.parent / script).is_file():
            issues.append(f"{operation.name}: backend script not found: {script}")
    return issues


def operations_by_name() -> dict[str, Operation]:
    return {operation.name: operation for operation in OPERATIONS}


def registry_summary() -> dict[str, int]:
    summary = {"total": len(OPERATIONS), "read_only": 0, "mutating": 0, "approval_required": 0}
    for operation in OPERATIONS:
        summary[operation.mode] = summary.get(operation.mode, 0) + 1
        if operation.approval_required:
            summary["approval_required"] += 1
    return summary


def validate_registry(scripts_dir: Path | None = None) -> list[str]:
    issues: list[str] = []
    seen: set[str] = set()
    for operation in OPERATIONS:
        if operation.name in seen:
            issues.append(f"duplicate operation: {operation.name}")
        seen.add(operation.name)
        if operation.mode not in {"read_only", "mutating"}:
            issues.append(f"{operation.name}: invalid mode {operation.mode}")
        if operation.mode == "mutating" and not operation.approval_required:
            issues.append(f"{operation.name}: mutating operation must require approval")
        if operation.mode == "read_only" and operation.approval_required:
            issues.append(f"{operation.name}: read-only operation should not require approval")
        if not operation.verification:
            issues.append(f"{operation.name}: missing verification")
    issues.extend(backend_issues(scripts_dir))
    return issues


def render_markdown(scripts_dir: Path | None = None) -> str:
    summary = registry_summary()
    issues = validate_registry(scripts_dir)
    rows = [
        [
            operation.name,
            operation.mode,
            "yes" if operation.approval_required else "no",
            operation.artifact_class,
            operation.backend,
            ", ".join(operation.touched_areas),
            "; ".join(operation.verification),
        ]
        for operation in OPERATIONS
    ]
    return "\n".join(
        [
            "# MEMORY_OPERATION_REGISTRY",
            "",
            "Descriptive registry only. Scripts remain the implementation backend; this report does not mutate canonical memory.",
            "",
            "## Summary",
            markdown_table(["metric", "count"], sorted(summary.items())),
            "",
            "## Validation",
            "\n".join(f"- {issue}" for issue in issues) if issues else "_No registry validation issues._",
            "",
            "## Operations",
            markdown_table(["name", "mode", "approval", "artifact_class", "backend", "touched_areas", "verification"], rows),
        ]
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Render the memory operation registry")
    ap.add_argument("--vault", "--root", dest="vault")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    root = Path(args.vault).expanduser().resolve() if args.vault else vault_root()
    scripts_dir = (root / "12-shared/scripts") if args.vault else None
    data = {
        "mode": "dry-run",
        "root": str(root),
        "summary": registry_summary(),
        "issues": validate_registry(scripts_dir),
        "operations": [asdict(operation) for operation in OPERATIONS],
    }
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(scripts_dir))
    raise SystemExit(1 if data["issues"] else 0)


if __name__ == "__main__":
    main()
