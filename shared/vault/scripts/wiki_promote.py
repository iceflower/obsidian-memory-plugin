#!/usr/bin/env python3
"""Evidence-bound, approval-gated Agent Memory -> LLM Wiki promotion workflow."""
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
from _operator_utils import (
    FRONTMATTER_RE,
    WIKILINK_RE,
    _safe_private_rel,
    drawer_bound_wings,
    frontmatter_list,
    invalid_topic_keywords,
    matched_topic_keywords,
    off_topic_drawer_items,
    rel,
    retired_drawer_stems,
    strip_markdown_code,
    topic_match_text,
    validate_agent_id,
    vault_root,
)


CORE_FOLDERS = {"entities", "concepts", "synthesis"}
ALLOWED_TARGET_FOLDERS = {"entities", "concepts", "synthesis", "wings"}
FOLDER_TYPE = {
    "entities": "entity",
    "concepts": "concept",
    "synthesis": "synthesis",
    "wings": "wing",
    "drawers": "drawer",
}
REQUIRED_KEYS = ("title", "type", "created", "updated", "status")
EPISTEMIC_TAGS = ("[실측]", "[함정]", "[결정]")
SOURCE_KINDS = ("queue", "decisions", "corrections", "lessons", "done", "drafts")
DEFAULT_SOURCE_KINDS = ("queue", "decisions", "corrections", "lessons", "done")
STATE_REL = "12-shared/wiki_promote_state.jsonl"
DECISIONS_REL = "12-shared/memory_decisions.md"

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----", re.IGNORECASE),
    re.compile(r"\b(?:password|passwd|pwd|token|api[_-]?key|secret|access[_-]?key)\s*[:=]\s*[^\s,;]+", re.IGNORECASE),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[A-Z0-9]{16})\b"),
]

INTERNAL_IDENTIFIER_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "private_ip",
        re.compile(
            r"\b(?:"
            r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
            r"192\.168\.\d{1,3}\.\d{1,3}|"
            r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
            r"100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
            r")\b"
        ),
    ),
    ("tailscale", re.compile(r"\b[\w.-]+\.ts\.net\b", re.IGNORECASE)),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
]

MEMORY_ONLY_RE = re.compile(
    r"(?:인라인 코멘트|다시 묻지|바로 게시|말투|인사말|오타\s*수정|단순\s*질문|resolve\s*여부|포맷\s*유지|\btrivial\b|\btypo\b|\bformatting\b)",
    re.IGNORECASE,
)
PROJECT_SIGNAL_RE = re.compile(
    r"(?:\bk8s\b|\bkubernetes\b|\bk3s\b|\bkafka\b|\bprometheus\b|\btailscale\b|\bterraform\b|\bhelm\b|\bnginx\b|"
    r"\bdeploy(?:ed|ment)?\b|\bstaging\b|\bproduction\b|\bcluster\b|\bpr\s*#\d+\b|"
    r"사내|클러스터|인프라|배포|운영\s*환경|보류\s*결정|변경한다)",
    re.IGNORECASE,
)
CORE_SIGNAL_RE = re.compile(
    r"(?:\berror\b|\bbug\b|\broot\s*cause\b|\bfix\b|\bcoverage\b|\bbytecode\b|\bexpect\b|\bssh\b|\bkotlin\b|\bkover\b|"
    r"\bpython\b|\bdocker\b|\bmdadm\b|\bsqlite\b|\bregex\b|실수|원인|함정|충돌|문법|바이트코드|오인|블로킹|실측)",
    re.IGNORECASE,
)


def normalize_key_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).rstrip(".").lower()


def make_candidate_id(source_kind: str, origin: str, key_text: str) -> str:
    seed = f"{source_kind}|{origin}|{normalize_key_text(key_text)}"
    return "wp-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]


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
        raise promotion.ProposalError("frontmatter is missing")
    block = match.group(1)
    nl = "\r\n" if "\r\n" in block or text.startswith("---\r\n") else "\n"
    pattern = re.compile(rf"(?m)^{re.escape(key)}:[ \t]*.*$")
    replacement = f"{key}: {value}"
    if pattern.search(block):
        block = pattern.sub(replacement, block, count=1)
    else:
        stripped = block.rstrip("\r\n")
        block = (f"{stripped}{nl}" if stripped else "") + f"{replacement}{nl}"
    return text[: match.start(1)] + block + text[match.end(1) :]


def _reject_symlink_components(vault_root: Path, relative: str, label: str) -> None:
    cursor = vault_root
    for part in PurePosixPath(relative).parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise promotion.ProposalError(f"{label} contains a symlink: {relative}")


def _validate_agent_id(agent_id: str) -> str:
    try:
        return validate_agent_id(agent_id)
    except ValueError as exc:
        raise promotion.ProposalError(str(exc)) from exc


def _load_state(vault_root: Path) -> dict[str, dict]:
    state_path = vault_root / STATE_REL
    latest: dict[str, dict] = {}
    if not state_path.is_file():
        return latest
    for line in state_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        cid = str(row.get("candidate_id") or "").strip()
        if cid:
            latest[cid] = row
    return latest


def _pending_proposals_by_candidate(runtime_root: Path | None) -> dict[str, list[dict]]:
    index: dict[str, list[dict]] = {}
    if runtime_root is None:
        return index
    proposals_dir = runtime_root / "proposals"
    if not proposals_dir.is_dir():
        return index
    now = dt.datetime.now(dt.timezone.utc)
    for path in sorted(proposals_dir.glob("prop_*.json")):
        try:
            proposal = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if proposal.get("kind") != "wiki_promote":
            continue
        status = promotion.proposal_status(runtime_root, path.stem)
        if status not in {"pending", "approved"}:
            continue
        try:
            expires = dt.datetime.fromisoformat(str(proposal.get("expires_at", "")).replace("Z", "+00:00"))
            if expires.tzinfo is not None and expires <= now:
                continue
        except ValueError:
            continue
        meta = proposal.get("metadata") or {}
        for cid in meta.get("candidate_ids") or []:
            index.setdefault(str(cid), []).append({"proposal_id": path.stem, "status": status})
    return index


def detect_identifier_flags(text: str) -> list[str]:
    flags = [name for name, pattern in INTERNAL_IDENTIFIER_PATTERNS if pattern.search(text or "")]
    return sorted(set(flags))


def check_secrets(text: str, label: str) -> None:
    for pattern in SECRET_PATTERNS:
        if pattern.search(text or ""):
            raise promotion.ProposalError(f"secret-like pattern rejected in {label}")


def check_core_identifiers(text: str, label: str) -> None:
    flags = detect_identifier_flags(text)
    if flags:
        raise promotion.ProposalError(
            f"internal identifier(s) ({', '.join(flags)}) must be generalized before Core Wiki placement: {label}"
        )


def suggest_scope(text: str, source_kind: str, title: str = "") -> str:
    combined = f"{title} {text}".strip()
    if MEMORY_ONLY_RE.search(combined) and not CORE_SIGNAL_RE.search(combined):
        return "memory_only"
    has_proj = bool(PROJECT_SIGNAL_RE.search(combined) or detect_identifier_flags(combined))
    has_core = bool(CORE_SIGNAL_RE.search(combined) or source_kind in {"correction", "lesson"})
    if has_proj and has_core:
        return "both"
    if has_proj:
        return "project_wing"
    if has_core:
        return "core_wiki"
    if source_kind == "decision":
        return "project_wing"
    return "memory_only"


def _wiki_targets_index(vault_root: Path) -> list[tuple[str, str, str]]:
    wiki = vault_root / "wiki"
    if not wiki.is_dir():
        return []
    targets: list[tuple[str, str, str]] = []
    for folder in ("entities", "concepts", "synthesis", "wings"):
        directory = wiki / folder
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            fm = parse_frontmatter(path.read_text(encoding="utf-8", errors="ignore")[:4000])
            targets.append((rel(path, vault_root), path.stem.lower(), str(fm.get("title", "")).lower()))
    return targets


def _wing_topics_index(vault_root: Path) -> list[tuple[str, list[str]]]:
    """(wing path, topic_keywords) for every wing that declares its topic."""
    wings = vault_root / "wiki/wings"
    if not wings.is_dir():
        return []
    out: list[tuple[str, list[str]]] = []
    for path in sorted(wings.glob("*.md")):
        keywords = frontmatter_list(path.read_text(encoding="utf-8", errors="ignore")[:4000], "topic_keywords")
        if keywords:
            out.append((rel(path, vault_root), keywords))
    return out


