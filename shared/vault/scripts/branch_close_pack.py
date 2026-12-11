#!/usr/bin/env python3
"""Read-only branch close and handoff report for memory operators."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from _operator_utils import FRONTMATTER_RE, markdown_table, read_text, rel, resolve_private_root, vault_root


SCHEMA_VERSION = "branch-close-pack.v1"
DEFAULT_CAP = 25
DEFAULT_MD_LINES = 180
BRIDGE_COUNT = 9


@dataclass(frozen=True)
class Finding:
    severity: str
    code: str
    message: str


def private_base(root: Path, agent: str) -> Path:
    return resolve_private_root(root, agent)


def run_git(root: Path, args: list[str]) -> tuple[int, str, str]:
    try:
        result = subprocess.run(["git", "-C", str(root), *args], check=False, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        return 127, "", "git executable not found"
    return result.returncode, result.stdout.rstrip("\n"), result.stderr.strip()


def git(root: Path, args: list[str]) -> str:
    code, out, _err = run_git(root, args)
    return out if code == 0 else ""


def short_head(root: Path) -> str:
    return git(root, ["rev-parse", "--short", "HEAD"])


def parse_ahead_behind(root: Path, upstream: str) -> tuple[int | None, int | None]:
    if not upstream:
        return None, None
    counts = git(root, ["rev-list", "--left-right", "--count", f"HEAD...{upstream}"])
    if not counts:
        return None, None
    left, right = (counts.split() + ["0", "0"])[:2]
    try:
        return int(left), int(right)
    except ValueError:
        return None, None


def parse_status_porcelain(text: str) -> dict[str, Any]:
    staged: list[dict[str, str]] = []
    unstaged: list[dict[str, str]] = []
    untracked: list[str] = []
    for line in text.splitlines():
        if not line:
            continue
        code = line[:2]
        path = line[3:] if len(line) > 3 else line[2:].strip()
        if code == "??":
            untracked.append(path)
            continue
        if code[0] != " ":
            staged.append({"status": code[0], "path": path})
        if code[1] != " ":
            unstaged.append({"status": code[1], "path": path})
    return {"staged": staged, "unstaged": unstaged, "untracked": untracked, "clean": not staged and not unstaged and not untracked}


def cap(items: list[Any], verbose: bool) -> list[Any]:
    return items if verbose else items[:DEFAULT_CAP]


def collect_repo(root: Path) -> dict[str, Any]:
    git_code, git_out, _ = run_git(root, ["rev-parse", "--is-inside-work-tree"])
    if git_code != 0 or git_out.strip() != "true":
        return {
            "root": str(root),
            "is_git": False,
            "branch": "",
            "upstream": None,
            "head": "",
            "remote_origin": None,
            "ahead": None,
            "behind": None,
        }
    upstream = git(root, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
    ahead, behind = parse_ahead_behind(root, upstream)
    return {
        "root": str(root),
        "is_git": True,
        "branch": git(root, ["branch", "--show-current"]),
        "upstream": upstream or None,
        "head": short_head(root),
        "remote_origin": git(root, ["remote", "get-url", "origin"]) or None,
        "ahead": ahead,
        "behind": behind,
    }


def collect_recent_commits(root: Path, verbose: bool) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for line in git(root, ["log", "--oneline", "-50" if verbose else "-25"]).splitlines():
        if not line.strip():
            continue
        sha, _, subject = line.partition(" ")
        rows.append({"sha": sha, "subject": subject})
    return rows


def _section_bullets(text: str, heading_names: set[str], max_items: int) -> list[str]:
    items: list[str] = []
    in_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            title = stripped[3:].strip().lower()
            in_section = title in heading_names
            continue
        if in_section and stripped.startswith("- ") and len(stripped) > 2:
            value = stripped[2:].strip()
            if value.lower() in {"none", "(none)", "- none"}:
                continue
            items.append(value)
            if len(items) >= max_items:
                break
    return items


def recent_corrections(base: Path, max_items: int) -> list[str]:
    text = read_text(base / "memory_corrections.md")
    return [line[3:].strip() for line in text.splitlines() if line.startswith("## ")][:max_items]


def collect_memory(root: Path, agent: str, verbose: bool) -> dict[str, list[str]]:
    limit = 25 if verbose else 8
    base = private_base(root, agent)
    active_text = read_text(base / "memory_active.md")
    done_items = _section_bullets(active_text, {"recently done", "done"}, limit)
    legacy_in_progress = base / "memory_in_progress.md"
    if len(done_items) < limit and legacy_in_progress.exists():
        for item in _section_bullets(read_text(legacy_in_progress), {"done", "recently done"}, limit - len(done_items)):
            if item not in done_items:
                done_items.append(item)
    debt_items = _section_bullets(active_text, {"current focus", "blockers", "active", "next"}, limit)
    return {
        "recent_done": done_items[:limit],
        "active_debt": debt_items[:limit],
        "recent_corrections": recent_corrections(base, limit),
    }


def parse_lesson_frontmatter(path: Path) -> dict[str, Any]:
    match = FRONTMATTER_RE.match(read_text(path))
    if not match:
        return {}
    out: dict[str, Any] = {}
    for line in match.group(1).splitlines():
        if ":" not in line or line.startswith(" "):
            continue
        key, value = line.split(":", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def lesson_summary(root: Path, agent: str) -> dict[str, int]:
    out = {"draft": 0, "active": 0, "needs_review": 0}
    base = private_base(root, agent) / "lessons"
    for path in sorted(base.rglob("*.md")) if base.exists() else []:
        if path.is_symlink() or path.name.lower() == "readme.md":
            continue
        fm = parse_lesson_frontmatter(path)
        status = str(fm.get("status", ""))
        if status in out:
            out[status] += 1
        if status != "deprecated" and str(fm.get("human_reviewed", "false")).lower() != "true":
            out["needs_review"] += 1
    return out


def graph_summary(root: Path) -> dict[str, int]:
    try:
        import graph_review
        report = graph_review.list_actions(root)
        counts = report.get("counts") or {}
        state_path = graph_review._review_state_path(root)
        review_state = graph_review.load_review_state(state_path)
        open_count = int(counts.get("open", 0))
        decided = sum(int(v) for k, v in counts.items() if k != "open")
        return {
            "ready": sum(int(v) for v in counts.values()),
            "historical": max(len(review_state), decided),
            "open_without_review_state": open_count,
        }
    except Exception:
        ready_path = root / "12-shared" / "graph" / "graphify-out" / "GRAPH_READY.md"
        state_path = root / "12-shared" / "graph" / "review-state.jsonl"
        ready = read_text(ready_path)
        state_count = 0
        if state_path.exists():
            state_count = len([line for line in state_path.read_text(encoding="utf-8", errors="ignore").splitlines() if line.strip()])
        return {"ready": ready.count("`gq-"), "historical": state_count, "open_without_review_state": 0}


def bridge_summary(root: Path, agent: str) -> tuple[dict[str, int], str | None]:
    try:
        import bridge_health
        findings_list = bridge_health.collect(root, agent=agent)
        counts: dict[str, int] = {}
        unhealthy_bridges: set[str] = set()
        for item in findings_list:
            status = getattr(item, "status", "info")
            counts[status] = counts.get(status, 0) + 1
            unhealthy_bridges.add(getattr(item, "bridge", ""))
        total_bridges = len(getattr(bridge_health, "BRIDGE_NAMES", ())) or BRIDGE_COUNT
        return (
            {
                "broken": int(counts.get("broken", 0)),
                "stale": int(counts.get("stale", 0)),
                "unreviewed": int(counts.get("unreviewed", 0)),
                "healthy": max(0, total_bridges - len(unhealthy_bridges)),
            },
            None,
        )
    except Exception as exc:
        return {"broken": 0, "stale": 0, "unreviewed": 0, "healthy": 0}, f"{type(exc).__name__}: {exc}"


def lesson_lint_blockers(root: Path, agent: str) -> tuple[int, str | None]:
    try:
        from lesson_lint import lint
        return len([item for item in lint(root, agent) if item.severity == "blocker"]), None
    except Exception as exc:
        return 0, f"{type(exc).__name__}: {exc}"


def findings(
    repo: dict[str, Any],
    working_tree: dict[str, Any],
    backlog: dict[str, Any],
    root: Path,
    agent: str,
    bridge_error: str | None = None,
) -> list[Finding]:
    out: list[Finding] = []
    if repo.get("is_git", True):
        if working_tree["staged"]:
            out.append(Finding("blocker", "staged_scope_present", "Staged files are present; review scope before closing the branch."))
        if working_tree["unstaged"] or working_tree["untracked"]:
            out.append(Finding("blocker", "dirty_worktree", "Working tree is not clean; handoff can be incomplete."))
        if not repo.get("upstream"):
            out.append(Finding("blocker", "missing_upstream", "Branch has no upstream; sync target is unclear."))
        if repo.get("behind"):
            out.append(Finding("blocker", "branch_behind_upstream", "Local branch is behind upstream."))
    else:
        out.append(Finding("info", "not_a_git_repo", "Directory is not a Git repository; git handoff checks skipped."))
    lint_blockers, lint_error = lesson_lint_blockers(root, agent)
    if lint_error:
        out.append(Finding("blocker", "lesson_lint_error", f"lesson_lint failed: {lint_error}"))
    elif lint_blockers:
        out.append(Finding("blocker", "lesson_lint_blockers", "lesson_lint reports blocker findings."))
    if bridge_error:
        out.append(Finding("blocker", "bridge_health_error", f"bridge_health failed: {bridge_error}"))
    elif int(backlog["bridges"].get("broken", 0)) > 0:
        out.append(Finding("blocker", "bridge_broken", "bridge_health reports broken bridges."))
    return out


def collect(root: Path, agent: str | None = None, verbose: bool = False) -> dict[str, Any]:
    resolved_agent = agent if agent is not None else (os.environ.get("OBSIDIAN_AGENT_ID") or "agent")
    repo = collect_repo(root)
    working_tree = parse_status_porcelain(git(root, ["status", "--porcelain"]) if repo.get("is_git", True) else "")
    init_error: str | None = None
    try:
        memory = collect_memory(root, resolved_agent, verbose)
        lessons = lesson_summary(root, resolved_agent)
    except ValueError as exc:
        memory = {"recent_done": [], "active_debt": [], "recent_corrections": []}
        lessons = {"draft": 0, "active": 0, "needs_review": 0}
        init_error = str(exc)
    bridges, bridge_error = bridge_summary(root, resolved_agent)
    backlog = {"lessons": lessons, "graph": graph_summary(root), "bridges": bridges}
    result = {
        "schema_version": SCHEMA_VERSION,
        "mode": "dry-run",
        "agent": resolved_agent,
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "repo": repo,
        "working_tree": {
            "staged": cap(working_tree["staged"], verbose),
            "unstaged": cap(working_tree["unstaged"], verbose),
            "untracked": cap(working_tree["untracked"], verbose),
            "counts": {
                "staged": len(working_tree["staged"]),
                "unstaged": len(working_tree["unstaged"]),
                "untracked": len(working_tree["untracked"]),
            },
            "clean": working_tree["clean"],
        },
        "recent_commits": cap(collect_recent_commits(root, verbose) if repo.get("is_git", True) else [], verbose),
        "memory": memory,
        "backlog": backlog,
        "handoff": {
            "done_candidates": memory["recent_done"][:8],
            "remaining_candidates": memory["active_debt"][:8],
            "risks": [],
            "next_branch_recommendation": "Create a short branch from the current upstream after handoff review.",
        },
        "verification_commands": [
            "git status --short --branch",
            "python3 12-shared/scripts/lesson_review_board.py --md",
            "python3 12-shared/scripts/release_surface_check.py --profile public-skill --md",
            "run the repo's release gates",
        ],
        "findings": [],
    }
    computed_findings = findings(repo, working_tree, backlog, root, resolved_agent, bridge_error=bridge_error)
    if init_error:
        computed_findings.append(Finding("blocker", "invalid_agent_root", init_error))
    result["findings"] = [asdict(item) for item in computed_findings]
    result["handoff"]["risks"] = [item["message"] for item in result["findings"] if item["severity"] != "info"]
    return result


def render_markdown(report: dict[str, Any], verbose: bool) -> str:
    repo = report["repo"]
    wt = report["working_tree"]
    lines = [
        "# BRANCH_CLOSE dry-run",
        "",
        "Nothing changed. This report only gathers branch-close context.",
        "",
        "## Repo",
        markdown_table(
            ["field", "value"],
            [["root", repo["root"]], ["branch", repo["branch"]], ["upstream", repo["upstream"]], ["head", repo["head"]], ["ahead/behind", f"{repo['ahead']}/{repo['behind']}"]],
        ),
        "",
        "## Working Tree",
        markdown_table(
            ["kind", "count"],
            [
                ["staged", wt.get("counts", {}).get("staged", len(wt["staged"]))],
                ["unstaged", wt.get("counts", {}).get("unstaged", len(wt["unstaged"]))],
                ["untracked", wt.get("counts", {}).get("untracked", len(wt["untracked"]))],
                ["clean", wt["clean"]],
            ],
        ),
        "",
        "## Backlog",
        markdown_table(["area", "summary"], [["lessons", report["backlog"]["lessons"]], ["graph", report["backlog"]["graph"]], ["bridges", report["backlog"]["bridges"]]]),
        "",
        "## Findings",
        markdown_table(["severity", "code", "message"], ([f["severity"], f["code"], f["message"]] for f in report["findings"])) if report["findings"] else "_No findings._",
        "",
        "## Recent Commits",
        "\n".join(f"- `{c['sha']}` {c['subject']}" for c in report["recent_commits"]) or "_No commits._",
        "",
        "## Handoff Skeleton",
        "### Done Candidates",
        "\n".join(f"- {item}" for item in report["handoff"]["done_candidates"]) or "- review required",
        "",
        "### Remaining Candidates",
        "\n".join(f"- {item}" for item in report["handoff"]["remaining_candidates"]) or "- review required",
        "",
        "### Risks",
        "\n".join(f"- {item}" for item in report["handoff"]["risks"]) or "- none detected",
        "",
        "### Next Branch",
        f"- {report['handoff']['next_branch_recommendation']}",
        "",
        "## Verification",
        "\n".join(f"- `{cmd}`" for cmd in report["verification_commands"]),
    ]
    rendered = "\n".join(lines)
    if verbose:
        return rendered
    return "\n".join(rendered.splitlines()[:DEFAULT_MD_LINES])


def main() -> None:
    ap = argparse.ArgumentParser(description="Build a read-only branch close pack")
    fmt = ap.add_mutually_exclusive_group()
    fmt.add_argument("--md", action="store_true")
    fmt.add_argument("--json", action="store_true")
    ap.add_argument("--root", "--vault", dest="root", default=str(vault_root()))
    ap.add_argument("--agent", default=os.environ.get("OBSIDIAN_AGENT_ID") or "agent")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    report = collect(root, args.agent, args.verbose)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(report, args.verbose))
    raise SystemExit(2 if any(item["severity"] == "blocker" for item in report["findings"]) else 0)


if __name__ == "__main__":
    main()
