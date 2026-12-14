#!/usr/bin/env python3
"""Create approval-gated memory consolidation proposals without applying them."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath

import promotion
import wiki_promote
from _operator_utils import (
    FRONTMATTER_RE,
    drawer_bound_wings,
    frontmatter_list,
    off_topic_drawer_items,
    resolve_private_root,
    strip_frontmatter,
    validate_agent_id,
    vault_root,
)
from _operator_utils import wing_stem as wing_key  # `wing_stem` is a local name below


class ConsolidationError(RuntimeError):
    """A consolidation source or target is unsafe or ineligible."""


def parse_frontmatter(text: str) -> dict[str, str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if line.startswith((" ", "\t", "-")) or ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip().strip('"').strip("'")
    return fields


def replace_frontmatter_field(text: str, key: str, value: str) -> str:
    match = FRONTMATTER_RE.match(text)
    if not match:
        raise ConsolidationError("source is missing YAML frontmatter")
    block = match.group(1)
    nl = "\r\n" if "\r\n" in block or text.startswith("---\r\n") else "\n"
    pattern = re.compile(rf"(?m)^{re.escape(key)}:.*(?:\n[ \t]+.*)*$")
    replacement = f"{key}: {value}"
    if pattern.search(block):
        block = pattern.sub(replacement, block, count=1)
    else:
        stripped = block.rstrip("\r\n")
        block = (f"{stripped}{nl}" if stripped else "") + f"{replacement}{nl}"
    return text[: match.start(1)] + block + text[match.end(1) :]


def reject_symlink_components(vault_root: Path, relative: str) -> None:
    cursor = vault_root
    for part in PurePosixPath(relative).parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ConsolidationError(f"path contains a symlink component and escapes the current agent/canonical boundary: {relative}")


def _private_rel(vault_root: Path, agent_id: str, private_root: str | None = None) -> str:
    root = vault_root.expanduser().resolve()
    try:
        resolved = resolve_private_root(root, agent_id, private_root)
        return resolved.relative_to(root).as_posix().rstrip("/")
    except ValueError as exc:
        raise ConsolidationError(str(exc)) from exc


def source_path(vault_root: Path, source: str, agent_id: str, private_root: str | None = None) -> tuple[str, Path]:
    try:
        agent_id = validate_agent_id(agent_id)
    except ValueError as exc:
        raise ConsolidationError(str(exc)) from exc
    pure = PurePosixPath(source)
    if pure.is_absolute() or ".." in pure.parts:
        raise ConsolidationError("source must be a safe vault-relative path")
    priv_rel = _private_rel(vault_root, agent_id, private_root)
    session_prefix = PurePosixPath(priv_rel) / "session-drafts"
    drawer_prefix = PurePosixPath("wiki/drawers")
    if session_prefix in pure.parents:
        prefix = session_prefix
    elif drawer_prefix in pure.parents:
        prefix = drawer_prefix
    else:
        raise ConsolidationError("source must be in the current agent's session-drafts root or wiki/drawers")
    if pure.suffix != ".md":
        raise ConsolidationError("consolidation source must be a markdown file")
    reject_symlink_components(vault_root, pure.as_posix())
    root = vault_root.resolve()
    path = (root / Path(*pure.parts)).resolve()
    allowed_root = (root / Path(*prefix.parts)).resolve()
    if allowed_root not in path.parents:
        raise ConsolidationError("resolved source escapes the current agent's session-drafts root")
    if root not in path.parents or not path.is_file():
        raise ConsolidationError(f"consolidation source is missing: {pure.as_posix()}")
    return pure.as_posix(), path


def render_drawer(source_rel: str, source_text: str, fields: dict[str, str], stem: str) -> str:
    date = fields.get("session_date") or fields.get("created")
    if not date:
        raise ConsolidationError("session draft requires session_date or created frontmatter")
    drawer_stem = stem.removeprefix("draft-")
    title = f"Drawer — {drawer_stem}"
    body = strip_frontmatter(source_text).lstrip("\n")
    return f"""---