def topic_wings_for(wing_topics: list[tuple[str, list[str]]], text: str) -> list[str]:
    """Wings whose topic_keywords occur in a candidate (group candidates per wing before proposing)."""
    return [path for path, keywords in wing_topics if matched_topic_keywords(text, keywords)]


def matching_wiki_targets(wiki_index: list[tuple[str, str, str]], text: str) -> list[str]:
    lowered = text.lower()
    matches: list[str] = []
    for path_rel, stem_low, title_low in wiki_index:
        stem_tokens = stem_low.removeprefix("wing-").removeprefix("synthesis-")
        if (len(stem_tokens) >= 3 and stem_tokens in lowered) or (len(title_low) >= 3 and title_low in lowered):
            matches.append(path_rel)
        if len(matches) >= 5:
            break
    return matches


def _validate_private_rel(private_rel: str) -> str:
    try:
        return _safe_private_rel(private_rel)
    except ValueError as exc:
        raise promotion.ProposalError(str(exc)) from exc


def _routing_private_roots(vault_root: Path) -> dict[str, str]:
    routing_path = vault_root / "12-shared/memory_routing.json"
    if not routing_path.is_file():
        return {}
    try:
        data = json.loads(routing_path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, json.JSONDecodeError):
        return {}
    agents = data.get("agents")
    if not isinstance(agents, dict):
        return {}
    out: dict[str, str] = {}
    for aid, info in agents.items():
        if not isinstance(info, dict):
            continue
        raw = str(info.get("vault_private_root") or "").strip()
        if not raw:
            continue
        try:
            out[str(aid)] = _validate_private_rel(raw)
        except promotion.ProposalError:
            continue
    return out


def _resolve_private_rel(vault_root: Path, agent_id: str, private_root: str | None = None) -> str:
    explicit_aid = _validate_agent_id(agent_id) if (agent_id or "").strip() else ""
    if private_root is not None and private_root.strip():
        return _validate_private_rel(private_root)
    env_priv = os.environ.get("OBSIDIAN_PRIVATE_ROOT", "").strip()
    env_agent = os.environ.get("OBSIDIAN_AGENT_ID", "").strip()
    if env_priv and (not explicit_aid or (env_agent and env_agent == explicit_aid)):
        return _validate_private_rel(env_priv)
    aid = explicit_aid or env_agent
    if not aid:
        raise promotion.ProposalError("agent_id is required")
    aid = _validate_agent_id(aid)
    routed = _routing_private_roots(vault_root).get(aid)
    if routed:
        return routed
    return _validate_private_rel(f"12-{aid}")


def _is_private_evidence_path(vault_root: Path, path_rel: str, own_private_rel: str) -> bool:
    norm = PurePosixPath(str(path_rel or "")).as_posix().rstrip("/")
    if not norm or norm == "12-shared" or norm.startswith("12-shared/"):
        return False
    if norm.startswith("12-"):
        return True
    private_prefixes = {own_private_rel.rstrip("/"), *_routing_private_roots(vault_root).values()}
    for prefix in private_prefixes:
        clean = prefix.rstrip("/")
        if clean and (norm == clean or norm.startswith(f"{clean}/")):
            return True
    return False


def _agent_roots(
    vault_root: Path,
    agent_id: str,
    all_agents: bool,
    private_root: str | None = None,
) -> list[tuple[str, Path]]:
    own_rel = _resolve_private_rel(vault_root, agent_id, private_root)
    _reject_symlink_components(vault_root, own_rel, "private root")
    own_path = vault_root / own_rel
    if not all_agents:
        return [(agent_id, own_path)]

    roots: list[tuple[str, Path]] = []
    seen_resolved: set[Path] = set()

    def _add(aid: str, candidate: Path) -> None:
        resolved = candidate.resolve()
        if resolved in seen_resolved:
            return
        seen_resolved.add(resolved)
        roots.append((aid, candidate))

    _add(agent_id, own_path)
    for aid, rel_path in sorted(_routing_private_roots(vault_root).items()):
        candidate = vault_root / rel_path
        if candidate.is_dir() and not candidate.is_symlink():
            _reject_symlink_components(vault_root, rel_path, "private root")
            _add(aid, candidate)
    for child in sorted(vault_root.iterdir()):
        if not child.is_dir() or child.is_symlink():
            continue
        if not child.name.startswith("12-") or child.name == "12-shared":
            continue
        _add(child.name[3:], child)
    return roots


def _strip_decision_metadata(line: str) -> tuple[str, str, str]:
    date_match = re.match(r"^\s*-\s*(\d{4}-\d{2}-\d{2}):\s*(.*)$", line)
    date = date_match.group(1) if date_match else ""
    rest = date_match.group(2) if date_match else re.sub(r"^\s*-\s*", "", line)
    status_match = re.search(r"\bStatus:\s*([A-Za-z_-]+)", line, flags=re.IGNORECASE)
    status = status_match.group(1).casefold() if status_match else "active"
    body = re.sub(r"(?:^|\.\s+|\s+)(?:Attribution|Status|Source|Superseded-by):.*$", "", rest).strip()
    return date, body, status


def _scan_decisions(vault_root: Path) -> list[dict]:
    path = vault_root / DECISIONS_REL
    if not path.is_file():
        return []
    out: list[dict] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
        if not line.strip().startswith("- "):
            continue
        date, body, status = _strip_decision_metadata(line)
        if status in {"superseded", "review", "archived"} or not body:
            continue
        cid = make_candidate_id("decision", "12-shared", body)
        out.append(
            {
                "candidate_id": cid,
                "source_kind": "decision",
                "origin": "12-shared",
                "agent_id": "shared",
                "source_path": DECISIONS_REL,
                "line": line_no,
                "quote": line.strip(),
                "date": date,
                "title": body[:80],
                "text": body,
                "queued": False,
            }
        )
    return out


def _scan_corrections(vault_root: Path, agent_id: str, private_dir: Path) -> list[dict]:
    path = private_dir / "memory_corrections.md"
    if not path.is_file():
        return []
    path_rel = rel(path, vault_root)
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    out: list[dict] = []
    idx = 0
    while idx < len(lines):
        m = re.match(r"^##\s+(?:(\d{4}-\d{2}-\d{2})\s*[—-]\s*)?(.+)$", lines[idx].strip())
        if not m:
            idx += 1
            continue
        header_line = idx + 1
        header_quote = lines[idx].strip()
        date = m.group(1) or ""
        title = m.group(2).strip()
        body_lines: list[str] = []
        j = idx + 1
        while j < len(lines) and not lines[j].startswith("## "):
            if lines[j].strip():
                body_lines.append(lines[j].strip())
            j += 1
        key_text = f"{date}|{title}" if date else title
        out.append(
            {
                "candidate_id": make_candidate_id("correction", agent_id, key_text),
                "source_kind": "correction",
                "origin": agent_id,
                "agent_id": agent_id,
                "source_path": path_rel,
                "line": header_line,
                "quote": header_quote,
                "date": date,
                "title": title,
                "text": " ".join([title, *body_lines]),
                "queued": False,
            }
        )
        idx = j
    return out


def _scan_lessons(vault_root: Path, agent_id: str, private_dir: Path) -> list[dict]:
    lessons_dir = private_dir / "lessons"
    if not lessons_dir.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(lessons_dir.glob("*.md")):
        if path.name.lower() == "readme.md":
            continue
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        text = "\n".join(lines)
        fm = parse_frontmatter(text)
        if fm.get("status", "").casefold() != "active":
            continue
        lesson_id = fm.get("id") or path.stem
        rule = fm.get("rule") or fm.get("summary") or lesson_id
        line_no = next((i for i, ln in enumerate(lines, 1) if ln.startswith("rule:") or ln.startswith("summary:")), 1)
        quote = lines[line_no - 1].strip() if lines else lesson_id
        out.append(
            {
                "candidate_id": make_candidate_id("lesson", agent_id, lesson_id),
                "source_kind": "lesson",
                "origin": agent_id,
                "agent_id": agent_id,
                "source_path": rel(path, vault_root),
                "line": line_no,
                "quote": quote,
                "date": fm.get("updated") or fm.get("created") or "",
                "title": lesson_id,
                "text": f"{fm.get('summary', '')} {rule}".strip(),
                "queued": False,
            }
        )
    return out


