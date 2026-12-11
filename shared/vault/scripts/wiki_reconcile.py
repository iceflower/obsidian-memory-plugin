#!/usr/bin/env python3
"""Evidence-bound, approval-gated reconciliation for existing Wiki pages."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath

import promotion
import wiki_promote
import wiki_review
from _operator_utils import FRONTMATTER_RE, vault_root


ALLOWED_TARGETS = {"entities", "concepts", "synthesis", "wings"}


def _reject_symlink_components(vault_root: Path, parts: tuple[str, ...], label: str) -> None:
    cursor = vault_root
    for part in parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise promotion.ProposalError(f"{label} contains a symlink: {cursor}")


def _target(vault_root: Path, relative: str) -> Path:
    parts = PurePosixPath(relative).parts
    if len(parts) < 3 or parts[0] != "wiki" or parts[1] not in ALLOWED_TARGETS or ".." in parts:
        raise promotion.ProposalError(f"unsupported reconcile target: {relative}")
    _reject_symlink_components(vault_root, parts, "reconcile target")
    target = (vault_root / Path(*parts)).resolve()
    if vault_root.resolve() not in target.parents or not target.is_file():
        raise promotion.ProposalError(f"reconcile target is missing: {relative}")
    return target


def _bump_updated(text: str, today: str) -> str:
    match = FRONTMATTER_RE.match(text)
    if not match:
        raise promotion.ProposalError("target frontmatter is missing")
    block = match.group(1)
    nl = "\r\n" if "\r\n" in block or text.startswith("---\r\n") else "\n"
    if re.search(r"(?m)^updated:[ \t]*.*$", block):
        updated_block = re.sub(r"(?m)^updated:[ \t]*.*$", f"updated: {today}", block, count=1)
    else:
        stripped = block.rstrip("\r\n")
        updated_block = (f"{stripped}{nl}" if stripped else "") + f"updated: {today}{nl}"
    return text[: match.start(1)] + updated_block + text[match.end(1) :]


def _update_index(text: str, stem: str, today: str) -> str:
    fm_match = FRONTMATTER_RE.match(text)
    if fm_match:
        block = fm_match.group(1)
        if re.search(r"(?m)^updated:[ \t]*.*$", block):
            updated_block = re.sub(r"(?m)^updated:[ \t]*.*$", f'updated: "{today}T00:00"', block, count=1)
            text = text[: fm_match.start(1)] + updated_block + text[fm_match.end(1) :]
    pattern = re.compile(rf"^(\| \[\[{re.escape(stem)}(?:\\?\|[^\]]*)?\]\].*\| )\d{{4}}-\d{{2}}-\d{{2}} \|$", re.MULTILINE)
    updated, count = pattern.subn(rf"\g<1>{today} |", text, count=1)
    if count != 1:
        raise promotion.ProposalError(f"index row not found for [[{stem}]]")
    return updated


def _log_entry(target_path: str, classification: str, summary_path: str | None, evidence: list[tuple[str, int, str]], today: str) -> str:
    stem = Path(target_path).stem
    lines = [f"## {today} — RECONCILE | {stem}", "", f"- 분류: {classification}", f"- 대상: [[{stem}]] (기존 페이지의 검토된 갱신)"]
    if summary_path:
        lines.append(f"- 요약 근거: [[{Path(summary_path).stem}]] (새 근거 요약)")
    for source_path, line, _ in evidence:
        lines.append(f"- 원문 근거: [[{Path(source_path).stem}]] (line {line}의 verbatim quote 확인)")
    lines.append("")
    return "\n".join(lines)


def find_candidates(vault_root: Path, *, recent_days: int = 30, min_links: int = 2) -> dict:
    report = wiki_review.review(vault_root, 12000, 25, recent_days, min_links)
    candidates = report["candidates"].get("newer_evidence", [])
    return {
        "vault": str(vault_root),
        "wiki_present": report["wiki_present"],
        "counts": {"newer_evidence": len(candidates)} if candidates else {},
        "candidates": {"newer_evidence": candidates} if candidates else {},
    }


def build_proposal(
    *,
    vault_root: Path,
    runtime_root: Path,
    agent_id: str,
    target_path: str,
    replacement_text: str,
    classification: str,
    evidence: list[tuple[str, int, str]],
    summary_path: str | None = None,
    today: str,
) -> dict:
    if classification not in {"support", "conflict", "newer_evidence", "supersede"}:
        raise promotion.ProposalError(f"unsupported classification: {classification}")
    target = _target(vault_root, target_path)
    old_text = target.read_text(encoding="utf-8")
    if summary_path:
        summary_parts = PurePosixPath(summary_path).parts
        if len(summary_parts) < 3 or summary_parts[:2] != ("wiki", "summaries") or ".." in summary_parts or PurePosixPath(summary_path).suffix != ".md":
            raise promotion.ProposalError(f"unsafe summary path: {summary_path}")
        _reject_symlink_components(vault_root, summary_parts, "summary")
        if not (vault_root / Path(*summary_parts)).is_file():
            raise promotion.ProposalError(f"summary is missing: {summary_path}")
    evidence_items = [promotion.Evidence(path, line, quote) for path, line, quote in evidence]
    if classification in {"support", "conflict"}:
        verified = [promotion._evidence_dict(vault_root, item) for item in evidence_items]
        return {
            "classification": classification,
            "status": "unchanged" if classification == "support" else "human_review_required",
            "proposal": None,
            "evidence": verified,
        }
    if classification == "supersede" and not re.search(r"^##\s+History|^supersedes:|^superseded_by:", replacement_text, re.MULTILINE):
        raise promotion.ProposalError("supersede requires a History section or supersession metadata")
    if replacement_text == old_text:
        raise promotion.ProposalError("replacement does not change the target")
    new_text = _bump_updated(replacement_text, today)
    index_path = vault_root / "wiki/index.md"
    log_path = vault_root / "wiki/log.md"
    if not index_path.is_file() or not log_path.is_file():
        raise promotion.ProposalError("wiki/index.md and wiki/log.md are required")
    index_text = _update_index(index_path.read_text(encoding="utf-8"), target.stem, today)
    log_text = wiki_promote._insert_log_entry(
        log_path.read_text(encoding="utf-8"),
        _log_entry(target_path, classification, summary_path, evidence, today),
    )
    proposal = promotion.create_proposal(
        vault_root=vault_root,
        runtime_root=runtime_root,
        kind="wiki_reconcile",
        agent_id=agent_id,
        changes=[
            promotion.ChangeSpec(target_path, new_text, "reconciled Wiki page"),
            promotion.ChangeSpec("wiki/index.md", index_text, "index freshness"),
            promotion.ChangeSpec("wiki/log.md", log_text, "reconcile audit entry"),
        ],
        evidence=evidence_items,
        risk=f"{classification} updates one Wiki page plus index and log",
        verification=["CLI lint", "CLI op wiki_review --json"],
    )
    return {"classification": classification, "proposal": proposal}


def _parse_evidence(value: str) -> tuple[str, int, str]:
    match = re.match(r"^([^:]+):(\d+):(.*)$", value)
    if not match or not match.group(1) or not match.group(3):
        raise ValueError("evidence must be <vault-relative-path>:<line>:<verbatim quote>")
    return match.group(1), int(match.group(2)), match.group(3)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    candidates = sub.add_parser("candidates")
    candidates.add_argument("--vault", "--root", dest="vault", type=Path, default=vault_root())
    candidates.add_argument("--recent-days", type=int, default=30)
    candidates.add_argument("--min-links", type=int, default=2)
    candidates.add_argument("--json", action="store_true")
    propose = sub.add_parser("propose")
    propose.add_argument("--vault", "--root", dest="vault", type=Path, default=vault_root())
    propose.add_argument("--runtime-root", type=Path, default=None)
    propose.add_argument("--agent-id", default=os.environ.get("OBSIDIAN_AGENT_ID", ""))
    propose.add_argument("--target", required=True)
    propose.add_argument("--replacement", type=Path)
    propose.add_argument("--classification", required=True, choices=["support", "conflict", "newer_evidence", "supersede"])
    propose.add_argument("--summary")
    propose.add_argument("--today", default=dt.date.today().isoformat())
    propose.add_argument("--evidence", action="append", required=True)
    propose.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "candidates":
            result = find_candidates(args.vault.expanduser().resolve(), recent_days=args.recent_days, min_links=args.min_links)
        else:
            if not str(args.agent_id or "").strip():
                raise ValueError("--agent-id (or OBSIDIAN_AGENT_ID) is required")
            vroot = args.vault.expanduser().resolve()
            rroot = args.runtime_root.expanduser().resolve() if args.runtime_root else promotion.default_runtime_root(vroot)
            replacement = args.replacement.read_text(encoding="utf-8") if args.replacement else ""
            result = build_proposal(
                vault_root=vroot,
                runtime_root=rroot,
                agent_id=args.agent_id,
                target_path=args.target,
                replacement_text=replacement,
                classification=args.classification,
                evidence=[_parse_evidence(value) for value in args.evidence],
                summary_path=args.summary,
                today=args.today,
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (promotion.ProposalError, ValueError) as exc:
        print(f"reconcile error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
