#!/usr/bin/env python3
"""Read-only session diagnostics for one agent's autosaved drafts.

Reports drafts in 12-<agent>/session-drafts/: counts by status, per-day counts, stale
`status: draft` files, drafts missing required frontmatter, and continuity gaps (days that
have drafts but no `- YYYY-MM-DD:` Recently Done line in memory_active.md or
memory_done_archive.md). Never writes, moves, or injects anything.

Public function: session_report(vault_root, agent, stale_days=7, today=None) -> dict with
keys blockers, warnings, counts, by_day, stale, incomplete, continuity_gaps.

Usage:
  python3 12-shared/scripts/session_registry.py [--agent A] [--stale-days 7] [--json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
from pathlib import Path

from _operator_utils import FRONTMATTER_RE, markdown_table, read_text, rel, resolve_private_root, vault_root

REQUIRED = ["type", "status", "agent_id", "session_id", "session_date", "updated"]
DONE_RE = re.compile(r"^\s*-\s+(\d{4}-\d{2}-\d{2})\b", re.M)


def _frontmatter(text: str) -> dict[str, str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}
    out: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if line.startswith((" ", "\t", "-")) or ":" not in line:
            continue
        key, value = line.split(":", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def _parse_day(value: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _parse_updated_local_day(value: str) -> dt.date | None:
    raw = (value or "").strip()
    if not raw:
        return None
    if len(raw) == 10:
        return _parse_day(raw)
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return _parse_day(raw)
    if parsed.tzinfo is not None:
        return parsed.astimezone().date()
    return parsed.date()


def _recently_done_section(text: str) -> str:
    in_section = False
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            in_section = stripped[3:].strip().lower() in {"recently done", "done"}
            continue
        if in_section:
            lines.append(line)
    return "\n".join(lines)


def private_root(vault: Path, agent: str) -> Path:
    return resolve_private_root(vault, agent)


def session_report(vault_root: Path, agent: str, stale_days: int = 7, today: dt.date | None = None) -> dict:
    root = vault_root.expanduser().resolve()
    agent = (agent or os.environ.get("OBSIDIAN_AGENT_ID", "")).strip()
    today = today or dt.date.today()
    blockers: list[str] = []
    warnings: list[str] = []
    try:
        priv = private_root(root, agent)
    except ValueError as exc:
        msg = "agent id is required (--agent or OBSIDIAN_AGENT_ID)" if not agent else str(exc)
        return {"blockers": [msg], "warnings": [], "counts": {}, "by_day": {},
                "stale": [], "incomplete": [], "continuity_gaps": [], "agent": agent, "vault": str(root)}
    drafts_dir = priv / "session-drafts"
    counts: dict[str, int] = {}
    by_day: dict[str, dict[str, int]] = {}
    stale: list[dict] = []
    incomplete: list[dict] = []
    other_agent: list[str] = []
    if not drafts_dir.is_dir():
        warnings.append(f"session drafts folder missing: {rel(drafts_dir, root)}")
    files = [p for p in sorted(drafts_dir.glob("*.md")) if p.name.lower() != "readme.md"] if drafts_dir.is_dir() else []
    for path in files:
        fm = _frontmatter(read_text(path))
        status = fm.get("status") or "missing"
        bucket = status if status in {"draft", "reviewed"} else "other"
        counts[bucket] = counts.get(bucket, 0) + 1
        day = _parse_day(fm.get("session_date", "")) or _parse_updated_local_day(fm.get("updated", ""))
        if day is None:
            day = dt.date.fromtimestamp(path.stat().st_mtime)
        key = day.isoformat()
        by_day.setdefault(key, {})
        by_day[key][bucket] = by_day[key].get(bucket, 0) + 1
        missing = [k for k in REQUIRED if not fm.get(k)]
        if missing:
            incomplete.append({"draft": rel(path, root), "missing": ", ".join(missing)})
        if fm.get("agent_id") and fm["agent_id"] != agent:
            other_agent.append(rel(path, root))
        if status == "draft" and (today - day).days > stale_days:
            stale.append({"draft": rel(path, root), "session_date": key, "age_days": (today - day).days})
    done_days = set(DONE_RE.findall(_recently_done_section(read_text(priv / "memory_active.md")))) | set(DONE_RE.findall(read_text(priv / "memory_done_archive.md")))
    gaps = sorted(day for day in by_day if day not in done_days and day != today.isoformat())
    if stale:
        warnings.append(f"{len(stale)} draft(s) older than {stale_days} days are still status: draft — run session-summary")
    if incomplete:
        warnings.append(f"{len(incomplete)} draft(s) missing required frontmatter")
    if other_agent:
        warnings.append(f"{len(other_agent)} draft(s) carry a different agent_id")
    if gaps:
        warnings.append(f"{len(gaps)} day(s) with drafts but no Recently Done entry")
    return {
        "mode": "read-only",
        "vault": str(root),
        "agent": agent,
        "drafts_dir": rel(drafts_dir, root),
        "total": len(files),
        "counts": counts,
        "by_day": dict(sorted(by_day.items())),
        "stale": stale,
        "incomplete": incomplete,
        "other_agent": other_agent,
        "continuity_gaps": gaps,
        "blockers": blockers,
        "warnings": warnings,
    }


def render_md(report: dict) -> str:
    lines = [f"# Session registry — {report['agent']}", "", f"- vault: `{report['vault']}`"]
    if report["blockers"]:
        return "\n".join(lines + ["", *[f"- BLOCKER: {b}" for b in report["blockers"]]])
    lines.append(f"- drafts: {report['total']} in `{report['drafts_dir']}/` — " + ", ".join(f"{k}={v}" for k, v in sorted(report["counts"].items())))
    lines += [f"- WARN: {w}" for w in report["warnings"]]
    recent = list(report["by_day"].items())[-14:]
    if recent:
        lines += ["", "## Recent days", "", markdown_table(["day", "draft", "reviewed", "other"],
                  [[d, c.get("draft", 0), c.get("reviewed", 0), c.get("other", 0)] for d, c in recent])]
    if report["stale"]:
        lines += ["", "## Stale drafts", "", markdown_table(["draft", "session_date", "age_days"], [[s["draft"], s["session_date"], s["age_days"]] for s in report["stale"]])]
    if report["incomplete"]:
        lines += ["", "## Incomplete frontmatter", "", markdown_table(["draft", "missing"], [[i["draft"], i["missing"]] for i in report["incomplete"]])]
    if report["continuity_gaps"]:
        lines += ["", "## Days without Recently Done", "", ", ".join(report["continuity_gaps"][-30:])]
    lines += ["", "Read-only diagnostics. Nothing is injected into session context."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report session draft diagnostics")
    parser.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    parser.add_argument("--agent", "--agent-id", dest="agent", default=os.environ.get("OBSIDIAN_AGENT_ID", ""))
    parser.add_argument("--stale-days", type=int, default=7)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = session_report(Path(args.vault), args.agent, args.stale_days)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report))
    return 1 if report["blockers"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