def _scan_done(vault_root: Path, agent_id: str, private_dir: Path) -> list[dict]:
    path = private_dir / "memory_active.md"
    if not path.is_file():
        return []
    path_rel = rel(path, vault_root)
    out: list[dict] = []
    in_done = False
    for line_no, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("## "):
            in_done = stripped[3:].strip().casefold() == "recently done"
            continue
        if not in_done or not stripped.startswith("- "):
            continue
        m = re.match(r"^\s*-\s*(?:(\d{4}-\d{2}-\d{2}):\s*)?(.+)$", stripped)
        if not m:
            continue
        date = m.group(1) or ""
        body = m.group(2).strip()
        if not body or body == "(none)":
            continue
        key_text = f"{date}|{body}" if date else body
        out.append(
            {
                "candidate_id": make_candidate_id("done", agent_id, key_text),
                "source_kind": "done",
                "origin": agent_id,
                "agent_id": agent_id,
                "source_path": path_rel,
                "line": line_no,
                "quote": stripped,
                "date": date,
                "title": body[:80],
                "text": body,
                "queued": False,
            }
        )
    return out


def _scan_queue(vault_root: Path, agent_id: str, private_dir: Path) -> list[dict]:
    path = private_dir / "wiki-promote-queue.jsonl"
    if not path.is_file():
        return []
    path_rel = rel(path, vault_root)
    out: list[dict] = []
    for line_no, raw_line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            row = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        kind = str(row.get("source_kind") or "").strip()
        if kind not in {"decision", "correction", "done"}:
            continue
        origin = "12-shared" if kind == "decision" else str(row.get("agent_id") or agent_id)
        date = str(row.get("date") or "")
        title = str(row.get("title") or "")
        text = str(row.get("text") or title)
        if kind == "decision":
            key_text = text
        elif kind == "correction":
            key_text = f"{date}|{title}" if date else title
        else:
            key_text = f"{date}|{text}" if date else text
        cid = str(row.get("candidate_id") or make_candidate_id(kind, origin, key_text))
        out.append(
            {
                "candidate_id": cid,
                "source_kind": kind,
                "origin": origin,
                "agent_id": str(row.get("agent_id") or agent_id),
                "source_path": path_rel,
                "line": line_no,
                "quote": stripped,
                "date": date,
                "title": title or text[:80],
                "text": text,
                "queued": True,
                "queued_at": str(row.get("queued_at") or ""),
            }
        )
    return out


def _scan_drafts(vault_root: Path, agent_id: str, private_dir: Path) -> list[dict]:
    drafts_dir = private_dir / "session-drafts"
    if not drafts_dir.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(drafts_dir.glob("draft-*.md")):
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        text = "\n".join(lines)
        fm = parse_frontmatter(text)
        if fm.get("status", "").casefold() != "draft":
            continue
        title = fm.get("session_date", "") or path.stem
        prompt_line = next((i for i, ln in enumerate(lines, 1) if ln.strip().startswith("- ") and ln.strip() != "- (none)"), 1)
        quote = lines[prompt_line - 1].strip() if lines else path.stem
        out.append(
            {
                "candidate_id": make_candidate_id("draft", agent_id, path.stem),
                "source_kind": "draft",
                "origin": agent_id,
                "agent_id": agent_id,
                "source_path": rel(path, vault_root),
                "line": prompt_line,
                "quote": quote,
                "date": fm.get("session_date") or "",
                "title": path.stem,
                "text": text[:2000],
                "queued": False,
            }
        )
    return out


def discover_candidates(
    vault_root: Path,
    *,
    runtime_root: Path | None = None,
    agent_id: str = "codex",
    private_root: str | None = None,
    all_agents: bool = False,
    include_drafts: bool = False,
    source_kinds: list[str] | tuple[str, ...] | None = None,
    limit: int = 50,
) -> dict:
    root = vault_root.expanduser().resolve()
    agent_id = _validate_agent_id(agent_id)
    selected_kinds = list(source_kinds or DEFAULT_SOURCE_KINDS)
    if include_drafts and "drafts" not in selected_kinds:
        selected_kinds.append("drafts")
    invalid = [k for k in selected_kinds if k not in SOURCE_KINDS]
    if invalid:
        raise promotion.ProposalError(f"unsupported source kind(s): {', '.join(invalid)}")

    state = _load_state(root)
    live_proposals = _pending_proposals_by_candidate(runtime_root)
    wiki_index = _wiki_targets_index(root)
    wing_topics = _wing_topics_index(root)

    raw_items: list[dict] = []
    roots = _agent_roots(root, agent_id, all_agents, private_root=private_root)
    if "queue" in selected_kinds:
        for aid, private_dir in roots:
            raw_items.extend(_scan_queue(root, aid, private_dir))
    if "decisions" in selected_kinds:
        raw_items.extend(_scan_decisions(root))
    if "corrections" in selected_kinds:
        for aid, private_dir in roots:
            raw_items.extend(_scan_corrections(root, aid, private_dir))
    if "lessons" in selected_kinds:
        for aid, private_dir in roots:
            raw_items.extend(_scan_lessons(root, aid, private_dir))
    if "done" in selected_kinds:
        for aid, private_dir in roots:
            raw_items.extend(_scan_done(root, aid, private_dir))
    if "drafts" in selected_kinds:
        for aid, private_dir in roots:
            if aid != agent_id and not (all_agents and include_drafts):
                continue
            raw_items.extend(_scan_drafts(root, aid, private_dir))

    merged: dict[str, dict] = {}
    for item in raw_items:
        cid = item["candidate_id"]
        existing = merged.get(cid)
        if existing is None:
            merged[cid] = item
        else:
            # Prefer backing file evidence over queue JSONL when both exist, while keeping queued=True.
            was_queued = existing.get("queued") or item.get("queued")
            if existing["source_path"].endswith("wiki-promote-queue.jsonl") and not item["source_path"].endswith("wiki-promote-queue.jsonl"):
                merged[cid] = {**item, "queued": bool(was_queued)}
            else:
                existing["queued"] = bool(was_queued)

    candidates: list[dict] = []
    resolved_count = 0
    for cid, item in merged.items():
        st = state.get(cid)
        if st and st.get("status") in {"promoted", "skipped"}:
            resolved_count += 1
            continue
        scope = suggest_scope(item["text"], item["source_kind"], item["title"])
        flags = detect_identifier_flags(item["text"])
        matches = matching_wiki_targets(wiki_index, item["text"])
        candidates.append(
            {
                "candidate_id": cid,
                "source_kind": item["source_kind"],
                "agent_id": item["agent_id"],
                "source_path": item["source_path"],
                "line": item["line"],
                "quote": item["quote"],
                "evidence": f"{item['source_path']}:{item['line']}:{item['quote']}",
                "date": item["date"],
                "title": item["title"],
                "text": item["text"],
                "queued": bool(item.get("queued")),
                "state_status": st.get("status", "open") if st else "open",
                "suggested_scope": scope,
                "identifier_flags": flags,
                "matching_wiki_targets": matches,
                "topic_wings": topic_wings_for(wing_topics, item["text"]),
                "live_proposals": live_proposals.get(cid, []),
            }
        )

    candidates.sort(key=lambda c: (1 if c["queued"] else 0, c["date"] or "", c["candidate_id"]), reverse=True)
    truncated = candidates[: max(1, limit)]
    return {
        "mode": "read-only",
        "vault": str(root),
        "agent_id": agent_id,
        "all_agents": all_agents,
        "include_drafts": include_drafts,
        "source_kinds": selected_kinds,
        "resolved_count": resolved_count,
        "total_open": len(candidates),
        "candidates": truncated,
    }


def _bump_updated(text: str, today: str) -> str:
    return replace_frontmatter_field(text, "updated", today)


