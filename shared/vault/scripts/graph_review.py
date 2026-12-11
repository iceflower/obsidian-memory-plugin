#!/usr/bin/env python3
"""Graph action review: list open GRAPH_READY actions, record decisions, build link proposals.

  list     (default, read-only) parse 12-shared/graph/graphify-out/GRAPH_READY.md (written by
           `memory.js graph` / suggest_wikilinks.py) and overlay 12-shared/graph/review-state.jsonl.
           Shows actions that are still open (no accepted/skipped/obsolete decision).
  mark     --id gq-... --status accepted|skipped|obsolete --note "..."  append one review-state
           record. Requires MEMORY_OPERATOR_APPROVED=1. Does not touch wiki pages.
  propose  --id gq-...  for an ACCEPTED `add_wikilink` action, create a promotion proposal
           (kind graph_review) that appends the wikilink to the source page's Related section.
           The proposal lives in the runtime root outside the vault; apply via promotion.py.

Public functions: load_actions(vault_root) -> list[dict], list_actions(vault_root) -> dict,
mark_action(vault_root, action_id, status, note, source) -> dict,
propose_link(vault_root, runtime_root, action_id, agent_id) -> dict.

Usage:
  python3 12-shared/scripts/graph_review.py [list] [--type add_wikilink] [--all] [--json]
  MEMORY_OPERATOR_APPROVED=1 python3 12-shared/scripts/graph_review.py mark --id gq-x --status skipped --note "reason"
  python3 12-shared/scripts/graph_review.py propose --id gq-x [--runtime-root DIR] [--agent-id A]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import tempfile
from pathlib import Path, PurePosixPath

import promotion
from _operator_utils import WIKILINK_RE, load_review_state, markdown_table, read_text, strip_markdown_code, vault_root

GRAPH_DIR = Path("12-shared/graph")
READY = GRAPH_DIR / "graphify-out" / "GRAPH_READY.md"
REVIEW_STATE = GRAPH_DIR / "review-state.jsonl"
DECISIONS = {"accepted", "skipped", "obsolete"}
RELATED_HEADINGS = ("## related", "## 관련", "## 관련 페이지", "## 관련 문서", "## see also", "## 함께 보기")


def _ready_path(vault_root: Path) -> Path:
    env_out = os.environ.get("GRAPHIFY_OUT", "").strip()
    if env_out:
        return Path(env_out).expanduser().resolve() / "GRAPH_READY.md"
    return vault_root / READY


def _review_state_path(vault_root: Path) -> Path:
    env_state = os.environ.get("GRAPHIFY_REVIEW_STATE", "").strip()
    if env_state:
        p = Path(env_state).expanduser()
        if p.is_symlink():
            raise GraphReviewError(f"review state path is a symlink: {p}")
        return p.resolve()
    cursor = vault_root
    for part in REVIEW_STATE.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise GraphReviewError(f"review state path contains a symlink: {REVIEW_STATE}")
    return vault_root / REVIEW_STATE

ACTION_RE = re.compile(r"^- \[[ xX]\] `(?P<id>gq-[0-9a-f]+)` \*\*(?P<title>.*)\*\*\s*$")
TYPE_RE = re.compile(r"^\s+- type: `(?P<type>[^`]+)`; status: `(?P<status>[^`]+)`")
REASON_RE = re.compile(r"^\s+- reason: (?P<reason>.*)$")
BLOCKED_RE = re.compile(r"^\s+- blocked_by: (?P<blocked>.*)$")
FILE_RE = re.compile(r"^\s+- `(?P<file>[^`]+)`\s*$")


class GraphReviewError(RuntimeError):
    """A graph review action is unknown, undecided, or unsafe to propose."""


def load_actions(vault_root: Path) -> list[dict]:
    """Parse GRAPH_READY.md into action dicts (id, type, title, reason, files, blocked_by, generated_status)."""
    actions: dict[str, dict] = {}
    current: dict | None = None
    for line in read_text(_ready_path(vault_root)).splitlines():
        match = ACTION_RE.match(line)
        if match:
            current = actions.setdefault(match["id"], {
                "id": match["id"], "title": match["title"], "type": "", "generated_status": "",
                "reason": "", "files": [], "blocked_by": [],
            })
            continue
        if current is None:
            continue
        if not line.startswith(" "):
            current = None
            continue
        if m := TYPE_RE.match(line):
            current["type"], current["generated_status"] = m["type"], m["status"]
        elif m := REASON_RE.match(line):
            current["reason"] = m["reason"]
        elif m := BLOCKED_RE.match(line):
            current["blocked_by"] = re.findall(r"`([^`]+)`", m["blocked"])
        elif m := FILE_RE.match(line):
            if m["file"] not in current["files"]:
                current["files"].append(m["file"])
    return list(actions.values())


def _with_state(vault_root: Path) -> list[dict]:
    state = load_review_state(_review_state_path(vault_root))
    out = []
    for action in load_actions(vault_root):
        decision = state.get(action["id"], {})
        status = decision.get("status") if decision.get("status") in DECISIONS else "open"
        out.append({**action, "status": status, "decision": decision})
    return out


def _link_still_needed(root: Path, action: dict) -> bool:
    files = action.get("files") or []
    if len(files) < 2:
        return False
    source_rel, target_rel = files[0], files[1]
    if not str(source_rel).startswith("wiki/"):
        source_rel, target_rel = target_rel, source_rel
    if not str(source_rel).startswith("wiki/"):
        return False
    try:
        src_path = _safe_wiki_page(root, source_rel, "source")
    except GraphReviewError:
        return False
    target_stem = PurePosixPath(target_rel).stem
    return not _already_linked(read_text(src_path), target_stem)


def list_actions(vault_root: Path, type_filter: str = "", include_decided: bool = False) -> dict:
    root = vault_root.expanduser().resolve()
    actions = _with_state(root)
    counts: dict[str, int] = {}
    for action in actions:
        counts[action["status"]] = counts.get(action["status"], 0) + 1
    selected = [a for a in actions if (include_decided or a["status"] == "open") and (not type_filter or a["type"] == type_filter)]
    ready = _ready_path(root)
    accepted_links = [
        a["id"]
        for a in actions
        if a["status"] == "accepted" and a["type"] == "add_wikilink" and _link_still_needed(root, a)
    ]
    return {
        "mode": "read-only",
        "vault": str(root),
        "graph_ready": READY.as_posix(),
        "graph_ready_present": ready.exists(),
        "graph_ready_updated": dt.datetime.fromtimestamp(ready.stat().st_mtime).isoformat(timespec="minutes") if ready.exists() else "",
        "counts": counts,
        "accepted_unproposed_links": accepted_links,
        "actions": selected,
    }


def mark_action(vault_root: Path, action_id: str, status: str, note: str, source: str = "") -> dict:
    if os.environ.get("MEMORY_OPERATOR_APPROVED") != "1":
        raise GraphReviewError("mark requires MEMORY_OPERATOR_APPROVED=1")
    if status not in DECISIONS:
        raise GraphReviewError(f"status must be one of: {', '.join(sorted(DECISIONS))}")
    if not re.fullmatch(r"gq-[0-9a-f]+", action_id):
        raise GraphReviewError(f"invalid action id: {action_id}")
    if not note.strip():
        raise GraphReviewError("a --note explaining the decision is required")
    root = vault_root.expanduser().resolve()
    # Older decided IDs may be absent from GRAPH_READY's capped history.
    state_path = _review_state_path(root)
    known = {a["id"] for a in load_actions(root)} | set(load_review_state(state_path))
    if action_id not in known:
        raise GraphReviewError(f"action not found in {READY.as_posix()}: {action_id} (run `memory.js graph` first)")
    record = {"id": action_id, "status": status, "reason": note.strip(), "source": source or "agent", "date": dt.date.today().isoformat()}
    state_path.parent.mkdir(parents=True, exist_ok=True)
    existing = read_text(state_path)
    if existing and not existing.endswith("\n"):
        existing += "\n"
    payload = existing + json.dumps(record, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{state_path.name}.", suffix=".tmp", dir=state_path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_path, state_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return record


def _safe_wiki_page(root: Path, relative: str, label: str) -> Path:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts or pure.suffix != ".md":
        raise GraphReviewError(f"unsafe {label} path: {relative}")
    if pure.parts[0].startswith("12-") or pure.parts[0] == "templates":
        raise GraphReviewError(f"unsafe {label} path: {relative}")
    if pure.parts[0] == "raw-sources":
        if label != "target" or (len(pure.parts) > 1 and pure.parts[1] == "quarantine"):
            raise GraphReviewError(f"unsafe {label} path: {relative}")
    elif pure.parts[0] != "wiki":
        raise GraphReviewError(f"unsafe {label} path: {relative}")
    cursor = root
    for part in pure.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise GraphReviewError(f"{label} contains a symlink component: {relative}")
    path = (root / Path(*pure.parts)).resolve()
    wiki_root = (root / "wiki").resolve()
    raw_root = (root / "raw-sources").resolve()
    if label == "source" and wiki_root not in path.parents and path.parent != wiki_root:
        raise GraphReviewError(f"unsafe {label} path escapes wiki/: {relative}")
    if label == "target" and wiki_root not in path.parents and raw_root not in path.parents:
        raise GraphReviewError(f"unsafe {label} path: {relative}")
    if root.resolve() not in path.parents:
        raise GraphReviewError(f"{label} escapes vault root: {relative}")
    if not path.is_file():
        raise GraphReviewError(f"{label} page missing: {relative}")
    return path


def _already_linked(text: str, target_stem: str) -> bool:
    for match in WIKILINK_RE.finditer(strip_markdown_code(text)):
        link = match.group(1).strip()
        if link.casefold() == target_stem.casefold() or link.rsplit("/", 1)[-1].removesuffix(".md").casefold() == target_stem.casefold():
            return True
    return False


def _add_related(text: str, link_line: str) -> str:
    lines = text.split("\n")
    in_fm = False
    fence = ""
    fence_len = 0
    start = -1
    heading_positions: dict[int, bool] = {}
    for i, raw in enumerate(lines):
        if i == 0 and raw.strip() == "---":
            in_fm = True
            continue
        if in_fm:
            if raw.strip() == "---":
                in_fm = False
            continue
        stripped = raw.lstrip()
        fm = re.match(r"^(`{3,}|~{3,})", stripped)
        if fm:
            marker = fm.group(1)
            if not fence:
                fence, fence_len = marker[0], len(marker)
            elif marker[0] == fence and len(marker) >= fence_len and stripped[len(marker):].strip() == "":
                fence, fence_len = "", 0
            continue
        if fence:
            continue
        if re.match(r"^#{1,2}\s", raw):
            heading_positions[i] = raw.strip().casefold() in RELATED_HEADINGS
            if start == -1 and heading_positions[i]:
                start = i
    if start == -1:
        return text.rstrip("\n") + f"\n\n## Related\n\n{link_line}\n"
    end = next((i for i in range(start + 1, len(lines)) if i in heading_positions), len(lines))
    body_end = end
    while body_end > start + 1 and not lines[body_end - 1].strip():
        body_end -= 1
    new_lines = lines[:body_end] + [link_line] + lines[body_end:]
    result = "\n".join(new_lines)
    return result if result.endswith("\n") else result + "\n"


def _evidence_line(path: Path) -> tuple[int, str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines, 1):
        if line.startswith("title:"):
            return index, line.strip()
    for index, line in enumerate(lines, 1):
        if line.strip() and line.strip() != "---":
            return index, line.strip()
    raise GraphReviewError(f"target page has no quotable line: {path.name}")


def propose_link(vault_root: Path, runtime_root: Path, action_id: str, agent_id: str) -> dict:
    root = vault_root.expanduser().resolve()
    promotion.ensure_runtime_root(root, runtime_root)
    action = next((a for a in _with_state(root) if a["id"] == action_id), None)
    if action is None:
        raise GraphReviewError(f"action not found: {action_id}")
    if action["type"] != "add_wikilink":
        raise GraphReviewError(f"only add_wikilink actions can be proposed, got {action['type']}")
    if action["status"] != "accepted":
        raise GraphReviewError(f"action must be accepted in review-state first (status: {action['status']})")
    if len(action["files"]) < 2:
        raise GraphReviewError("add_wikilink action needs two files")
    source_rel, target_rel = action["files"][0], action["files"][1]
    if not source_rel.startswith("wiki/"):
        source_rel, target_rel = target_rel, source_rel
    if not source_rel.startswith("wiki/"):
        raise GraphReviewError("neither page is under wiki/; RAW pages are never edited")
    source = _safe_wiki_page(root, source_rel, "source")
    target = _safe_wiki_page(root, target_rel, "target")
    source_bytes = source.read_bytes()
    text = source_bytes.decode("utf-8")
    target_stem = target.stem
    if _already_linked(text, target_stem):
        raise GraphReviewError(f"{source_rel} already links to [[{target_stem}]]; mark the action obsolete instead")
    new_text = _add_related(text, f"- [[{target_stem}]]")
    line, quote = _evidence_line(target)
    return promotion.create_proposal(
        vault_root=root,
        runtime_root=runtime_root,
        kind="graph_review",
        agent_id=agent_id,
        changes=[promotion.ChangeSpec(source_rel, new_text, f"add accepted wikilink {action_id} → [[{target_stem}]]",
                                      expected_sha256=promotion._sha(source_bytes))],
        evidence=[promotion.Evidence(target_rel, line, quote)],
        risk="adds one wikilink bullet to the source page Related section",
        verification=[f"grep -n '\\[\\[{target_stem}\\]\\]' '{source_rel}'", "python3 12-shared/scripts/wiki_lint.py"],
    )


def render_md(report: dict, limit: int) -> str:
    lines = [f"# Graph review — {dt.date.today().isoformat()}", "", f"- vault: `{report['vault']}`"]
    if not report["graph_ready_present"]:
        lines += ["", f"`{report['graph_ready']}` not found. Run `memory.js graph` first."]
        return "\n".join(lines)
    lines.append(f"- GRAPH_READY updated: {report['graph_ready_updated']}")
    lines.append("- status counts: " + ", ".join(f"{k}={v}" for k, v in sorted(report["counts"].items())))
    if report["accepted_unproposed_links"]:
        lines.append(f"- accepted add_wikilink actions (propose candidates): {len(report['accepted_unproposed_links'])}")
    lines.append("")
    rows = [[a["id"], a["type"], a["status"], a["title"], ", ".join(a["files"][:2]), "yes" if a["blocked_by"] else ""] for a in report["actions"][:limit]]
    lines.append(markdown_table(["id", "type", "status", "title", "files", "blocked"], rows) if rows else "No open actions.")
    if len(report["actions"]) > limit:
        lines.append(f"\n… {len(report['actions']) - limit} more (use --limit or --json)")
    lines += ["", "Read-only. Decide with `mark` (approval env), then `propose` accepted add_wikilink actions."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review GRAPH_READY actions")
    parser.add_argument("command", nargs="?", choices=["list", "mark", "propose"], default="list")
    parser.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    parser.add_argument("--id", dest="action_id")
    parser.add_argument("--status")
    parser.add_argument("--note", default="")
    parser.add_argument("--type", dest="type_filter", default="")
    parser.add_argument("--all", action="store_true", help="include decided actions in list")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--runtime-root", type=Path)
    parser.add_argument("--agent-id", "--agent", dest="agent_id", default=os.environ.get("OBSIDIAN_AGENT_ID", ""))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.vault).expanduser().resolve()
    try:
        if args.command == "mark":
            if not args.action_id or not args.status:
                raise GraphReviewError("mark requires --id and --status")
            result = mark_action(root, args.action_id, args.status, args.note, args.agent_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "propose":
            if not args.action_id or not args.agent_id:
                raise GraphReviewError("propose requires --id and --agent-id (or OBSIDIAN_AGENT_ID)")
            runtime_root = (args.runtime_root or promotion.default_runtime_root(root)).expanduser().resolve()
            proposal = propose_link(root, runtime_root, args.action_id, args.agent_id)
            if args.json:
                print(json.dumps({"mode": "proposal", "proposal": proposal}, ensure_ascii=False, indent=2))
            else:
                print(f"proposal {proposal['proposal_id']} created in {runtime_root} (vault unchanged)")
            return 0
        report = list_actions(root, args.type_filter, args.all)
    except (GraphReviewError, promotion.ProposalError, OSError, UnicodeError) as exc:
        print(f"graph_review: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_md(report, args.limit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
