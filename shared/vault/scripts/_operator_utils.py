#!/usr/bin/env python3
"""Shared helpers for Codex memory-operator dry-run scripts."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import Iterable


WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\]|#\\]+)(?:#[^\]|\\]+)?(?:\\?\|[^\]]+)?\]\]")
FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(|.*?\r?\n)---(?=[ \t]*(?:\r?\n|\Z))", re.DOTALL)
CANONICAL_TOP_DIRS = {"12-shared", "wiki", "raw-sources", "templates"}


def vault_root() -> Path:
    return Path(__file__).resolve().parents[2]


def rel(path: Path, root: Path | None = None) -> str:
    root = root or vault_root()
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""


def strip_frontmatter(text: str) -> str:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return text
    return re.sub(r"^[ \t]*\r?\n", "", text[match.end() :], count=1)


def load_json(path: Path) -> dict:
    raw = read_text(path).strip()
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _safe_private_rel(private_rel: str) -> str:
    pure = PurePosixPath(str(private_rel or "").strip())
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise ValueError(f"unsafe private_root path: {private_rel!r}")
    norm = pure.as_posix().rstrip("/")
    if not norm or pure.parts[0] in CANONICAL_TOP_DIRS:
        raise ValueError(f"private_root cannot point inside canonical folder: {private_rel!r}")
    return norm


def resolve_private_root(vault_root: Path, agent_id: str | None = None, private_root: str | None = None) -> Path:
    root = vault_root.expanduser().resolve()
    aid = (agent_id or os.environ.get("OBSIDIAN_AGENT_ID") or "").strip()
    chosen: str | None = None
    if private_root is not None and private_root.strip():
        chosen = _safe_private_rel(private_root)
    else:
        env_priv = os.environ.get("OBSIDIAN_PRIVATE_ROOT", "").strip()
        env_agent = os.environ.get("OBSIDIAN_AGENT_ID", "").strip()
        if env_priv and (not aid or not env_agent or env_agent == aid):
            chosen = _safe_private_rel(env_priv)
        elif aid:
            routing = load_json(root / "12-shared/memory_routing.json")
            agents = routing.get("agents") if isinstance(routing, dict) else None
            info = agents.get(aid) if isinstance(agents, dict) else None
            raw = str(info.get("vault_private_root") or "").strip() if isinstance(info, dict) else ""
            chosen = _safe_private_rel(raw) if raw else None
    if chosen is None:
        if not aid or "/" in aid or "\\" in aid or aid in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9._-]+", aid):
            raise ValueError("agent_id or private_root must be a simple identifier")
        chosen = f"12-{aid}"
    cursor = root
    for part in PurePosixPath(chosen).parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"private root contains a symlink: {chosen}")
    target = (root / PurePosixPath(chosen)).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"private root escapes vault: {chosen}")
    return target


def load_review_state(path: Path) -> dict[str, dict]:
    state: dict[str, dict] = {}
    if not path.exists():
        return state
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        item_id = item.get("id")
        if item_id:
            state[item_id] = item
    return state


def markdown_table(headers: list[str], rows: Iterable[Iterable[object]]) -> str:
    out = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        out.append("| " + " | ".join(_cell(value) for value in row) + " |")
    return "\n".join(out)


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    return text.replace("\n", "<br>").replace("|", "\\|")


def approval_packet(
    operation: str,
    files_to_read: list[str],
    files_to_write: list[str] | None = None,
    files_to_move: list[str] | None = None,
    risks: list[str] | None = None,
    verification: list[str] | None = None,
) -> str:
    lines = [
        "## Approval Packet",
        "",
        f"- Operation: `{operation}`",
        "- Mode: `dry-run -> apply`",
        f"- Files to read: {', '.join(f'`{p}`' for p in files_to_read) or 'none'}",
        f"- Files to write: {', '.join(f'`{p}`' for p in (files_to_write or [])) or 'none before approval'}",
        f"- Files to move: {', '.join(f'`{p}`' for p in (files_to_move or [])) or 'none before approval'}",
        "- Raw sources affected: read-only",
        "- Shared memory writes: none before approval",
        f"- Risks: {'; '.join(risks or ['classification can be wrong without reading full source'])}",
        f"- Rollback: inspect `git status --short` and revert only approved changes if apply mode is later used",
        f"- Verification: {'; '.join(verification or ['git status --short'])}",
    ]
    return "\n".join(lines)