def _validate_target_page(vault_root: Path, relative: str, text: str) -> tuple[str, str, dict[str, str]]:
    pure = PurePosixPath(relative)
    parts = pure.parts
    if pure.is_absolute() or ".." in parts or len(parts) < 3 or parts[0] != "wiki" or parts[1] not in ALLOWED_TARGET_FOLDERS or pure.suffix != ".md":
        raise promotion.ProposalError(f"unsupported wiki_promote target: {relative}")
    _reject_symlink_components(vault_root, pure.as_posix(), "target")
    fm = parse_frontmatter(text)
    if not fm:
        raise promotion.ProposalError(f"target is missing YAML frontmatter: {relative}")
    missing = [k for k in REQUIRED_KEYS if not fm.get(k)]
    if missing:
        raise promotion.ProposalError(f"target {relative} missing required frontmatter keys: {', '.join(missing)}")
    expected_type = FOLDER_TYPE[parts[1]]
    if fm.get("type") != expected_type:
        raise promotion.ProposalError(f"target {relative} must have frontmatter type: {expected_type}")
    return pure.as_posix(), parts[1], fm


def _linked_stems(text: str) -> set[str]:
    cleaned = strip_markdown_code(text)
    out: set[str] = set()
    for target in WIKILINK_RE.findall(cleaned):
        t = target.strip()
        if not t:
            continue
        name = PurePosixPath(t).name
        if name.casefold().endswith(".md"):
            name = name[:-3]
        if name:
            out.add(name.casefold())
    return out


def _added_text(old_text: str, new_text: str) -> str:
    if not old_text:
        return new_text
    old_lines = set(old_text.splitlines())
    return "\n".join(line for line in new_text.splitlines() if line not in old_lines)


def _esc_cell(value: str) -> str:
    cleaned = " ".join(str(value or "").splitlines()).replace("|", "\\|").strip()
    return cleaned or "-"


def _default_index_row(folder: str, stem: str, fm: dict[str, str], today: str) -> str:
    domain = fm.get("domain", "")
    if domain in {"[]", ""}:
        domain = "-"
    if folder == "entities":
        etype = _esc_cell(fm.get("entity_type", "") or "tool")
        return f"| [[{stem}]] | {etype} | {_esc_cell(domain)} | {today} |"
    if folder == "concepts":
        return f"| [[{stem}]] | {_esc_cell(domain)} | {today} |"
    if folder == "synthesis":
        theme = _esc_cell(fm.get("title", "") or stem)
        return f"| [[{stem}]] | {theme} | {_esc_cell(domain)} | {today} |"
    wing_type = fm.get("wing_type", "project").casefold()
    if wing_type == "person":
        rel_val = _esc_cell(fm.get("relationship", "") or "-")
        return f"| [[{stem}]] | {rel_val} | {_esc_cell(domain)} | {today} |"
    client = _esc_cell(fm.get("client", "") or "-")
    status = _esc_cell(fm.get("status", "active") or "active")
    return f"| [[{stem}]] | {client} | {status} | {today} |"


def _insert_row_in_section(index_text: str, heading: str, row: str, fallback_header: list[str]) -> str:
    lines = index_text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip().casefold() == heading.casefold()), -1)
    if start == -1:
        fm_match = FRONTMATTER_RE.match(index_text)
        body_start = len(index_text[: fm_match.end()].splitlines()) if fm_match else 0
        insert_at = next((i for i, ln in enumerate(lines) if i >= body_start and ln.strip() == "---"), len(lines))
        block = ["", heading, "", *fallback_header, row, ""]
        next_lines = [*lines[:insert_at], *block, *lines[insert_at:]]
        return "\n".join(next_lines).rstrip("\n") + "\n"
    next_heading = next((i for i in range(start + 1, len(lines)) if re.match(r"^#{1,3}\s+", lines[i])), len(lines))
    table_lines = [i for i in range(start + 1, next_heading) if lines[i].lstrip().startswith("|")]
    if not table_lines:
        block = [lines[start], "", *fallback_header, row]
        next_lines = [*lines[:start], *block, *lines[start + 1 :]]
        return "\n".join(next_lines).rstrip("\n") + "\n"
    # Skip table header (0) and GFM separator (1) so minimal `| - | - |` separators are never overwritten.
    for i in table_lines[2:]:
        if re.match(r"^\|\s*[—-]\s*\|", lines[i].strip()):
            lines[i] = row
            return "\n".join(lines).rstrip("\n") + "\n"
    last_table = table_lines[-1]
    next_lines = [*lines[: last_table + 1], row, *lines[last_table + 1 :]]
    return "\n".join(next_lines).rstrip("\n") + "\n"


def _update_index(index_text: str, targets: list[tuple[str, str, dict[str, str]]], today: str) -> str:
    text = replace_frontmatter_field(index_text, "updated", f'"{today}T00:00"') if FRONTMATTER_RE.match(index_text) else index_text
    section_headers = {
        "entities": ("## Entities", ["| File | Type | Domain | Date |", "|------|------|--------|------|"]),
        "concepts": ("## Concepts", ["| File | Domain | Date |", "|------|--------|------|"]),
        "synthesis": ("## Synthesis", ["| File | Theme | Domain | Date |", "|------|-------|--------|------|"]),
        "wings_project": ("### Projects", ["| File | Client | Status | Updated |", "|------|--------|--------|---------|"]),
        "wings_person": ("### People", ["| File | Relationship | Domain | Updated |", "|------|-------------|--------|---------|"]),
    }
    for target_rel, folder, fm in targets:
        stem = PurePosixPath(target_rel).stem
        if re.search(rf"\[\[{re.escape(stem)}(?:\\?\||\]\])", text):
            row_pat = re.compile(rf"^(\| \[\[{re.escape(stem)}(?:\\?\|[^\]]*)?\]\].*\| )\d{{4}}-\d{{2}}-\d{{2}} \|$", re.MULTILINE)
            text = row_pat.sub(rf"\g<1>{today} |", text, count=1)
            continue
        key = ("wings_person" if fm.get("wing_type", "").casefold() == "person" else "wings_project") if folder == "wings" else folder
        heading, fallback_hdr = section_headers[key]
        row = _default_index_row(folder, stem, fm, today)
        text = _insert_row_in_section(text, heading, row, fallback_hdr)
    return text


def _insert_log_entry(old_log: str, entry: str) -> str:
    if not old_log.strip():
        return entry
    if old_log.startswith("---"):
        match = re.search(r"^##\s+", old_log, re.MULTILINE)
        if match:
            return old_log[: match.start()] + entry + "\n" + old_log[match.start() :]
        return old_log.rstrip("\n") + "\n\n" + entry
    return entry + "\n" + old_log


_BULLET_PREFIX_RE = re.compile(r"^[-*+]\s+")


def _one_line(text: str) -> str:
    return " ".join(str(text or "").split())


def _evidence_bullet(path: str, line: int, quote: str) -> str:
    return f"- `{path}` (line {line}): {_one_line(quote)}"


def _drawer_contains_evidence(text: str, path: str, line: int) -> bool:
    """True when a drawer already freezes evidence `path:line` (auto-drawer or `path:line` form)."""
    return f"`{path}` (line {line})" in text or re.search(re.escape(f"{path}:{line}") + r"(?!\d)", text) is not None


