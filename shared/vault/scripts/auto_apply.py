#!/usr/bin/env python3
"""Opt-in policy-driven auto-apply of canonical change proposals and lesson activation.

Off unless the policy says `"enabled": true`. The policy comes from the plugin config key
`autoApply` (passed by the runtimes as env OBSIDIAN_AUTO_APPLY, JSON) or `--policy FILE`.
Turning the policy on is the user's standing approval; within it every step is still
bounded, hash-checked, audited and reversible:

  proposals  pending proposals of THIS agent whose kind is allow-listed, not expired, whose
             targets are allow-listed, unchanged since proposal (sha256), small enough
             (maxChangedLines), pure appends for append-only targets, and free of secrets are
             approved (note: auto-apply policy <sha>) and applied through promotion.py.
  lessons    this agent's `status: draft` lessons that meet the thresholds (type, confirmed,
             confidence, contradicted) and pass lesson_lint as active become a
             `lesson_activation` proposal that sets status: active + auto_activated: true.
             Context injection marks these as (auto) so they stay distinguishable from
             human-reviewed lessons.

Never: RAW targets, other agents' private roots, someone else's proposals, expired/stale
proposals. Every decision (applied / skipped + reasons) goes to
<runtime>/auto-apply/audit.jsonl. `rollback` restores old_text when the target still equals
what auto-apply wrote.

Default policy (all keys optional):
  {"enabled": false,
   "proposals": {"enabled": true, "kinds": [...DEFAULT_KINDS], "maxChangedLines": 80,
                 "allowTargets": [...DEFAULT_ALLOW], "appendOnly": [...DEFAULT_APPEND_ONLY]},
   "lessons": {"enabled": false, "types": ["case"], "minConfirmed": 3, "minConfidence": 4,
               "maxContradicted": 0},
   "recall": {"enabled": false, "limit": 5, "maxChars": 1500}}   # consumed by the context builders

Public functions: load_policy, plan, run, rollback, read_audit.

Usage:
  python3 12-shared/scripts/auto_apply.py plan [--json]          # what run would do; writes nothing
  python3 12-shared/scripts/auto_apply.py run [--json]           # only when policy enabled
  MEMORY_OPERATOR_APPROVED=1 python3 12-shared/scripts/auto_apply.py rollback --proposal-id prop_x
  python3 12-shared/scripts/auto_apply.py audit [--limit N]
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path, PurePosixPath

import promotion
from _operator_utils import (
    CANONICAL_TOP_DIRS,
    FRONTMATTER_RE,
    _safe_private_rel,
    load_json,
    markdown_table,
    resolve_private_root,
    strip_frontmatter,
    validate_agent_id,
    vault_root,
)

DEFAULT_KINDS = ["memory_consolidate", "wiki_reconcile", "wiki_promote", "memory_activity", "graph_review", "lesson_activation"]
DEFAULT_ALLOW = ["wiki/", "12-shared/memory_activity.jsonl", "12-shared/memory_decisions.md", "12-shared/wiki_promote_state.jsonl", "12-{agent}/"]
DEFAULT_APPEND_ONLY = ["12-shared/memory_decisions.md", "*.jsonl", "wiki/log.md"]
SECRET_PATTERNS = [
    re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----", re.IGNORECASE),
    re.compile(r"\b(?:password|passwd|pwd|token|api[_-]?key|secret|access[_-]?key)\s*[:=]\s*[^\s,;]+", re.IGNORECASE),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[A-Z0-9]{16})\b"),
]


class AutoApplyError(RuntimeError):
    """Auto-apply cannot proceed."""


# --- policy -------------------------------------------------------------------------------

def load_policy(raw: dict | str | None = None) -> dict:
    if raw is None:
        raw = os.environ.get("OBSIDIAN_AUTO_APPLY", "")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError as exc:
            raise AutoApplyError(f"auto-apply policy is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise AutoApplyError("auto-apply policy must be a JSON object")
    proposals = raw.get("proposals") or {}
    lessons = raw.get("lessons") or {}
    recall = raw.get("recall") or {}
    policy = {
        "enabled": raw.get("enabled") is True,
        "proposals": {
            "enabled": proposals.get("enabled", True) is True,
            "kinds": list(proposals.get("kinds") or DEFAULT_KINDS),
            "maxChangedLines": int(proposals.get("maxChangedLines", 80)),
            "allowTargets": list(proposals.get("allowTargets") or DEFAULT_ALLOW),
            "appendOnly": list(proposals.get("appendOnly") or DEFAULT_APPEND_ONLY),
        },
        "lessons": {
            "enabled": lessons.get("enabled") is True,
            "types": list(lessons.get("types") or ["case"]),
            "minConfirmed": int(lessons.get("minConfirmed", 3)),
            "minConfidence": int(lessons.get("minConfidence", 4)),
            "maxContradicted": int(lessons.get("maxContradicted", 0)),
        },
        "recall": {
            "enabled": recall.get("enabled") is True,
            "limit": int(recall.get("limit", 5)),
            "maxChars": int(recall.get("maxChars", 1500)),
        },
    }
    if policy["lessons"]["enabled"] and "lesson_activation" not in policy["proposals"]["kinds"]:
        policy["proposals"]["kinds"].append("lesson_activation")
    return policy


def policy_sha(policy: dict) -> str:
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(value: dt.datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- proposal eligibility -----------------------------------------------------------------

def _pattern_match(target: str, pattern: str, agent_id: str, own_private: str | None = None) -> bool:
    if own_private and pattern == "12-{agent}/":
        if target.startswith(f"{own_private.rstrip('/')}/"):
            return True
    pattern = pattern.replace("{agent}", agent_id)
    if pattern.endswith("/"):
        return target.startswith(pattern)
    return fnmatch.fnmatchcase(target, pattern) or fnmatch.fnmatchcase(PurePosixPath(target).name, pattern)


def _changed_lines(diff: str) -> int:
    return sum(
        1 for line in diff.splitlines()
        if line[:1] in {"+", "-"} and not line.startswith(("+++ ", "--- "))
    )


def _added_text(old: str, new: str) -> str:
    old_lines = set(old.splitlines())
    return "\n".join(line for line in new.splitlines() if line not in old_lines)


def _pending_proposals(runtime_root: Path) -> list[dict]:
    directory = runtime_root / "proposals"
    if not directory.is_dir():
        return []
    out = []
    for path in sorted(directory.glob("prop_*.json")):
        try:
            proposal = json.loads(path.read_text(encoding="utf-8"))
            pid = str(proposal.get("proposal_id", ""))
            status = promotion.proposal_status(runtime_root, pid) if pid else ""
        except (OSError, json.JSONDecodeError, promotion.ProposalError):
            continue
        if status == "pending":
            out.append(proposal)
    return out


def _is_log_additive(old: str, new: str) -> bool:
    if not old:
        return True
    if FRONTMATTER_RE.match(old) and not FRONTMATTER_RE.match(new):
        return False
    if new.startswith(old) or new.endswith(old):
        return True
    match = re.search(r"^##\s+", old, re.MULTILINE)
    if match:
        prefix, tail = old[: match.start()], old[match.start() :]
        return new.startswith(prefix) and new.endswith(tail)
    return False


def _non_empty_body_lines(text: str) -> list[str]:
    match = FRONTMATTER_RE.match(text)
    body = text[match.end() :] if match else text
    out: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        # Keep GFM minimal separators (`| - | - |`) verifiable; skip only blank/em-dash placeholders & comments.
        if not stripped or stripped == "—" or re.match(r"^\|\s*—\s*\|", stripped):
            continue
        if stripped.startswith("<!--") and stripped.endswith("-->"):
            continue
        out.append(stripped)
    return out


def _is_body_subsequence(old_text: str, new_text: str) -> bool:
    old_lines = _non_empty_body_lines(old_text)
    if not old_lines:
        return True
    new_iter = iter(_non_empty_body_lines(new_text))
    return all(line in new_iter for line in old_lines)


_INDEX_DATE_TAIL_RE = re.compile(r"\|\s*\d{4}-\d{2}-\d{2}\s*\|$")


def _is_index_additive(old_text: str, new_text: str) -> bool:
    old_lines = [_INDEX_DATE_TAIL_RE.sub("| <DATE> |", ln) for ln in _non_empty_body_lines(old_text)]
    if not old_lines:
        return True
    new_lines = [_INDEX_DATE_TAIL_RE.sub("| <DATE> |", ln) for ln in _non_empty_body_lines(new_text)]
    new_iter = iter(new_lines)
    return all(line in new_iter for line in old_lines)


def _parse_fm(text: str) -> dict[str, str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}
    out: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if line.startswith((" ", "\t", "-")) or ":" not in line:
            continue
        k, v = line.split(":", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _frontmatter_preserved(old_text: str, new_text: str) -> bool:
    old_m = FRONTMATTER_RE.match(old_text)
    if not old_m:
        return True
    if not FRONTMATTER_RE.match(new_text):
        return False
    old_fm, new_fm = _parse_fm(old_text), _parse_fm(new_text)
    for k, v in old_fm.items():
        if k == "updated":
            continue
        if new_fm.get(k) != v:
            return False
    for protected in ("status", "type", "created", "title"):
        if protected not in old_fm and protected in new_fm:
            return False
    return True


def _other_private_prefixes(vault: Path, agent_id: str, own_private: str) -> set[str]:
    prefixes: set[str] = set()
    canonical_casefold = {d.casefold() for d in CANONICAL_TOP_DIRS}
    routing = load_json(vault / "12-shared/memory_routing.json")
    agents_map = routing.get("agents") if isinstance(routing, dict) else None
    if isinstance(agents_map, dict):
        for other_aid, info in agents_map.items():
            if other_aid == agent_id or not isinstance(info, dict):
                continue
            raw = str(info.get("vault_private_root") or "").strip().strip("/")
            if "\\" in raw:
                continue
            pure = PurePosixPath(raw)
            if (
                raw
                and not pure.is_absolute()
                and ".." not in pure.parts
                and pure.parts
                and pure.parts[0].casefold() not in canonical_casefold
                and pure.as_posix().rstrip("/") != "."
            ):
                norm = pure.as_posix()
                if norm != own_private:
                    prefixes.add(norm)
    return prefixes


def _is_other_private_path(target: str, agent_id: str, own_private: str, other_prefixes: set[str]) -> bool:
    pure = PurePosixPath(target)
    if not pure.parts:
        return False
    top = pure.parts[0]
    norm = pure.as_posix().rstrip("/")
    if norm == own_private or norm.startswith(f"{own_private}/"):
        return False
    if top.startswith("12-") and top not in {"12-shared", f"12-{agent_id}"}:
        return True
    return any(norm == p or norm.startswith(f"{p}/") for p in other_prefixes)


def check_proposal(proposal: dict, *, vault: Path, agent_id: str, policy: dict, now: dt.datetime | None = None) -> list[str]:
    """Return reasons the proposal is NOT eligible (empty list = eligible)."""
    now = now or _now()
    rules = policy["proposals"]
    reasons: list[str] = []
    if proposal.get("agent_id") != agent_id:
        reasons.append(f"belongs to agent {proposal.get('agent_id')}")
    if proposal.get("kind") not in rules["kinds"]:
        reasons.append(f"kind {proposal.get('kind')} not allow-listed")
    own_private = _private_root(agent_id, vault)
    other_prefixes = _other_private_prefixes(vault, agent_id, own_private)
    for ev in proposal.get("evidence", []):
        src = str(ev.get("source_path", ""))
        if _is_other_private_path(src, agent_id, own_private, other_prefixes):
            reasons.append(f"other agent's private evidence requires human approval: {src}")
    if proposal.get("kind") == "wiki_promote":
        meta = proposal.get("metadata") or {}
        if meta.get("mode") != "additive":
            reasons.append(f"wiki_promote mode {meta.get('mode') or 'unknown'} requires human approval")
        for change in proposal.get("changes", []):
            target = str(change.get("target_path", ""))
            if target.startswith("wiki/") and not target.startswith("wiki/drawers/"):
                if change.get("expected_sha256") is None:
                    reasons.append(f"{target}: new canonical wiki page requires human approval")
                    continue
                old_t, new_t = change.get("old_text", ""), change.get("new_text", "")
                if not _frontmatter_preserved(old_t, new_t):
                    reasons.append(f"{target}: modifying frontmatter fields other than updated requires human approval")
                if target == "wiki/index.md":
                    if not _is_index_additive(old_t, new_t):
                        reasons.append(f"{target}: modifying, reordering, or removing existing wiki lines requires human approval")
                elif target != "wiki/log.md":
                    if not _is_body_subsequence(old_t, new_t):
                        reasons.append(f"{target}: modifying, reordering, or removing existing wiki lines requires human approval")
    try:
        expires = dt.datetime.fromisoformat(str(proposal.get("expires_at", "")).replace("Z", "+00:00"))
        if expires.tzinfo is None or expires <= now:
            reasons.append("expired")
    except ValueError:
        reasons.append("invalid expires_at")
    total = 0
    for change in proposal.get("changes", []):
        target = str(change.get("target_path", ""))
        pure = PurePosixPath(target)
        if pure.is_absolute() or ".." in pure.parts or not pure.parts:
            reasons.append(f"unsafe target {target}")
            continue
        top = pure.parts[0]
        if top == "raw-sources":
            reasons.append(f"RAW target {target}")
        if _is_other_private_path(target, agent_id, own_private, other_prefixes):
            reasons.append(f"other agent's private target {target}")
        if not any(_pattern_match(target, p, agent_id, own_private) for p in rules["allowTargets"]):
            reasons.append(f"target not allow-listed {target}")
        try:
            path = promotion._relative_file(vault, target)
        except promotion.ProposalError as exc:
            reasons.append(str(exc))
            continue
        append_chunk = change.get("append_text")
        if append_chunk is not None:
            if not any(_pattern_match(target, p, agent_id, own_private) for p in rules["appendOnly"]):
                reasons.append(f"append-only target required for append_text {target}")
            if not isinstance(append_chunk, str) or not append_chunk:
                reasons.append(f"invalid append_text in {target}")
            elif any(p.search(append_chunk) for p in SECRET_PATTERNS):
                reasons.append(f"secret-like text in {target}")
            total += len(str(append_chunk).splitlines())
            continue
        current = path.read_bytes() if path.is_file() else None
        expected = change.get("expected_sha256")
        if (expected is None and current is not None) or (expected is not None and (current is None or _sha(current) != expected)):
            reasons.append(f"target changed since proposal {target}")
        old, new = change.get("old_text", ""), change.get("new_text", "")
        if any(_pattern_match(target, p, agent_id, own_private) for p in rules["appendOnly"]):
            if target == "wiki/log.md":
                if not _is_log_additive(old, new):
                    reasons.append(f"append-only target rewritten {target}")
            elif not new.startswith(old):
                if (
                    FRONTMATTER_RE.match(old)
                    and PurePosixPath(target).suffix == ".md"
                    and _frontmatter_preserved(old, new)
                    and strip_frontmatter(new).lstrip("\n").startswith(strip_frontmatter(old).strip("\n"))
                ):
                    pass
                else:
                    reasons.append(f"append-only target rewritten {target}")
        if any(p.search(_added_text(old, new)) for p in SECRET_PATTERNS):
            reasons.append(f"secret-like text in {target}")
        total += _changed_lines(change.get("unified_diff", ""))
    if total > rules["maxChangedLines"]:
        reasons.append(f"{total} changed lines > maxChangedLines {rules['maxChangedLines']}")
    return reasons


# --- lesson activation --------------------------------------------------------------------

def _lesson_module():
    import lesson_lint  # local sibling; imported lazily so proposal-only use does not need it
    return lesson_lint


def _private_root(agent_id: str, vault: Path | None = None) -> str:
    try:
        aid = validate_agent_id(agent_id)
        if vault is not None:
            resolved = resolve_private_root(vault, aid)
            return resolved.relative_to(vault.expanduser().resolve()).as_posix().rstrip("/")
        env_priv = os.environ.get("OBSIDIAN_PRIVATE_ROOT", "").strip()
        env_agent = os.environ.get("OBSIDIAN_AGENT_ID", "").strip()
        if env_priv and env_agent and env_agent == aid:
            return _safe_private_rel(env_priv)
        return _safe_private_rel(f"12-{aid}")
    except ValueError as exc:
        raise AutoApplyError(str(exc)) from exc


def _activate_text(text: str, today: str) -> str:
    match = FRONTMATTER_RE.match(text)
    if not match:
        raise AutoApplyError("lesson has no frontmatter")
    nl = "\r\n" if "\r\n" in text[: match.end()] else "\n"
    fm = match.group(1).replace("\r\n", "\n")
    fm = re.sub(r"(?m)^status:[ \t]*draft[ \t]*$", "status: active", fm, count=1)
    fm = re.sub(r"(?m)^updated:.*$", f"updated: {today}", fm, count=1)
    fm = re.sub(r"(?m)^auto_activated(_at)?:.*\n?", "", fm)
    stripped = fm.rstrip("\n")
    fm = (f"{stripped}\n" if stripped else "") + f"auto_activated: true\nauto_activated_at: {today}\n"
    if nl == "\r\n":
        fm = fm.replace("\n", "\r\n")
    return text[: match.start(1)] + fm + text[match.end(1) :]


def lesson_candidates(vault: Path, agent_id: str, policy: dict) -> list[dict]:
    lint = _lesson_module()
    rules = policy["lessons"]
    directory = vault / _private_root(agent_id, vault) / "lessons"
    out = []
    if not directory.is_dir():
        return out
    today = dt.date.today().isoformat()
    for path in sorted(directory.glob("*.md")):
        if path.name.lower() == "readme.md":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        fm = lint.parse_frontmatter(text)
        if not fm or str(fm.get("status", "")).strip() != "draft":
            continue
        reasons = []
        if str(fm.get("type", "")).strip() not in rules["types"]:
            reasons.append(f"type {fm.get('type')} not in {rules['types']}")
        if (lint.as_int(fm.get("confirmed_count")) or 0) < rules["minConfirmed"]:
            reasons.append(f"confirmed_count < {rules['minConfirmed']}")
        if (lint.as_int(fm.get("confidence_1_5")) or 0) < rules["minConfidence"]:
            reasons.append(f"confidence_1_5 < {rules['minConfidence']}")
        contradicted = lint.as_int(fm.get("contradicted_count"))
        if contradicted is None or contradicted > rules["maxContradicted"]:
            reasons.append(f"contradicted_count > {rules['maxContradicted']}")
        new_text = ""
        if not reasons:
            new_text = _activate_text(text, today)
            with tempfile.TemporaryDirectory() as tmp:
                probe = Path(tmp) / path.name
                probe.write_text(new_text, encoding="utf-8")
                blockers = [f.issue for f in lint.validate_lesson(probe, Path(tmp)) if f.severity == "blocker"]
            reasons.extend(f"lesson_lint: {b}" for b in blockers)
        out.append({
            "path": path.relative_to(vault).as_posix(),
            "id": str(fm.get("id", path.stem)),
            "eligible": not reasons,
            "reasons": reasons,
            "new_text": new_text,
            "sha256": _sha(path.read_bytes()),
        })
    return out


def _has_pending_lesson_proposal(runtime_root: Path, target: str) -> bool:
    return any(
        p.get("kind") == "lesson_activation" and any(c.get("target_path") == target for c in p.get("changes", []))
        for p in _pending_proposals(runtime_root)
    )


def _propose_lesson(vault: Path, runtime_root: Path, agent_id: str, candidate: dict) -> dict:
    lines = (vault / candidate["path"]).read_text(encoding="utf-8").splitlines()
    line_no = next((i for i, line in enumerate(lines, 1) if line.startswith("confirmed_count:")), 1)
    return promotion.create_proposal(
        vault_root=vault,
        runtime_root=runtime_root,
        kind="lesson_activation",
        agent_id=agent_id,
        changes=[promotion.ChangeSpec(candidate["path"], candidate["new_text"], f"auto-activate lesson {candidate['id']}", expected_sha256=candidate["sha256"])],
        evidence=[promotion.Evidence(candidate["path"], line_no, lines[line_no - 1])],
        risk="activates an unreviewed lesson; it is injected as (auto) until a human marks human_reviewed: true",
        verification=["lesson_lint shows no blockers", "context shows the rule with (auto)"],
    )


# --- plan / run / rollback ----------------------------------------------------------------

def _audit(runtime_root: Path, record: dict) -> None:
    path = runtime_root / "auto-apply" / "audit.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def read_audit(runtime_root: Path, limit: int = 50) -> list[dict]:
    path = runtime_root / "auto-apply" / "audit.jsonl"
    if not path.is_file():
        return []
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows[-limit:] if limit > 0 else []


def plan(*, vault: Path, runtime_root: Path, agent_id: str, policy: dict) -> dict:
    promotion.ensure_runtime_root(vault, runtime_root)
    proposals = []
    if policy["proposals"]["enabled"]:
        for proposal in _pending_proposals(runtime_root):
            reasons = check_proposal(proposal, vault=vault, agent_id=agent_id, policy=policy)
            proposals.append({
                "proposal_id": proposal["proposal_id"],
                "kind": proposal.get("kind"),
                "targets": [c.get("target_path") for c in proposal.get("changes", [])],
                "eligible": not reasons,
                "reasons": reasons,
            })
    lessons = []
    if policy["lessons"]["enabled"]:
        lessons = [{k: v for k, v in c.items() if k not in {"new_text", "sha256"}} for c in lesson_candidates(vault, agent_id, policy)]
    return {"enabled": policy["enabled"], "policy_sha": policy_sha(policy), "agent_id": agent_id, "proposals": proposals, "lessons": lessons}


def run(*, vault: Path, runtime_root: Path, agent_id: str, policy: dict) -> dict:
    if not policy["enabled"]:
        return {"status": "disabled", "applied": [], "skipped": [], "lesson_proposals": []}
    promotion.ensure_runtime_root(vault, runtime_root)
    sha = policy_sha(policy)
    lesson_proposals = []
    if policy["lessons"]["enabled"]:
        for candidate in lesson_candidates(vault, agent_id, policy):
            if candidate["eligible"] and not _has_pending_lesson_proposal(runtime_root, candidate["path"]):
                proposal = _propose_lesson(vault, runtime_root, agent_id, candidate)
                lesson_proposals.append(proposal["proposal_id"])
    applied, skipped = [], []
    if policy["proposals"]["enabled"]:
        for proposal in _pending_proposals(runtime_root):
            pid = proposal["proposal_id"]
            if proposal.get("agent_id") != agent_id:
                continue  # never touch, never audit someone else's proposals
            reasons = check_proposal(proposal, vault=vault, agent_id=agent_id, policy=policy)
            targets = [c.get("target_path") for c in proposal.get("changes", [])]
            if reasons:
                skipped.append({"proposal_id": pid, "reasons": reasons})
                _audit(runtime_root, {"at": _iso(_now()), "proposal_id": pid, "kind": proposal.get("kind"), "decision": "skipped", "reasons": reasons, "targets": targets, "policy_sha": sha})
                continue
            try:
                promotion.approve_proposal(runtime_root=runtime_root, proposal_id=pid, operator_approved=True, note=f"auto-apply policy {sha}")
                promotion.apply_proposal(vault_root=vault, runtime_root=runtime_root, proposal_id=pid, operator_approved=True)
            except promotion.ProposalError as exc:
                skipped.append({"proposal_id": pid, "reasons": [str(exc)]})
                _audit(runtime_root, {"at": _iso(_now()), "proposal_id": pid, "kind": proposal.get("kind"), "decision": "failed", "reasons": [str(exc)], "targets": targets, "policy_sha": sha})
                continue
            applied.append({"proposal_id": pid, "kind": proposal.get("kind"), "targets": targets})
            _audit(runtime_root, {"at": _iso(_now()), "proposal_id": pid, "kind": proposal.get("kind"), "decision": "applied", "targets": targets, "policy_sha": sha})
    return {"status": "ok", "policy_sha": sha, "applied": applied, "skipped": skipped, "lesson_proposals": lesson_proposals}


def rollback(*, vault: Path, runtime_root: Path, proposal_id: str, operator_approved: bool) -> dict:
    if not operator_approved:
        raise AutoApplyError("rollback requires MEMORY_OPERATOR_APPROVED=1")
    promotion.ensure_runtime_root(vault, runtime_root)
    proposal = promotion._load(runtime_root, proposal_id)
    if promotion.proposal_status(runtime_root, proposal_id) != "applied":
        raise AutoApplyError("only an applied proposal can be rolled back")
    has_append = any(c.get("append_text") is not None for c in proposal["changes"])
    lock_ctx = (
        promotion.ledger_lock(
            vault,
            runtime_root,
            agent_id=str(proposal.get("agent_id") or "auto-apply"),
            note=f"rollback {proposal_id}",
        )
        if has_append
        else contextlib.nullcontext()
    )
    with lock_ctx:
        plans = []
        for change in proposal["changes"]:
            target = promotion._relative_file(vault, change["target_path"])
            current = target.read_bytes() if target.exists() else None
            append_chunk = change.get("append_text")
            if append_chunk is not None:
                if current is None:
                    raise AutoApplyError(f"target changed after apply, roll back by hand: {change['target_path']}")
                current_text = current.decode("utf-8")
                chunk = str(append_chunk) if str(append_chunk).endswith("\n") else f"{append_chunk}\n"
                search_end = len(current_text)
                idx = -1
                while search_end >= len(chunk):
                    candidate_idx = current_text.rfind(chunk, 0, search_end)
                    if candidate_idx == -1:
                        break
                    if candidate_idx == 0 or current_text[candidate_idx - 1] == "\n":
                        idx = candidate_idx
                        break
                    search_end = candidate_idx + len(chunk) - 1
                if idx == -1:
                    raise AutoApplyError(f"target changed after apply, roll back by hand: {change['target_path']}")
                restored = current_text[:idx] + current_text[idx + len(chunk) :]
                plans.append((target, change, restored))
                continue
            if current is None or _sha(current) != _sha(change["new_text"].encode("utf-8")):
                raise AutoApplyError(f"target changed after apply, roll back by hand: {change['target_path']}")
            plans.append((target, change, None))
        for target, change, restored in plans:
            if restored is not None:
                if not restored and change.get("expected_sha256") is None:
                    target.unlink()
                else:
                    promotion._atomic_write(target, restored.encode("utf-8"), f"{proposal_id}.undo")
            elif change.get("expected_sha256") is None:
                target.unlink()
            else:
                promotion._atomic_write(target, change["old_text"].encode("utf-8"), f"{proposal_id}.undo")
    record = {"status": "rolled_back", "at": _iso(_now()), "targets": [c["target_path"] for _, c, _ in plans]}
    promotion._append_lifecycle(runtime_root, proposal_id, record)
    _audit(runtime_root, {"at": record["at"], "proposal_id": proposal_id, "kind": proposal.get("kind"), "decision": "rolled_back", "targets": record["targets"]})
    return record


# --- CLI ----------------------------------------------------------------------------------

def _render(command: str, result: dict | list) -> str:
    if command == "audit":
        rows = [[r.get("at"), r.get("decision"), r.get("kind"), r.get("proposal_id"), ", ".join(r.get("targets") or []), "; ".join(r.get("reasons") or [])] for r in result]
        return "# Auto-apply audit\n\n" + (markdown_table(["at", "decision", "kind", "proposal", "targets", "reasons"], rows) if rows else "No audit records.")
    if command == "plan":
        lines = [f"# Auto-apply plan — policy {'ENABLED' if result['enabled'] else 'disabled'} ({result['policy_sha']})", ""]
        if result["proposals"]:
            lines.append(markdown_table(["proposal", "kind", "eligible", "targets", "reasons"], [[p["proposal_id"], p["kind"], "yes" if p["eligible"] else "no", ", ".join(p["targets"]), "; ".join(p["reasons"])] for p in result["proposals"]]))
        else:
            lines.append("No pending proposals (or proposals disabled).")
        if result["lessons"]:
            lines += ["", "## Lesson activation candidates", "", markdown_table(["lesson", "eligible", "reasons"], [[l["path"], "yes" if l["eligible"] else "no", "; ".join(l["reasons"])] for l in result["lessons"]])]
        if not result["enabled"]:
            lines += ["", "Policy disabled: `run` does nothing. Enable with config key `autoApply.enabled: true`."]
        return "\n".join(lines)
    return json.dumps(result, ensure_ascii=False, indent=2)


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--vault", "--root", dest="vault", default=argparse.SUPPRESS)
    common.add_argument("--runtime-root", type=Path, default=argparse.SUPPRESS)
    common.add_argument("--agent-id", default=argparse.SUPPRESS)
    common.add_argument("--policy", type=Path, default=argparse.SUPPRESS, help="policy JSON file (default: env OBSIDIAN_AUTO_APPLY)")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--runtime-root", type=Path, default=None)
    ap.add_argument("--agent-id", default=os.environ.get("OBSIDIAN_AGENT_ID", ""))
    ap.add_argument("--policy", type=Path, default=None, help="policy JSON file (default: env OBSIDIAN_AUTO_APPLY)")
    ap.add_argument("--json", action="store_true", default=False)
    sub = ap.add_subparsers(dest="command")
    for name in ("plan", "run", "rollback", "audit"):
        p = sub.add_parser(name, parents=[common])
        if name == "rollback":
            p.add_argument("--proposal-id", required=True)
        if name == "audit":
            p.add_argument("--limit", type=int, default=50)
    args = ap.parse_args(argv)
    command = args.command or "plan"
    vault = Path(args.vault).expanduser().resolve()
    runtime_root = (args.runtime_root.expanduser().resolve() if args.runtime_root else promotion.default_runtime_root(vault))
    try:
        policy = load_policy(args.policy.read_text(encoding="utf-8") if args.policy else None)
        if command in {"plan", "run"} and not args.agent_id:
            raise AutoApplyError("--agent-id (or OBSIDIAN_AGENT_ID) is required")
        if command == "plan":
            result: dict | list = plan(vault=vault, runtime_root=runtime_root, agent_id=args.agent_id, policy=policy)
        elif command == "run":
            result = run(vault=vault, runtime_root=runtime_root, agent_id=args.agent_id, policy=policy)
        elif command == "rollback":
            result = rollback(vault=vault, runtime_root=runtime_root, proposal_id=args.proposal_id, operator_approved=os.environ.get("MEMORY_OPERATOR_APPROVED") == "1")
        else:
            result = read_audit(runtime_root, args.limit)
    except (AutoApplyError, promotion.ProposalError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2) if getattr(args, "json", False) else _render(command, result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
