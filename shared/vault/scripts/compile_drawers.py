#!/usr/bin/env python3
"""Review drawer -> wing compile candidates and create approval-gated compile proposals.

  list     (default, read-only) uncompiled drawers in wiki/drawers/ with owner, wing target,
           and whether a pending/approved memory_consolidate proposal already exists.
  propose  --source wiki/drawers/<drawer>.md  build one memory_consolidate proposal in the
           runtime root (outside the vault). Canonical files are NOT changed; review and apply
           with promotion.py (MEMORY_OPERATOR_APPROVED=1).

Only drawers whose agent_id is empty or equal to --agent-id are eligible for propose.

Public functions: list_candidates(vault_root, runtime_root, agent_id) -> dict,
propose(vault_root, runtime_root, source, agent_id) -> dict.

Usage:
  python3 12-shared/scripts/compile_drawers.py [list] [--agent-id A] [--json]
  python3 12-shared/scripts/compile_drawers.py propose --source wiki/drawers/x.md [--agent-id A] [--runtime-root DIR] [--json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

import memory_consolidate
import promotion
from _operator_utils import drawer_bound_wings, markdown_table, rel, vault_root, wing_stem

DRAWERS = Path("wiki/drawers")


def _proposal_index(runtime_root: Path, agent_id: str = "") -> dict[str, list[dict]]:
    """source_path -> [{proposal_id, status, agent_id}] for live memory_consolidate proposals."""
    index: dict[str, list[dict]] = {}
    proposals = runtime_root / "proposals"
    if not proposals.is_dir():
        return index
    now = dt.datetime.now(dt.timezone.utc)
    for path in sorted(proposals.glob("prop_*.json")):
        try:
            proposal = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if proposal.get("kind") != "memory_consolidate":
            continue
        prop_agent = str(proposal.get("agent_id") or "")
        status = promotion.proposal_status(runtime_root, path.stem)
        if status in {"pending", "approved"}:
            try:
                expires = dt.datetime.fromisoformat(str(proposal.get("expires_at", "")).replace("Z", "+00:00"))
                if expires.tzinfo is not None and expires <= now:
                    status = "expired"
            except ValueError:
                status = "invalid"
        for item in proposal.get("evidence", []):
            source = item.get("source_path")
            if source:
                index.setdefault(source, []).append({"proposal_id": path.stem, "status": status, "agent_id": prop_agent})
    return index


def list_candidates(vault_root: Path, runtime_root: Path, agent_id: str) -> dict:
    root = vault_root.expanduser().resolve()
    drawers_dir = root / DRAWERS
    index = _proposal_index(runtime_root, agent_id)
    candidates: list[dict] = []
    compiled = 0
    issues: list[dict] = []
    files = sorted(drawers_dir.glob("*.md")) if drawers_dir.is_dir() else []
    for path in files:
        source_rel = rel(path, root)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            issues.append({"drawer": source_rel, "issue": f"unreadable: {exc}"})
            continue
        fields = memory_consolidate.parse_frontmatter(text)
        if fields.get("type") != "drawer":
            continue
        if fields.get("compiled", "false").casefold() == "true":
            compiled += 1
            continue
        owner = fields.get("agent_id", "")
        try:
            target = memory_consolidate.wing_target(fields, path)
        except memory_consolidate.ConsolidationError as exc:
            target = ""
            issues.append({"drawer": source_rel, "issue": str(exc)})
        date = fields.get("session_date") or fields.get("created") or fields.get("updated") or ""
        matching_proposals = [
            {"proposal_id": p["proposal_id"], "status": p["status"]}
            for p in index.get(source_rel, [])
            if owner == "" or not agent_id or p.get("agent_id") == agent_id
        ]
        live = [p for p in matching_proposals if p["status"] in {"pending", "approved"}]
        bound_elsewhere = drawer_bound_wings(text) - {wing_stem(target)} if target else set()
        eligible = owner in {"", agent_id} and bool(target) and bool(date) and not live and not bound_elsewhere
        reason = ""
        if owner not in {"", agent_id}:
            reason = f"owned by {owner}"
        elif not date:
            reason = "missing session_date/created/updated"
        elif not target:
            reason = "invalid wing target"
        elif bound_elsewhere:
            reason = f"already bound to another wing ({', '.join(sorted(bound_elsewhere))})"
        elif live:
            reason = f"proposal {live[0]['proposal_id']} is {live[0]['status']}"
        candidates.append({
            "drawer": source_rel,
            "agent_id": owner,
            "session_date": date,
            "wing_target": target,
            "wing_exists": bool(target) and (root / target).exists(),
            "proposals": matching_proposals,
            "eligible": eligible,
            "reason": reason,
        })
    return {
        "mode": "read-only",
        "vault": str(root),
        "runtime_root": str(runtime_root),
        "agent_id": agent_id,
        "drawers_total": len(files),
        "compiled": compiled,
        "candidates": candidates,
        "issues": issues,
    }


def propose(vault_root: Path, runtime_root: Path, source: str, agent_id: str) -> dict:
    root = vault_root.expanduser().resolve()
    promotion.ensure_runtime_root(root, runtime_root)
    if not source.startswith(DRAWERS.as_posix() + "/"):
        raise memory_consolidate.ConsolidationError("compile_drawers only accepts sources under wiki/drawers/")
    source_rel, resolved_source = memory_consolidate.source_path(root, source, agent_id)
    fields = memory_consolidate.parse_frontmatter(resolved_source.read_text(encoding="utf-8"))
    if not fields or fields.get("type") != "drawer":
        raise memory_consolidate.ConsolidationError("source is not type: drawer")
    return memory_consolidate.consolidate(vault_root=root, runtime_root=runtime_root, source=source_rel, agent_id=agent_id)


def render_md(report: dict) -> str:
    lines = [
        f"# Drawer compile candidates — {dt.date.today().isoformat()}",
        "",
        f"- vault: `{report['vault']}`",
        f"- agent: `{report['agent_id']}`",
        f"- drawers: {report['drawers_total']} (compiled {report['compiled']}, uncompiled {len(report['candidates'])})",
        "",
    ]
    if report["candidates"]:
        lines.append(markdown_table(
            ["drawer", "agent", "date", "wing_target", "wing_exists", "eligible", "note"],
            [[c["drawer"], c["agent_id"] or "-", c["session_date"], c["wing_target"], "yes" if c["wing_exists"] else "new",
              "yes" if c["eligible"] else "no", c["reason"]] for c in report["candidates"]],
        ))
    else:
        lines.append("No uncompiled drawers.")
    if report["issues"]:
        lines += ["", "## Issues", "", markdown_table(["drawer", "issue"], [[i["drawer"], i["issue"]] for i in report["issues"]])]
    lines += ["", "Read-only. `propose --source <drawer>` creates a proposal outside the vault; apply only via promotion.py with approval."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review drawer-to-wing compile candidates")
    parser.add_argument("command", nargs="?", choices=["list", "propose"], default="list")
    parser.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    parser.add_argument("--runtime-root", "--runtime", dest="runtime_root", type=Path)
    parser.add_argument("--agent-id", "--agent", dest="agent_id", default=os.environ.get("OBSIDIAN_AGENT_ID", ""))
    parser.add_argument("--source", help="vault-relative drawer path for propose")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.vault).expanduser().resolve()
    runtime_root = (args.runtime_root or promotion.default_runtime_root(root)).expanduser().resolve()
    try:
        if args.command == "propose":
            if not args.source:
                raise memory_consolidate.ConsolidationError("propose requires --source")
            if not args.agent_id:
                raise memory_consolidate.ConsolidationError("propose requires --agent-id (or OBSIDIAN_AGENT_ID)")
            proposal = propose(root, runtime_root, args.source, args.agent_id)
            if args.json:
                print(json.dumps({"mode": "proposal", "proposal": proposal}, ensure_ascii=False, indent=2))
            else:
                print(f"proposal {proposal['proposal_id']} created in {runtime_root} ({len(proposal['changes'])} changes; vault unchanged)")
                print("review: promotion.py show --runtime-root <root> --proposal-id <id>")
            return 0
        report = list_candidates(root, runtime_root, args.agent_id)
    except (memory_consolidate.ConsolidationError, promotion.ProposalError, OSError, UnicodeError) as exc:
        print(f"compile_drawers: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