def _append_missing_evidence(text: str, evidence: list[tuple[str, int, str]]) -> str:
    """Freeze every evidence item in the drawer's `## Source Evidence` section."""
    missing = [_evidence_bullet(p, ln, q) for p, ln, q in evidence if not _drawer_contains_evidence(text, p, ln)]
    if not missing:
        return text
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip().casefold() == "## source evidence"), -1)
    if start == -1:
        return text.rstrip("\n") + "\n\n## Source Evidence\n" + "\n".join(missing) + "\n"
    end = next((j for j in range(start + 1, len(lines)) if re.match(r"^#{1,2}\s", lines[j])), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return "\n".join([*lines[:end], *missing, *lines[end:]]).rstrip("\n") + "\n"


def _set_frontmatter_value(text: str, key: str, value: str) -> str:
    """Set `key: value`, replacing a previous scalar, inline list or block list."""
    match = FRONTMATTER_RE.match(text)
    if not match:
        raise promotion.ProposalError("frontmatter is missing")
    kept: list[str] = []
    skipping = False
    for line in match.group(1).splitlines(keepends=True):
        if re.match(rf"^{re.escape(key)}:", line):
            skipping = True
            continue
        if skipping and re.match(r"^[ \t]*-[ \t]", line):
            continue
        skipping = False
        kept.append(line)
    stripped = text[: match.start(1)] + "".join(kept) + text[match.end(1) :]
    return replace_frontmatter_field(stripped, key, value)


def _dedupe_keywords(keywords: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for keyword in keywords:
        clean = str(keyword or "").strip()
        key = topic_match_text(clean)
        if clean and key not in seen:
            seen.add(key)
            out.append(clean)
    return out


def _render_auto_drawer(
    *,
    stem: str,
    title: str,
    summary: str,
    evidence: list[tuple[str, int, str]],
    agent_id: str,
    today: str,
    wing_target: str = "",
    topic_keywords: list[str] | None = None,
) -> str:
    ev_lines = "\n".join(_evidence_bullet(p, ln, q) for p, ln, q in evidence)
    origins = ", ".join(sorted({p for p, _, _ in evidence}))
    # Quotes of bullet memory lines already start with "- "; strip it so items are not "- - ...".
    summary_block = summary.strip() or "\n".join(f"- {_BULLET_PREFIX_RE.sub('', _one_line(q))}" for _, _, q in evidence)
    wings_json = json.dumps([PurePosixPath(wing_target).stem] if wing_target else [], ensure_ascii=False)
    return f"""---
title: {json.dumps(title, ensure_ascii=False)}
type: drawer
created: {today}
updated: {today}
session_date: {today}
agent_id: {json.dumps(agent_id, ensure_ascii=False)}
compiled: true
wing_target: {json.dumps(wing_target, ensure_ascii=False)}
wings_updated: {wings_json}
topic_keywords: {json.dumps(topic_keywords or [], ensure_ascii=False)}
domain: []
tags:
  - wiki
  - wiki/drawer
status: locked
confidence: high
valid_from: {today}
valid_to:
supersedes:
superseded_by:
source: "memory/promoted"
source_origin: {json.dumps(origins, ensure_ascii=False)}
---

## Discoveries & Insights
{summary_block}

## Source Evidence
{ev_lines}
"""


def _supersede_decisions_text(
    old_text: str,
    *,
    line_no: int,
    new_decision: str | None,
    by: str,
    agent_id: str,
    today: str,
) -> tuple[str, str]:
    lines = old_text.splitlines()
    if line_no < 1 or line_no > len(lines):
        raise promotion.ProposalError(f"supersede-decision-line {line_no} out of range (1..{len(lines)})")
    old_line = lines[line_no - 1]
    if not old_line.strip().startswith("- "):
        raise promotion.ProposalError(f"line {line_no} in {DECISIONS_REL} is not a bullet decision entry")
    status_match = re.search(r"\bStatus:\s*([A-Za-z_-]+)", old_line, re.IGNORECASE)
    current_status = status_match.group(1).casefold() if status_match else "active"
    if current_status != "active":
        raise promotion.ProposalError(f"line {line_no} in {DECISIONS_REL} does not have Status: active (got {current_status})")
    if status_match:
        lines[line_no - 1] = re.sub(
            r"\bStatus:\s*active\.?",
            f"Status: superseded. Superseded-by: {today}.",
            old_line,
            count=1,
            flags=re.IGNORECASE,
        )
    else:
        trimmed = old_line.rstrip()
        sep = " " if trimmed.endswith(".") else ". "
        lines[line_no - 1] = f"{trimmed}{sep}Status: superseded. Superseded-by: {today}."
    next_text = "\n".join(lines).rstrip("\n") + "\n"
    if new_decision and new_decision.strip():
        attr = by if by in {"user", "agent", "source"} else "agent"
        body = " ".join(new_decision.split()).rstrip(".")
        next_text += f"- {today}: {body}. Attribution: {attr} ({agent_id}). Status: active.\n"
    if FRONTMATTER_RE.match(next_text):
        next_text = _bump_updated(next_text, today)
    return next_text, old_line.strip()


def _normalize_drawer_rel(slug: str, today: str) -> str:
    clean = slug.strip().removesuffix(".md")
    if not clean or "/" in clean or ".." in clean or not re.fullmatch(r"[A-Za-z0-9가-힣._-]+", clean):
        raise promotion.ProposalError(f"invalid drawer slug: {slug}")
    stem = clean if clean.startswith("drawer-") else f"drawer-{today}-{clean}"
    return f"wiki/drawers/{stem}.md"


def build_proposal(
    *,
    vault_root: Path,
    runtime_root: Path,
    agent_id: str,
    private_root: str | None = None,
    candidate_ids: list[str],
    scope: str,
    mode: str,
    targets: list[tuple[str, str]],
    evidence: list[tuple[str, int, str]],
    today: str,
    drawer_slug: str | None = None,
    drawer_text: str | None = None,
    auto_drawer: bool = False,
    drawer_title: str | None = None,
    drawer_summary: str = "",
    topic_keywords: list[str] | None = None,
    supersede_decision_line: int | None = None,
    new_decision: str | None = None,
    by: str = "agent",
    note: str = "",
) -> dict:
    root = vault_root.expanduser().resolve()
    agent_id = _validate_agent_id(agent_id)
    own_private_rel = _resolve_private_rel(root, agent_id, private_root)
    if scope not in {"core_wiki", "project_wing", "both"}:
        raise promotion.ProposalError(f"unsupported scope: {scope}")
    if mode not in {"additive", "new_page", "supersede"}:
        raise promotion.ProposalError(f"unsupported mode: {mode}")
    if not targets:
        raise promotion.ProposalError("at least one target/replacement pair is required")
    if len({t for t, _ in targets}) != len(targets):
        raise promotion.ProposalError("duplicate targets in wiki_promote proposal")
    if not evidence:
        raise promotion.ProposalError("at least one evidence item is required")

    validated_targets: list[tuple[str, str, dict[str, str], str, str]] = []
    core_targets: list[tuple[str, str]] = []
    wing_targets: list[tuple[str, str]] = []
    any_new_target = False

    for target_rel, replacement in targets:
        norm_rel, folder, fm = _validate_target_page(root, target_rel, replacement)
        disk_path = root / norm_rel
        if disk_path.exists() and not disk_path.is_file():
            raise promotion.ProposalError(f"target exists and is not a file: {norm_rel}")
        old_text = disk_path.read_text(encoding="utf-8") if disk_path.is_file() else ""
        if not disk_path.is_file():
            any_new_target = True
            if mode == "additive":
                raise promotion.ProposalError(f"new target requires --mode new_page: {norm_rel}")
        else:
            if replacement == old_text:
                raise promotion.ProposalError(f"replacement does not change target: {norm_rel}")

        added = _added_text(old_text, replacement)
        check_target_text = replacement if (mode == "new_page" or not old_text) else added
        check_secrets(check_target_text, norm_rel)
        if folder in CORE_FOLDERS:
            check_core_identifiers(check_target_text, norm_rel)
            core_targets.append((norm_rel, replacement))
        elif folder == "wings":
            wing_targets.append((norm_rel, replacement))

        if not any(tag in added for tag in EPISTEMIC_TAGS):
            raise promotion.ProposalError(f"added content in {norm_rel} must include an epistemic tag ({'/'.join(EPISTEMIC_TAGS)})")

        bumped = _bump_updated(replacement, today)
        validated_targets.append((norm_rel, folder, fm, bumped, old_text))

    if scope == "core_wiki" and (not core_targets or wing_targets):
        raise promotion.ProposalError("scope=core_wiki requires only core wiki targets (entities/concepts/synthesis)")
    if scope == "project_wing" and (not wing_targets or core_targets):
        raise promotion.ProposalError("scope=project_wing requires only wiki/wings targets")

    # One proposal = one topic. A wing is the topic unit, so a proposal (and the drawer it
    # creates or reuses) may touch at most one wing, every core page in it must bridge to
    # that wing, and every piece of evidence must fall inside the wing's topic_keywords.
    if len(wing_targets) > 1:
        names = ", ".join(PurePosixPath(t).stem for t, _ in wing_targets)
        raise promotion.ProposalError(
            f"one wiki_promote proposal covers one topic and may update at most one wiki/wings page (got {len(wing_targets)}: {names}); "
            "split it into one proposal per wing, each with its own drawer"
        )
    wing_rel, wing_text = wing_targets[0] if wing_targets else ("", "")
    wing_name = PurePosixPath(wing_rel).stem if wing_rel else ""
    wing_key = wing_name.casefold()
    if scope == "both":
        if not core_targets or not wing_targets:
            raise promotion.ProposalError("scope=both requires both a core wiki target and a wiki/wings target")
        unbridged = [PurePosixPath(t).stem for t, text in core_targets if wing_key not in _linked_stems(text)]
        if unbridged:
            raise promotion.ProposalError(
                f"scope=both requires the 0-hop wikilink [[{wing_name}]] in every core wiki target (missing in: {', '.join(unbridged)}); "
                "a page that is not about this wing's topic belongs in a separate proposal"
            )

    wing_keywords: list[str] = []
    if wing_rel:
        wing_keywords = frontmatter_list(wing_text, "topic_keywords")
        if not wing_keywords:
            raise promotion.ProposalError(
                f"{wing_rel} must declare topic_keywords in its frontmatter (e.g. topic_keywords: [\"repo-or-service\", \"TICKET-\"]); "
                "they define the wing's topic, and evidence or drawer items outside them are rejected"
            )
        too_short = invalid_topic_keywords(wing_keywords)
        if too_short:
            raise promotion.ProposalError(f"{wing_rel}: topic_keywords entries must have at least 2 characters: {', '.join(too_short)}")
        off_topic = [f"{p}:{ln}" for p, ln, q in evidence if not matched_topic_keywords(q, wing_keywords)]
        if off_topic:
            raise promotion.ProposalError(
                f"evidence outside the topic of [[{wing_name}]] (topic_keywords: {', '.join(wing_keywords)}): {', '.join(off_topic)}; "
                "promote it in a separate proposal under its own wing or core page (or, if it truly belongs here, quote a line naming the topic "
                "or extend the wing's topic_keywords, which needs human review)"
            )
    extra_keywords = _dedupe_keywords(list(topic_keywords or []))
    if extra_keywords and wing_rel:
        raise promotion.ProposalError(
            f"--topic-keyword only applies to drawers without a wing; drawers of [[{wing_name}]] use its topic_keywords (edit the wing frontmatter instead)"
        )

    if mode == "new_page" and not any_new_target:
        raise promotion.ProposalError("mode=new_page requires at least one non-existing target")
    if mode == "supersede" and not any(
        re.search(r"^##\s+History|^supersedes:|^superseded_by:", text, re.MULTILINE) for _, _, _, text, _ in validated_targets
    ):
        raise promotion.ProposalError("supersede requires a ## History section or supersession metadata")

    # Drawer creation or reuse. A drawer holds one topic: it is bound to this proposal's
    # single wing (or, without a wing, to exactly one core page plus declared keywords),
    # and every item it freezes must mention one of its topic keywords.
    changes: list[promotion.ChangeSpec] = []
    created_drawer_rel: str | None = None
    created_drawer_text = ""
    drawers_dir = root / "wiki/drawers"
    drawer_files = {p.stem.casefold(): p for p in sorted(drawers_dir.glob("*.md"))} if drawers_dir.is_dir() else {}
    retired_drawers = retired_drawer_stems(
        {stem: path.read_text(encoding="utf-8", errors="ignore") for stem, path in drawer_files.items()}
    )
    linked_drawers: set[str] = set()
    for _, _, _, text, _ in validated_targets:
        for stem in _linked_stems(text):
            if stem.startswith("drawer-") or stem in drawer_files:
                linked_drawers.add(stem)

    if drawer_slug:
        drawer_rel = _normalize_drawer_rel(drawer_slug, today)
        _reject_symlink_components(root, drawer_rel, "drawer")
        drawer_stem = PurePosixPath(drawer_rel).stem
        drawer_disk = root / drawer_rel
        if drawer_text is not None or auto_drawer:
            if drawer_disk.exists():
                raise promotion.ProposalError(f"drawer already exists: {drawer_rel}")
            if not wing_rel and len(core_targets) != 1:
                raise promotion.ProposalError(
                    f"a drawer holds one topic: without a wing it may back only one core wiki page (got {len(core_targets)}); "
                    f"split the proposal, or link the same drawer from a later proposal with --drawer-slug {drawer_stem}"
                )
            if drawer_text is not None:
                rendered_drawer = drawer_text
                declared_wings = drawer_bound_wings(rendered_drawer)
                file_keywords = frontmatter_list(rendered_drawer, "topic_keywords")
                if wing_rel:
                    if declared_wings - {wing_key}:
                        raise promotion.ProposalError(
                            f"drawer file for {drawer_rel} is bound to another wing ({', '.join(sorted(declared_wings - {wing_key}))}); "
                            f"a drawer created with [[{wing_name}]] belongs to that wing only"
                        )
                    if file_keywords and {topic_match_text(k) for k in file_keywords} != {topic_match_text(k) for k in wing_keywords}:
                        raise promotion.ProposalError(
                            f"drawer file topic_keywords must equal the topic_keywords of [[{wing_name}]] (or be omitted)"
                        )
                    drawer_keywords = wing_keywords
                    rendered_drawer = _set_frontmatter_value(rendered_drawer, "wing_target", json.dumps(wing_rel, ensure_ascii=False))
                    rendered_drawer = _set_frontmatter_value(rendered_drawer, "wings_updated", json.dumps([wing_name], ensure_ascii=False))
                else:
                    if declared_wings:
                        raise promotion.ProposalError(
                            f"drawer file for {drawer_rel} is bound to wing {', '.join(sorted(declared_wings))}; "
                            "create a wing's drawer in a proposal that updates that wing"
                        )
                    drawer_keywords = _dedupe_keywords([*extra_keywords, *file_keywords])
                rendered_drawer = _set_frontmatter_value(rendered_drawer, "topic_keywords", json.dumps(drawer_keywords, ensure_ascii=False))
                rendered_drawer = _append_missing_evidence(rendered_drawer, evidence)
            else:
                drawer_keywords = wing_keywords or extra_keywords
                rendered_drawer = _render_auto_drawer(
                    stem=drawer_stem,
                    title=drawer_title or f"Drawer — {drawer_stem.removeprefix('drawer-')}",
                    summary=drawer_summary,
                    evidence=evidence,
                    agent_id=agent_id,
                    today=today,
                    wing_target=wing_rel,
                    topic_keywords=drawer_keywords,
                )
            if not drawer_keywords:
                raise promotion.ProposalError(
                    f"drawer {drawer_rel} has no wing, so it must declare its topic: pass --topic-keyword <keyword> "
                    "(repeatable) or topic_keywords in --drawer-file"
                )
            too_short = invalid_topic_keywords(drawer_keywords)
            if too_short:
                raise promotion.ProposalError(f"drawer {drawer_rel}: topic keywords must have at least 2 characters: {', '.join(too_short)}")
            check_secrets(rendered_drawer, drawer_rel)
            fm_drawer = parse_frontmatter(rendered_drawer)
            if fm_drawer.get("type") != "drawer" or fm_drawer.get("status") != "locked":
                raise promotion.ProposalError(f"drawer {drawer_rel} must have type: drawer and status: locked")
            missing_d = [k for k in REQUIRED_KEYS if not fm_drawer.get(k)]
            if missing_d:
                raise promotion.ProposalError(f"drawer {drawer_rel} missing frontmatter keys: {', '.join(missing_d)}")
            off_items = off_topic_drawer_items(rendered_drawer, drawer_keywords)
            if off_items:
                shown = "; ".join(f"line {n}: {_one_line(item)[:80]}" for n, item in off_items[:5])
                raise promotion.ProposalError(
                    f"drawer {drawer_rel} would mix topics: {len(off_items)} item(s) mention none of its topic keywords "
                    f"({', '.join(drawer_keywords)}) — {shown}; keep only this topic's items and promote the rest in a separate proposal and drawer"
                )
            rendered_drawer = _bump_updated(rendered_drawer, today)
            changes.append(promotion.ChangeSpec(drawer_rel, rendered_drawer, "create locked 1st-party evidence drawer", expect_missing=True))
            created_drawer_rel = drawer_rel
            created_drawer_text = rendered_drawer
        else:
            if not drawer_disk.is_file():
                raise promotion.ProposalError(f"drawer is missing: {drawer_rel} (pass --drawer-file or --auto-drawer to create)")
            if extra_keywords:
                raise promotion.ProposalError("--topic-keyword only applies when creating a drawer (--auto-drawer or --drawer-file)")
            if drawer_stem.casefold() in retired_drawers:
                raise promotion.ProposalError(
                    f"drawer [[{drawer_stem}]] is superseded (kept as history); reuse or link its successor drawer instead"
                )
            reused_wings = drawer_bound_wings(drawer_disk.read_text(encoding="utf-8", errors="ignore"))
            if len(reused_wings) > 1 or (wing_rel and reused_wings - {wing_key}):
                raise promotion.ProposalError(
                    f"drawer [[{drawer_stem}]] belongs to wing(s) {', '.join(sorted(reused_wings))}; "
                    + (f"a proposal for [[{wing_name}]] cannot reuse it" if wing_rel else "a drawer bound to several wings cannot be reused")
                )
        if drawer_stem.casefold() not in linked_drawers:
            raise promotion.ProposalError(f"target page must link [[{drawer_stem}]] so drawer is not orphaned")
        if wing_rel and drawer_stem.casefold() not in _linked_stems(wing_text):
            raise promotion.ProposalError(f"{wing_rel} must link [[{drawer_stem}]] (e.g. in ## Source Evidence): the drawer belongs to this wing")
    elif extra_keywords:
        raise promotion.ProposalError("--topic-keyword only applies when creating a drawer (--drawer-slug with --auto-drawer or --drawer-file)")

    created_key = PurePosixPath(created_drawer_rel).stem.casefold() if created_drawer_rel else ""

    def _drawer_wings(stem_key: str) -> set[str]:
        if stem_key == created_key:
            return drawer_bound_wings(created_drawer_text)
        path = drawer_files.get(stem_key)
        return drawer_bound_wings(path.read_text(encoding="utf-8", errors="ignore")) if path else set()

    # A newly added drawer link must stay inside one topic: a wing may only add its own
    # drawers, and a core page that cites a wing's drawer must also carry the 0-hop
    # [[wing]] bridge (otherwise an unrelated page piggybacks on that wing's evidence).
    for norm_rel, folder, _, text, old_text in validated_targets:
        page_links = _linked_stems(text)
        for stem_key in sorted(page_links - _linked_stems(old_text)):
            if stem_key != created_key and stem_key not in drawer_files:
                continue
            if stem_key in retired_drawers:
                raise promotion.ProposalError(
                    f"{norm_rel} newly links [[{stem_key}]], a superseded drawer kept as history; link its successor drawer instead"
                )
            bound = _drawer_wings(stem_key)
            if len(bound) > 1:
                raise promotion.ProposalError(
                    f"{norm_rel} links [[{stem_key}]], a drawer bound to several wings ({', '.join(sorted(bound))}); link a single-topic drawer instead"
                )
            if folder == "wings":
                if bound and bound != {wing_key}:
                    raise promotion.ProposalError(
                        f"{norm_rel} links [[{stem_key}]], which belongs to wing {next(iter(bound))}; a drawer belongs to exactly one wing"
                    )
            elif bound and not bound <= page_links:
                owner = next(iter(bound))
                raise promotion.ProposalError(
                    f"{norm_rel} links drawer [[{stem_key}]] of wing [[{owner}]] without the 0-hop link [[{owner}]]; "
                    "add the bridge, or keep this page out of that wing's topic"
                )

    # Private-origin evidence must be frozen in a drawer: the one created here, or an
    # existing drawer of the same topic that already contains that exact evidence line.
    private_items = [(p, ln) for p, ln, _ in evidence if _is_private_evidence_path(root, p, own_private_rel)]
    if private_items and not created_drawer_rel:
        snapshot_texts = []
        for stem_key in sorted(linked_drawers):
            path = drawer_files.get(stem_key)
            if not path or stem_key in retired_drawers:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            bound = drawer_bound_wings(text)
            if len(bound) <= 1 and (not wing_rel or bound <= {wing_key}):
                snapshot_texts.append(text)
        if not snapshot_texts:
            raise promotion.ProposalError(
                "private-origin evidence requires a locked wiki/drawers/ snapshot linked from a target page"
            )
        unfrozen = [f"{p}:{ln}" for p, ln in private_items if not any(_drawer_contains_evidence(t, p, ln) for t in snapshot_texts)]
        if unfrozen:
            raise promotion.ProposalError(
                "private-origin evidence requires a locked wiki/drawers/ snapshot linked from a target page; "
                f"not frozen in any linked drawer of this topic: {', '.join(unfrozen)} (create one with --drawer-slug ... --auto-drawer)"
            )

    for norm_rel, _, _, bumped, old_text in validated_targets:
        changes.append(
            promotion.ChangeSpec(
                norm_rel,
                bumped,
                "promote memory knowledge to wiki",
                expect_missing=not bool(old_text),
            )
        )

    evidence_items = [promotion.Evidence(p, ln, q) for p, ln, q in evidence]

    # Atomic decision supersede in 12-shared/memory_decisions.md
    if supersede_decision_line is not None:
        if mode != "supersede":
            raise promotion.ProposalError("--supersede-decision-line requires --mode supersede")
        dec_path = root / DECISIONS_REL
        if not dec_path.is_file():
            raise promotion.ProposalError(f"{DECISIONS_REL} is missing")
        if new_decision:
            check_secrets(new_decision, "new-decision")
        next_dec, old_line_quote = _supersede_decisions_text(
            dec_path.read_text(encoding="utf-8"),
            line_no=supersede_decision_line,
            new_decision=new_decision,
            by=by,
            agent_id=agent_id,
            today=today,
        )
        changes.append(promotion.ChangeSpec(DECISIONS_REL, next_dec, "supersede decision atomically with wiki update"))
        if not any(p == DECISIONS_REL and ln == supersede_decision_line for p, ln, _ in evidence):
            evidence_items.append(promotion.Evidence(DECISIONS_REL, supersede_decision_line, old_line_quote))
    elif new_decision:
        raise promotion.ProposalError("--new-decision requires --supersede-decision-line")

    # Atomic wiki/index.md and wiki/log.md updates
    index_path = root / "wiki/index.md"
    log_path = root / "wiki/log.md"
    if not index_path.is_file() or not log_path.is_file():
        raise promotion.ProposalError("wiki/index.md and wiki/log.md are required")

    index_targets = [(norm_rel, folder, fm) for norm_rel, folder, fm, _, _ in validated_targets]
    next_index = _update_index(index_path.read_text(encoding="utf-8"), index_targets, today)
    changes.append(promotion.ChangeSpec("wiki/index.md", next_index, "update wiki index for promoted pages"))

    stems_csv = ", ".join(" ".join(PurePosixPath(t).stem.splitlines()) for t, _, _, _, _ in validated_targets)
    log_lines = [
        f"## {today} — PROMOTE | {stems_csv}",
        "",
        f"- Scope: {scope} ({mode})",
        f"- Targets: {', '.join(f'[[{PurePosixPath(t).stem}]]' for t, _, _, _, _ in validated_targets)}",
    ]
    if created_drawer_rel:
        log_lines.append(f"- Drawer: [[{PurePosixPath(created_drawer_rel).stem}]]")
    for p, ln, _ in evidence:
        log_lines.append(f"- Evidence: `{p}:{ln}`")
    if note:
        clean_note = " ".join(note.splitlines()).strip()
        if clean_note:
            log_lines.append(f"- Note: {clean_note}")
    log_lines.append("")
    next_log = _insert_log_entry(log_path.read_text(encoding="utf-8"), "\n".join(log_lines))
    changes.append(promotion.ChangeSpec("wiki/log.md", next_log, "record wiki promotion log entry"))

    # Atomic shared ledger update in 12-shared/wiki_promote_state.jsonl
    clean_cids = [c.strip() for c in candidate_ids if c and c.strip()]
    if clean_cids:
        state_path = root / STATE_REL
        _reject_symlink_components(root, STATE_REL, "state ledger")
        old_state = state_path.read_text(encoding="utf-8") if state_path.is_file() else ""
        if old_state and not old_state.endswith("\n"):
            old_state += "\n"
        now_utc = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        target_list = [t for t, _, _, _, _ in validated_targets]
        if created_drawer_rel:
            target_list.append(created_drawer_rel)
        new_rows = "".join(
            json.dumps(
                {
                    "candidate_id": cid,
                    "status": "promoted",
                    "scope": scope,
                    "mode": mode,
                    "targets": target_list,
                    "reviewed_by": agent_id,
                    "updated_at": now_utc,
                    "note": note,
                },
                ensure_ascii=False,
            )
            + "\n"
            for cid in clean_cids
        )
        changes.append(
            promotion.ChangeSpec(
                STATE_REL,
                old_state + new_rows,
                "append promoted candidates to shared promotion state ledger",
                append_text=new_rows,
            )
        )

    proposal = promotion.create_proposal(
        vault_root=root,
        runtime_root=runtime_root,
        kind="wiki_promote",
        agent_id=agent_id,
        changes=changes,
        evidence=evidence_items,
        risk=f"wiki_promote ({scope}, {mode}) updates {', '.join(c.target_path for c in changes)}",
        verification=["python3 12-shared/scripts/wiki_lint.py --json"],
        metadata={
            "scope": scope,
            "mode": mode,
            "candidate_ids": clean_cids,
            "drawer": created_drawer_rel,
        },
    )
    return {"scope": scope, "mode": mode, "proposal": proposal}


def mark_state(
    *,
    vault_root: Path,
    runtime_root: Path | None = None,
    agent_id: str,
    candidate_ids: list[str],
    status: str,
    scope: str,
    note: str,
    apply: bool,
    operator_approved: bool,
) -> dict:
    root = vault_root.expanduser().resolve()
    agent_id = _validate_agent_id(agent_id)
    if status not in {"skipped", "deferred"}:
        raise promotion.ProposalError(f"unsupported mark status: {status}")
    if scope not in {"memory_only", "core_wiki", "project_wing", "both"}:
        raise promotion.ProposalError(f"unsupported mark scope: {scope}")
    if not candidate_ids:
        raise promotion.ProposalError("at least one --candidate-id is required")
    if not note.strip():
        raise promotion.ProposalError("--note is required when marking promotion state")

    _reject_symlink_components(root, STATE_REL, "state ledger")
    now_utc = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    records = [
        {
            "candidate_id": cid.strip(),
            "status": status,
            "scope": scope,
            "targets": [],
            "reviewed_by": agent_id,
            "updated_at": now_utc,
            "note": note.strip(),
        }
        for cid in candidate_ids
        if cid.strip()
    ]
    if not apply:
        return {"mode": "dry-run", "target": STATE_REL, "records": records}
    if not operator_approved:
        raise promotion.ProposalError("MEMORY_OPERATOR_APPROVED=1 is required to apply wiki_promote mark")
    eff_runtime = runtime_root.expanduser().resolve() if runtime_root else promotion.default_runtime_root(root)
    state_path = root / STATE_REL
    new_rows = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
    with promotion.ledger_lock(root, eff_runtime, agent_id=agent_id, note="wiki_promote mark"):
        old_state = state_path.read_text(encoding="utf-8") if state_path.is_file() else ""
        if old_state and not old_state.endswith("\n"):
            old_state += "\n"
        promotion._atomic_write(state_path, (old_state + new_rows).encode("utf-8"), "mark")
    return {"mode": "applied", "target": STATE_REL, "records": records}


def _parse_evidence(value: str) -> tuple[str, int, str]:
    match = re.match(r"^([^:]+):(\d+):(.*)$", value)
    if not match or not match.group(1) or not match.group(3):
        raise ValueError("evidence must be <vault-relative-path>:<line>:<verbatim quote>")
    return match.group(1), int(match.group(2)), match.group(3)


def main(argv: list[str] | None = None) -> int:
    default_vault = vault_root()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    c_parser = sub.add_parser("candidates")
    c_parser.add_argument("--vault", default=str(default_vault), type=Path)
    c_parser.add_argument("--runtime-root", type=Path)
    c_parser.add_argument("--agent-id", default=os.environ.get("OBSIDIAN_AGENT_ID", "codex"))
    c_parser.add_argument("--private-root")
    c_parser.add_argument("--all-agents", action="store_true")
    c_parser.add_argument("--include-drafts", action="store_true")
    c_parser.add_argument("--source-kinds", default=",".join(DEFAULT_SOURCE_KINDS))
    c_parser.add_argument("--limit", type=int, default=50)
    c_parser.add_argument("--json", action="store_true")

    p_parser = sub.add_parser("propose")
    p_parser.add_argument("--vault", default=str(default_vault), type=Path)
    p_parser.add_argument("--runtime-root", type=Path)
    p_parser.add_argument("--agent-id", default=os.environ.get("OBSIDIAN_AGENT_ID", "codex"))
    p_parser.add_argument("--private-root")
    p_parser.add_argument("--candidate-id", action="append", default=[])
    p_parser.add_argument("--scope", required=True, choices=["core_wiki", "project_wing", "both"])
    p_parser.add_argument("--mode", required=True, choices=["additive", "new_page", "supersede"])
    p_parser.add_argument("--target", action="append", required=True)
    p_parser.add_argument("--replacement", action="append", required=True, type=Path)
    p_parser.add_argument("--evidence", action="append", required=True)
    p_parser.add_argument("--drawer-slug")
    p_parser.add_argument("--drawer-file", type=Path)
    p_parser.add_argument("--auto-drawer", action="store_true")
    p_parser.add_argument("--drawer-title")
    p_parser.add_argument("--drawer-summary", default="")
    p_parser.add_argument(
        "--topic-keyword",
        action="append",
        default=[],
        help="topic keyword for a new drawer without a wing (repeatable); a wing's drawers use the wing's topic_keywords",
    )
    p_parser.add_argument("--supersede-decision-line", type=int)
    p_parser.add_argument("--new-decision")
    p_parser.add_argument("--by", default="agent", choices=["user", "agent", "source"])
    p_parser.add_argument("--note", default="")
    p_parser.add_argument("--today", default=dt.date.today().isoformat())
    p_parser.add_argument("--json", action="store_true")

    m_parser = sub.add_parser("mark")
    m_parser.add_argument("--vault", default=str(default_vault), type=Path)
    m_parser.add_argument("--runtime-root", type=Path)
    m_parser.add_argument("--agent-id", default=os.environ.get("OBSIDIAN_AGENT_ID", "codex"))
    m_parser.add_argument("--candidate-id", action="append", required=True)
    m_parser.add_argument("--status", default="skipped", choices=["skipped", "deferred"])
    m_parser.add_argument("--scope", default="memory_only", choices=["memory_only", "core_wiki", "project_wing", "both"])
    m_parser.add_argument("--note", required=True)
    m_parser.add_argument("--apply", action="store_true")
    m_parser.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "candidates":
            vroot = args.vault.expanduser().resolve()
            rroot = args.runtime_root.expanduser().resolve() if args.runtime_root else promotion.default_runtime_root(vroot)
            kinds = [k.strip() for k in args.source_kinds.split(",") if k.strip()]
            result = discover_candidates(
                vroot,
                runtime_root=rroot,
                agent_id=args.agent_id,
                private_root=args.private_root,
                all_agents=args.all_agents,
                include_drafts=args.include_drafts,
                source_kinds=kinds,
                limit=args.limit,
            )
        elif args.command == "propose":
            if len(args.target) != len(args.replacement):
                raise ValueError("--target and --replacement must be provided in matching pairs")
            vroot = args.vault.expanduser().resolve()
            rroot = args.runtime_root.expanduser().resolve() if args.runtime_root else promotion.default_runtime_root(vroot)
            paired = [(t, p.read_text(encoding="utf-8")) for t, p in zip(args.target, args.replacement)]
            drawer_text = args.drawer_file.read_text(encoding="utf-8") if args.drawer_file else None
            result = build_proposal(
                vault_root=vroot,
                runtime_root=rroot,
                agent_id=args.agent_id,
                private_root=args.private_root,
                candidate_ids=args.candidate_id,
                scope=args.scope,
                mode=args.mode,
                targets=paired,
                evidence=[_parse_evidence(e) for e in args.evidence],
                today=args.today,
                drawer_slug=args.drawer_slug,
                drawer_text=drawer_text,
                auto_drawer=args.auto_drawer,
                drawer_title=args.drawer_title,
                drawer_summary=args.drawer_summary,
                topic_keywords=args.topic_keyword,
                supersede_decision_line=args.supersede_decision_line,
                new_decision=args.new_decision,
                by=args.by,
                note=args.note,
            )
        else:
            result = mark_state(
                vault_root=args.vault,
                runtime_root=args.runtime_root,
                agent_id=args.agent_id,
                candidate_ids=args.candidate_id,
                status=args.status,
                scope=args.scope,
                note=args.note,
                apply=args.apply,
                operator_approved=os.environ.get("MEMORY_OPERATOR_APPROVED") == "1",
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (promotion.ProposalError, ValueError, OSError) as exc:
        print(f"wiki_promote error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
