#!/usr/bin/env python3
"""Read-only lexical and metadata recall over approved memory surfaces."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from _operator_utils import FRONTMATTER_RE, resolve_private_root, strip_frontmatter, validate_agent_id


class RecallError(RuntimeError):
    """Recall arguments or vault discovery are invalid."""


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


def tokens(query: str) -> list[str]:
    return re.findall(r"[^\W_]+", query.casefold(), flags=re.UNICODE)


def snippet(text: str, query_terms: list[str], limit: int = 240) -> str:
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip() and not line.startswith("---")]
    matching = [line for line in lines if any(term in line.casefold() for term in query_terms)]
    value = matching[0] if matching else " ".join(lines)
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def score(text: str, path: str, query: str, query_terms: list[str]) -> float:
    lowered = text.casefold()
    value = 0.0
    for term in query_terms:
        value += lowered.count(term)
        value += 2 * path.casefold().count(term)
    phrase = " ".join(query.casefold().split())
    if phrase and phrase in lowered:
        value += 3.0
    return round(value, 4)


TYPE_ALIASES = {
    "active": "memory_active",
    "memory_active": "memory_active",
    "correction": "corrections",
    "corrections": "corrections",
    "memory_corrections": "corrections",
    "decision": "decisions",
    "decisions": "decisions",
    "shared_decisions": "decisions",
    "lesson": "lesson",
    "lessons": "lesson",
    "wiki": "wiki",
}
SOURCE_PRIORITY = {"memory_active": 50, "corrections": 40, "decisions": 30, "lesson": 20, "wiki": 10}
EXCLUDED_STATUSES = {"superseded", "archived", "review", "draft", "pending", "locked", "stale", "weakened", "deprecated"}
EXCLUDED_WIKI_FILES = {"AGENTS.md", "CLAUDE.md", "index.md", "log.md"}


def candidate_paths(vault_root: Path, agent_id: str) -> list[tuple[Path, str]]:
    vault_root = vault_root.expanduser().resolve()
    candidates: list[tuple[Path, str]] = []
    try:
        private = resolve_private_root(vault_root, agent_id)
    except ValueError:
        private = None
    if private is not None:
        candidates.extend([
            (private / "memory_active.md", "memory_active"),
            (private / "memory_corrections.md", "corrections"),
        ])
    candidates.append((vault_root / "12-shared/memory_decisions.md", "decisions"))
    if private is not None:
        lessons = private / "lessons"
        if lessons.is_dir():
            candidates.extend((path, "lesson") for path in sorted(lessons.rglob("*.md")) if path.name.casefold() != "readme.md")
    wiki = vault_root / "wiki"
    if wiki.is_dir():
        for path in sorted(wiki.rglob("*.md")):
            wiki_rel = path.relative_to(wiki)
            if wiki_rel.parts[0] == "drawers" or wiki_rel.as_posix() in EXCLUDED_WIKI_FILES:
                continue
            candidates.append((path, "wiki"))
    return candidates


def allowed_source(path: Path, vault_root: Path, agent_id: str, result_type: str) -> bool:
    vault_root = vault_root.expanduser().resolve()
    if result_type in {"memory_active", "corrections", "lesson"}:
        try:
            allowed_root = resolve_private_root(vault_root, agent_id)
        except ValueError:
            return False
    elif result_type == "decisions":
        allowed_root = vault_root / "12-shared"
    else:
        allowed_root = vault_root / "wiki"
        try:
            wiki_rel = path.resolve().relative_to(allowed_root)
        except (OSError, ValueError):
            try:
                wiki_rel = path.relative_to(allowed_root)
            except ValueError:
                return False
        if wiki_rel.parts and (wiki_rel.parts[0] == "drawers" or wiki_rel.as_posix() in EXCLUDED_WIKI_FILES):
            return False
    try:
        root_relative = allowed_root.relative_to(vault_root)
    except ValueError:
        return False
    cursor = vault_root
    for part in root_relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return False
    try:
        path.resolve().relative_to(allowed_root.resolve())
    except (OSError, ValueError):
        return False
    return True


def recall(
    *,
    vault_root: Path,
    query: str,
    cwd: str | None = None,
    agent_id: str,
    type: str | None = None,
    limit: int = 10,
) -> list[dict[str, object]]:
    vault_root = vault_root.expanduser().resolve()
    query_terms = tokens(query)
    if not query_terms:
        raise RecallError("query must contain at least one lexical term")
    if limit < 1:
        raise RecallError("limit must be a positive integer")
    try:
        agent_id = validate_agent_id(agent_id)
    except ValueError as exc:
        raise RecallError(str(exc)) from exc
    selected_type = TYPE_ALIASES.get(type) if type is not None else None
    if type is not None and selected_type is None:
        raise RecallError(f"unknown type filter: {type}; expected {', '.join(sorted(TYPE_ALIASES))}")
    hits: list[dict[str, object]] = []
    for path, result_type in candidate_paths(vault_root, agent_id):
        if selected_type is not None and result_type != selected_type:
            continue
        if not allowed_source(path, vault_root, agent_id, result_type) or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        fields = parse_frontmatter(text)
        status = fields.get("status", "active").casefold()
        if fields.get("type", "").casefold() == "drawer" or status in EXCLUDED_STATUSES:
            continue
        if result_type == "lesson" and (status != "active" or fields.get("human_reviewed", "false").casefold() != "true"):
            continue
        body = strip_frontmatter(text)
        fm_match = FRONTMATTER_RE.match(text)
        fm_lines = len(text[: fm_match.end()].splitlines()) if fm_match else 0
        if result_type == "decisions":
            entries = []
            for line_number, line in enumerate(text.splitlines(), 1):
                if line_number <= fm_lines or not line.strip().startswith("- "):
                    continue
                status_match = re.search(r"\bStatus:\s*([A-Za-z_-]+)", line, flags=re.IGNORECASE)
                date_match = re.match(r"\s*-\s*(\d{4}-\d{2}-\d{2})", line)
                entries.append(
                    (
                        line,
                        status_match.group(1).casefold() if status_match else status,
                        date_match.group(1) if date_match else fields.get("updated", ""),
                        line_number,
                    )
                )
        else:
            entries = [(body, status, fields.get("updated") or fields.get("created") or fields.get("session_date", ""), None)]
        relative = path.relative_to(vault_root).as_posix()
        title_hint = fields.get("title", "")
        for entry_text, entry_status, entry_updated, line_number in entries:
            if entry_status in EXCLUDED_STATUSES:
                continue
            searchable = f"{relative}\n{title_hint}\n{entry_text}".casefold()
            if not all(term in searchable for term in query_terms):
                continue
            hits.append(
                {
                    "path": relative,
                    "type": result_type,
                    "status": entry_status,
                    "updated": entry_updated,
                    "score": round(
                        score(entry_text, relative, query, query_terms)
                        + SOURCE_PRIORITY[result_type]
                        + (5 if cwd and fields.get("cwd") == cwd else 0),
                        4,
                    ),
                    "snippet": snippet(entry_text, query_terms),
                    "why": f"lexical matched: {', '.join(query_terms)}; type={result_type}"
                    + (f"; line={line_number}" if line_number is not None else "")
                    + ("; cwd metadata matched" if cwd and fields.get("cwd") == cwd else ""),
                }
            )
    hits.sort(key=lambda hit: (-float(str(hit["score"])), str(hit["path"])))
    return hits[:limit]


def discover_vault(cwd: str) -> Path:
    start = Path(cwd).expanduser()
    if start.is_file():
        start = start.parent
    start = start.resolve()
    for candidate in (start, *start.parents):
        if (candidate / "12-shared").is_dir() and (candidate / "wiki").is_dir():
            return candidate
    raise RecallError(f"could not find a memory vault from cwd: {start}; expected 12-shared/ and wiki/")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only lexical and metadata memory recall")
    parser.add_argument("--query", required=True)
    parser.add_argument("--cwd", default=os.getcwd())
    parser.add_argument("--agent-id", required=True)
    parser.add_argument("--type", dest="type_filter")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--vault", help="explicit vault root; otherwise discover it from --cwd")
    args = parser.parse_args(argv)
    try:
        vault_root = Path(args.vault).expanduser().resolve() if args.vault else discover_vault(args.cwd)
        results = recall(
            vault_root=vault_root,
            query=args.query,
            cwd=args.cwd,
            agent_id=args.agent_id,
            type=args.type_filter,
            limit=args.limit,
        )
    except (RecallError, OSError, UnicodeError) as exc:
        print(f"memory_recall: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(
            json.dumps(
                {
                    "mode": "dry-run",
                    "query": args.query,
                    "cwd": args.cwd,
                    "agent_id": args.agent_id,
                    "results": results,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"MEMORY_RECALL dry-run: {len(results)} result(s); no files changed")
        for hit in results:
            print(f"{float(str(hit['score'])):.4f}\t{hit['path']}\t{hit['snippet']}\t{hit['why']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