title: \"{title}\"
type: drawer
created: {date}
updated: {date}
session_date: {date}
agent_id: \"{fields.get('agent_id', '')}\"
compiled: false
wings_updated: []
domain: []
tags:
  - wiki
  - wiki/drawer
status: locked
confidence: high
valid_from: {date}
valid_to:
supersedes:
superseded_by:
source: \"conversation/session\"
source_draft: \"{source_rel}\"
---

{body}"""


def section_items(text: str, names: set[str]) -> list[tuple[str, int]]:
    items: list[tuple[str, int]] = []
    current = ""
    for line_number, line in enumerate(text.splitlines(), 1):
        if line.startswith("## "):
            current = line[3:].strip().casefold()
        elif current in names and line.strip().startswith("- "):
            value = line.strip()[2:].strip()
            if value and value not in {"(none)", "-"}:
                items.append((value, line_number))
    return items


def evidence_for(source_rel: str, source_text: str, line_number: int) -> promotion.Evidence:
    quote = source_text.splitlines()[line_number - 1].strip()
    quote = quote[2:].strip() if quote.startswith("- ") else quote
    if not quote:
        raise ConsolidationError(f"empty evidence at {source_rel}:{line_number}")
    return promotion.Evidence(source_rel, line_number, quote)


def ensure_target_contained(vault_root: Path, target: str, allowed_prefix: str, label: str) -> None:
    try:
        reject_symlink_components(vault_root, target)
    except ConsolidationError as exc:
        raise ConsolidationError(f"{label}: {exc}") from exc
    allowed_root = (vault_root / allowed_prefix).resolve()
    resolved = (vault_root / target).resolve()
    if resolved != allowed_root and allowed_root not in resolved.parents:
        raise ConsolidationError(f"{label} escapes {allowed_prefix}: {target}")


def wing_target(fields: dict[str, str], source_path_value: Path) -> str:
    target = fields.get("wing_target", "").strip()
    if not target:
        raw_title = fields.get("title", "") or source_path_value.stem
        slug = re.sub(r"[\W_]+", "-", raw_title.casefold(), flags=re.UNICODE).strip("-")
        if not slug:
            slug = re.sub(r"[\W_]+", "-", source_path_value.stem.casefold(), flags=re.UNICODE).strip("-") or "drawer-wing"
        target = f"wiki/wings/{slug}.md"
    pure = PurePosixPath(target)
    if pure.is_absolute() or ".." in pure.parts or pure.parts[:2] != ("wiki", "wings") or pure.suffix != ".md" or not pure.stem:
        raise ConsolidationError("wing_target must be a safe markdown path under wiki/wings")
    return pure.as_posix()


def render_wing(source_rel: str, source_text: str, fields: dict[str, str], target: str) -> str:
    source_stem = Path(source_rel).stem
    date = fields.get("session_date") or fields.get("created") or fields.get("updated")
    if not date:
        raise ConsolidationError("drawer requires session_date, created, or updated frontmatter")
    done = section_items(source_text, {"what was done"})
    discoveries = section_items(source_text, {"discoveries & insights", "discoveries"})
    decisions = section_items(source_text, {"decisions made", "decisions"})

    def bullets(items: list[tuple[str, int]]) -> str:
        return "\n".join(f"- {value} ← [[{source_stem}]]" for value, _ in items) or f"- See [[{source_stem}]]."

    keywords_json = json.dumps(frontmatter_list(source_text, "topic_keywords"), ensure_ascii=False)
    return f"""---
title: {json.dumps(fields.get('title', Path(target).stem), ensure_ascii=False)}
type: wing
wing_type: project
created: {date}
updated: {date}
topic_keywords: {keywords_json}
domain: []
status: active
confidence: medium
valid_from: {date}
valid_to:
supersedes:
superseded_by:
source: \"[[{source_stem}]]\"
tags:
  - wiki
  - wiki/wing
  - wing/project
---

## Current State
{bullets(done)}

## Discoveries
{bullets(discoveries)}

## Decisions
{bullets(decisions)}

## Source Evidence
- Drawers: [[{source_stem}]]
"""


def render_decisions(old_text: str, items: list[tuple[str, int]], source_rel: str, agent_id: str, date: str) -> str:
    text = old_text or "---\ntype: memory-decisions\n---\n\nAppend-only log of durable decision candidates.\n"
    for value, line_number in items:
        body = value.rstrip(".")
        line = f"- {date}: {body}. Attribution: agent ({agent_id}). Status: review. Source: {source_rel}:{line_number}."
        text = text.rstrip("\n") + "\n" + line + "\n"
    return replace_frontmatter_field(text, "updated", date) if text.startswith("---") else text


def render_lesson(value: str, line_number: int, source_rel: str, agent_id: str, date: str, private_rel: str | None = None) -> tuple[str, str]:
    value = re.sub(r"^(?:lesson|correction|교훈|실수)\s*:\s*", "", value, flags=re.IGNORECASE)
    digest = hashlib.sha1(f"{source_rel}:{line_number}:{value}".encode("utf-8")).hexdigest()[:12]
    lesson_id = f"case-{digest}"
    quoted = json.dumps(value, ensure_ascii=False)
    source = json.dumps(f"{source_rel}:{line_number}", ensure_ascii=False)
    text = f"""---
id: {lesson_id}
type: case
status: draft
created: {date}
updated: {date}
source: {source}
confidence_1_5: 2
impact_1_5: 2
confirmed_count: 0
contradicted_count: 0
human_reviewed: false
anchors:
  domain: memory
  situation: consolidation
  trigger: review
  stakes: unknown
  actors: {agent_id}
  environment: unknown
  circumstances: unknown
  purpose: review
  method: unknown
summary: {quoted}
rule: {quoted}
evidence:
  - source: {source}
    line: {line_number}
    quote: {quoted}
---

# Review candidate

{quoted}

Status: draft. Human review is required before activation.
"""
    root_rel = (private_rel or f"12-{agent_id}").rstrip("/")
    return f"{root_rel}/lessons/{lesson_id}.md", text


def verify_expected_targets(vault_root: Path, changes: list[promotion.ChangeSpec], expected_sha256: dict[str, str | None] | None) -> None:
    if not expected_sha256:
        return
    targets = {item.target_path for item in changes}
    unknown = set(expected_sha256) - targets
    if unknown:
        raise ConsolidationError(f"expected hash names a non-target: {sorted(unknown)[0]}")
    for target, expected in expected_sha256.items():
        path = vault_root / target
        actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
        if expected is not None and not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ConsolidationError(f"invalid expected SHA-256 for {target}")
        if actual != expected:
            raise ConsolidationError(f"stale target: {target} changed after the consolidation plan was built")


def merged_wings_updated(source_text: str, fields: dict[str, str], target: str) -> str:
    raw = fields.get("wings_updated", "[]").strip()
    existing: list[str] = []
    if raw.startswith("["):
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConsolidationError("wings_updated must be a YAML string list") from exc
        if not isinstance(loaded, list) or not all(isinstance(item, str) for item in loaded):
            raise ConsolidationError("wings_updated must be a YAML string list")
        existing = loaded
    else:
        match = re.search(r"(?m)^wings_updated:\s*\n((?:[ \t]+-.*(?:\n|$))*)", source_text)
        if match:
            for line in match.group(1).splitlines():
                existing.append(line.strip()[1:].strip().strip('"').strip("'"))
    if target not in existing:
        existing.append(target)
    return json.dumps(existing, ensure_ascii=False)


def _existing_decision_index(old_decisions: str) -> tuple[set[str], set[str]]:
    bodies: set[str] = set()
    sources: set[str] = set()
    for line in strip_frontmatter(old_decisions).splitlines():
        if not line.strip().startswith("- "):
            continue
        status_m = re.search(r"\bStatus:\s*([A-Za-z_-]+)", line, flags=re.IGNORECASE)
        if status_m and status_m.group(1).casefold() in {"superseded", "archived"}:
            continue
        src_m = re.search(r"\bSource:\s*([^\s.]+:\d+)", line, flags=re.IGNORECASE)
        if src_m:
            sources.add(src_m.group(1).casefold())
        rest = re.sub(r"^\s*-\s*(?:\d{4}-\d{2}-\d{2}:\s*)?", "", line)
        body = re.sub(r"(?:^|\.\s+|\s+)(?:Attribution|Status|Source|Superseded-by):.*$", "", rest).strip()
        norm = " ".join(body.rstrip(".").casefold().split())
        if norm:
            bodies.add(norm)
    return bodies, sources


def consolidate_drawer(vault_root: Path, runtime_root: Path, source_rel: str, path: Path, source_text: str, fields: dict[str, str], agent_id: str, expected_sha256: dict[str, str | None] | None = None, private_root: str | None = None) -> dict:
    if fields.get("compiled", "false").casefold() == "true":
        raise ConsolidationError("drawer is already compiled")
    if fields.get("agent_id") not in {"", agent_id}:
        raise ConsolidationError("drawer belongs to a different agent")
    date = fields.get("session_date") or fields.get("created") or fields.get("updated")
    if not date:
        raise ConsolidationError("drawer requires session_date, created, or updated frontmatter")
    target = wing_target(fields, path)
    ensure_target_contained(vault_root, target, "wiki/wings", "wing target")
    # One drawer = one topic: a drawer already bound to another wing is never compiled into
    # a second one, and when the topic is declared (the wing's topic_keywords, else the
    # drawer's own) every knowledge item must mention it.
    other_wings = drawer_bound_wings(source_text) - {wing_key(target)}
    if other_wings:
        raise ConsolidationError(
            f"drawer is already bound to wing(s) {', '.join(sorted(other_wings))}; a drawer belongs to one wing (target {target})"
        )
    wing_path = vault_root / target
    keywords = frontmatter_list(wing_path.read_text(encoding="utf-8"), "topic_keywords") if wing_path.is_file() else []
    keywords = keywords or frontmatter_list(source_text, "topic_keywords")
    if keywords:
        off_topic = off_topic_drawer_items(source_text, keywords)
        if off_topic:
            shown = "; ".join(f"line {n}: {' '.join(item.split())[:80]}" for n, item in off_topic[:5])
            raise ConsolidationError(
                f"drawer mixes topics: {len(off_topic)} item(s) mention none of the topic keywords ({', '.join(keywords)}) of {target} — {shown}; "
                "promote the other topics separately instead of compiling them into this wing"
            )
    if wing_path.exists():
        old_wing = wing_path.read_text(encoding="utf-8")
        if f"[[{path.stem}]]" in old_wing or source_rel in old_wing:
            raise ConsolidationError(f"duplicate wing promotion for {source_rel}: {target}")
        addition = render_wing(source_rel, source_text, fields, target)
        addition_body = strip_frontmatter(addition).lstrip("\n")
        wing_text = old_wing.rstrip("\n") + f"\n\n## Consolidated Session {date}\n\n" + addition_body
        if FRONTMATTER_RE.match(old_wing):
            wing_text = replace_frontmatter_field(wing_text, "updated", date)
    else:
        wing_text = render_wing(source_rel, source_text, fields, target)
    decisions = section_items(source_text, {"decisions made", "decisions"})
    lessons = section_items(source_text, {"lesson candidates", "lessons", "corrections"})
    wing_evidence = section_items(source_text, {"what was done", "discoveries & insights", "discoveries"})
    changes = [promotion.ChangeSpec(target, wing_text, "compile drawer into a wing")]
    evidence = [evidence_for(source_rel, source_text, line) for _, line in [*wing_evidence, *decisions, *lessons]]
    if decisions:
        decision_path = vault_root / "12-shared/memory_decisions.md"
        ensure_target_contained(vault_root, "12-shared/memory_decisions.md", "12-shared", "decision target")
        old_decisions = decision_path.read_text(encoding="utf-8") if decision_path.exists() else ""
        existing_bodies, existing_sources = _existing_decision_index(old_decisions)
        for value, line_number in decisions:
            normalized_value = " ".join(value.rstrip(".").casefold().split())
            source_reference = f"{source_rel}:{line_number}".casefold()
            if normalized_value in existing_bodies or source_reference in existing_sources:
                raise ConsolidationError(f"duplicate decision candidate from {source_rel}:{line_number}")
        changes.append(promotion.ChangeSpec("12-shared/memory_decisions.md", render_decisions(old_decisions, decisions, source_rel, agent_id, date), "add durable decision review candidates"))
    priv_rel = _private_rel(vault_root, agent_id, private_root)
    for value, line_number in lessons:
        lesson_path, lesson_text = render_lesson(value, line_number, source_rel, agent_id, date, priv_rel)
        ensure_target_contained(vault_root, lesson_path, f"{priv_rel}/lessons", "lesson target")
        if (vault_root / lesson_path).exists():
            raise ConsolidationError(f"duplicate lesson candidate: {lesson_path}")
        changes.append(promotion.ChangeSpec(lesson_path, lesson_text, "add an unapproved draft lesson candidate"))
    drawer_text = replace_frontmatter_field(source_text, "compiled", "true")
    drawer_text = replace_frontmatter_field(drawer_text, "wings_updated", merged_wings_updated(source_text, fields, target))
    drawer_text = replace_frontmatter_field(drawer_text, "updated", date)
    changes.append(promotion.ChangeSpec(source_rel, drawer_text, "mark drawer compiled and record its wing"))
    index_path = vault_root / "wiki/index.md"
    log_path = vault_root / "wiki/log.md"
    if index_path.is_file() and log_path.is_file():
        wing_fm = parse_frontmatter(wing_text)
        next_index = wiki_promote._update_index(index_path.read_text(encoding="utf-8"), [(target, "wings", wing_fm)], date)
        changes.append(promotion.ChangeSpec("wiki/index.md", next_index, "update wiki index for compiled wing"))
        wing_stem = PurePosixPath(target).stem
        log_entry = "\n".join([f"## {date} — CONSOLIDATE | {wing_stem}", "", f"- Drawer: [[{path.stem}]]", f"- Wing: [[{wing_stem}]]", ""])
        next_log = wiki_promote._insert_log_entry(log_path.read_text(encoding="utf-8"), log_entry)
        changes.append(promotion.ChangeSpec("wiki/log.md", next_log, "record drawer consolidation in wiki log"))
    if not evidence:
        evidence = [evidence_for(source_rel, source_text, 1)]
    verify_expected_targets(vault_root, changes, expected_sha256)
    return promotion.create_proposal(
        vault_root=vault_root,
        runtime_root=runtime_root,
        kind="memory_consolidate",
        agent_id=agent_id,
        changes=changes,
        evidence=evidence,
        risk="creates or updates wiki and review candidates and marks the drawer compiled only after approval",
        verification=["verify one proposal contains every wing, candidate, and drawer change", "verify source drawer remains present"],
    )


def reject_duplicate_proposal(runtime_root: Path, source_rel: str, agent_id: str, *, check_all_agents: bool = False) -> None:
    proposals = runtime_root / "proposals"
    if not proposals.exists():
        return
    for path in sorted(proposals.glob("prop_*.json")):
        try:
            proposal = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConsolidationError(f"cannot validate existing proposal {path.name}: {exc}") from exc
        if proposal.get("kind") != "memory_consolidate" or (not check_all_agents and proposal.get("agent_id") != agent_id):
            continue
        if source_rel not in {item.get("source_path") for item in proposal.get("evidence", [])}:
            continue
        records_path = runtime_root / "promotion-records" / f"{path.stem}.jsonl"
        status = proposal.get("status", "pending")
        if records_path.exists():
            records = []
            for line in records_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            if records:
                status = records[-1].get("status", status)
        if status in {"pending", "approved"}:
            try:
                expires_at = dt.datetime.fromisoformat(str(proposal.get("expires_at", "")).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ConsolidationError(f"invalid expiry in existing proposal: {path.stem}") from exc
            if expires_at.tzinfo is not None and expires_at <= dt.datetime.now(dt.timezone.utc):
                continue
        if status != "rejected":
            raise ConsolidationError(f"duplicate consolidation for {source_rel}: {path.stem} is {status}")


def consolidate(*, vault_root: Path, runtime_root: Path, source: str, agent_id: str, expected_sha256: dict[str, str | None] | None = None, private_root: str | None = None) -> dict:
    source_rel, path = source_path(vault_root, source, agent_id, private_root)
    source_text = path.read_text(encoding="utf-8")
    fields = parse_frontmatter(source_text)
    unowned_drawer = fields.get("type") == "drawer" and fields.get("agent_id", "") == ""
    reject_duplicate_proposal(runtime_root, source_rel, agent_id, check_all_agents=unowned_drawer)
    if fields.get("type") == "drawer":
        return consolidate_drawer(vault_root, runtime_root, source_rel, path, source_text, fields, agent_id, expected_sha256, private_root)
    if fields.get("type") != "session-draft":
        raise ConsolidationError("source must have type: session-draft or drawer")
    if fields.get("status") != "draft":
        raise ConsolidationError(f"only status: draft session drafts can be consolidated, got {fields.get('status', 'missing')}")
    if fields.get("agent_id") not in {"", agent_id}:
        raise ConsolidationError("session draft belongs to a different agent")
    drawer_stem = path.stem.replace("draft-", "drawer-", 1) if path.stem.startswith("draft-") else "drawer-" + path.stem
    drawer_rel = f"wiki/drawers/{drawer_stem}.md"
    ensure_target_contained(vault_root, drawer_rel, "wiki/drawers", "drawer target")
    if (vault_root / drawer_rel).exists():
        raise ConsolidationError(f"duplicate drawer for {source_rel}: {drawer_rel}")
    drawer_text = render_drawer(source_rel, source_text, fields, path.stem)
    reviewed_text = replace_frontmatter_field(source_text, "status", "reviewed")
    reviewed_text = replace_frontmatter_field(reviewed_text, "reviewed", fields.get("session_date") or fields.get("created", ""))
    evidence_line = next(
        (index for index, line in enumerate(source_text.splitlines(), 1) if line.startswith("session_date:")),
        1,
    )
    quote = source_text.splitlines()[evidence_line - 1]
    changes = [
        promotion.ChangeSpec(drawer_rel, drawer_text, "promote session draft to a locked drawer"),
        promotion.ChangeSpec(source_rel, reviewed_text, "mark source draft reviewed without deleting it"),
    ]
    verify_expected_targets(vault_root, changes, expected_sha256)
    return promotion.create_proposal(
        vault_root=vault_root,
        runtime_root=runtime_root,
        kind="memory_consolidate",
        agent_id=agent_id,
        changes=changes,
        evidence=[promotion.Evidence(source_rel, evidence_line, quote)],
        risk="creates one drawer and marks the source draft reviewed only after approval",
        verification=["verify source draft remains present", "verify drawer frontmatter and source evidence"],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create an approval-gated memory consolidation proposal")
    parser.add_argument("--vault", "--root", dest="vault", default=str(vault_root()), help="vault root")
    parser.add_argument("--runtime", "--runtime-root", dest="runtime", default="", help="proposal runtime root")
    parser.add_argument("--agent-id", "--agent", dest="agent_id", default=os.environ.get("OBSIDIAN_AGENT_ID", ""), help="agent identifier")
    parser.add_argument("--private-root", help="optional relative private root override")
    parser.add_argument("--source", required=True, help="vault-relative session draft or drawer")
    parser.add_argument("--json", action="store_true", help="print the dry-run proposal as JSON")
    args = parser.parse_args(argv)
    if not args.agent_id:
        print("memory_consolidate: --agent-id (or OBSIDIAN_AGENT_ID) is required", file=sys.stderr)
        return 2
    vroot = Path(args.vault).expanduser().resolve()
    rroot = Path(args.runtime).expanduser().resolve() if args.runtime else promotion.default_runtime_root(vroot)
    try:
        proposal = consolidate(
            vault_root=vroot,
            runtime_root=rroot,
            source=args.source,
            agent_id=args.agent_id,
            private_root=args.private_root,
        )
    except (ConsolidationError, promotion.ProposalError, OSError, UnicodeError) as exc:
        print(f"memory_consolidate: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"mode": "dry-run", "source": args.source, "proposal": proposal}, ensure_ascii=False, indent=2))
    else:
        print(f"dry-run proposal: {proposal['proposal_id']} ({len(proposal['changes'])} changes; no canonical files applied)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
