#!/usr/bin/env python3
"""Phase 4 retrieval evaluation for the Codex memory core."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

from _operator_utils import (
    FRONTMATTER_RE,
    approval_packet,
    markdown_table,
    read_text,
    rel,
    resolve_private_root,
    runtime_file_lock,
    strip_frontmatter,
    vault_root,
)

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


TOKEN_RE = re.compile(r"(?:[A-Za-zА-Яа-я0-9_+-]{3,}|[가-힣]{2,})")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)
EXCLUDED_STATUSES = {"draft", "archived", "superseded", "stale", "locked", "pending", "review"}


def _resolve_agent_context(
    root: Path | None = None,
    agent: str | None = None,
    private_root: str | Path | None = None,
) -> tuple[str, Path]:
    eff_agent = (agent or "").strip() or os.environ.get("OBSIDIAN_AGENT_ID", "").strip() or "codex"
    base_root = root.expanduser().resolve() if root is not None else vault_root()
    priv_arg = str(private_root).strip() if private_root is not None and str(private_root).strip() else None
    resolved = resolve_private_root(base_root, eff_agent, private_root=priv_arg)
    priv_rel = Path(resolved.relative_to(base_root))
    return eff_agent, priv_rel


def _search_roots(priv_rel: Path) -> tuple[str, ...]:
    priv = priv_rel.as_posix().rstrip("/")
    return (
        f"{priv}/lessons",
        f"{priv}/memory_active.md",
        f"{priv}/memory_corrections.md",
        f"{priv}/memory_improvements_backlog.md",
        "12-shared/memory_decisions.md",
        "wiki/concepts",
        "wiki/synthesis",
        "wiki/domains",
        "wiki/summaries",
        "wiki/entities",
        "wiki/wings",
    )


_DYNAMIC_ATTRS = {"AGENT_ID", "PRIVATE_ROOT", "EVAL_DIR", "MISS_LOG", "SKIP_LOG", "BASELINE_DIR", "REPLAY_DIR", "SEARCH_ROOTS"}


def __getattr__(name: str):
    if name not in _DYNAMIC_ATTRS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    agent_id, priv_rel = _resolve_agent_context()
    eval_dir = priv_rel / "retrieval-eval"
    mapping = {
        "AGENT_ID": agent_id,
        "PRIVATE_ROOT": priv_rel,
        "EVAL_DIR": eval_dir,
        "MISS_LOG": eval_dir / "missed-retrievals.jsonl",
        "SKIP_LOG": eval_dir / "skipped-candidates.jsonl",
        "BASELINE_DIR": eval_dir / "baselines",
        "REPLAY_DIR": eval_dir / "replay-reports",
        "SEARCH_ROOTS": _search_roots(priv_rel),
    }
    return mapping[name]
STOPWORDS = {
    "and",
    "the",
    "for",
    "with",
    "from",
    "это",
    "как",
    "что",
    "или",
    "для",
    "при",
    "надо",
    "нужно",
    "если",
    "без",
    "где",
    "уже",
}


@dataclass
class Candidate:
    path: str
    kind: str
    confidence: str
    score: int
    reason: str
    matched_terms: list[str]
    heading: str
    snippet: str


def approval_present() -> bool:
    return os.environ.get("MEMORY_OPERATOR_APPROVED") == "1"


def tokens(text: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for token in TOKEN_RE.findall(text.lower()):
        if token in STOPWORDS or token in seen:
            continue
        seen.add(token)
        out.append(token)
    return out


def _parse_frontmatter(text: str) -> dict[str, str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}
    out: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if line.startswith((" ", "\t")) or ":" not in line:
            continue
        k, v = line.split(":", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _is_safe_vault_file(path: Path, anchor_resolved: Path) -> bool:
    if path.is_symlink():
        return False
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return resolved == anchor_resolved or anchor_resolved in resolved.parents


def _eligible_file(path: Path, root: Path, priv_rel: Path, text: str) -> bool:
    relative = rel(path, root)
    priv_prefix = priv_rel.as_posix().rstrip("/") + "/"
    if relative.startswith(f"{priv_prefix}lessons/"):
        if path.name.lower() == "readme.md":
            return False
        fm = _parse_frontmatter(text)
        status = fm.get("status", "").lower()
        reviewed = fm.get("human_reviewed", "").lower() == "true"
        return status == "active" and reviewed
    if relative.startswith("wiki/"):
        if relative.startswith("wiki/drawers/"):
            return False
        fm = _parse_frontmatter(text)
        if fm.get("type", "").lower() == "drawer":
            return False
        status = fm.get("status", "").lower()
        if status and status in EXCLUDED_STATUSES:
            return False
    return True


def _filter_candidate_text(relative: str, text: str) -> str:
    if relative == "12-shared/memory_decisions.md":
        kept: list[str] = []
        for line in strip_frontmatter(text).splitlines():
            if re.search(r"(?:^|\|\s*)Status:\s*(?:review|superseded|archived)\b", line, flags=re.IGNORECASE):
                continue
            kept.append(line)
        return "\n".join(kept)
    return text


def candidate_files(root: Path, *, agent: str | None = None, private_root: str | Path | None = None) -> list[Path]:
    _, priv_rel = _resolve_agent_context(root, agent=agent, private_root=private_root)
    root_resolved = root.expanduser().resolve()
    priv_resolved = (root_resolved / priv_rel).resolve()
    priv_prefix = priv_rel.as_posix().rstrip("/")
    files: list[Path] = []
    for item in _search_roots(priv_rel):
        path = root / item
        if path.is_symlink():
            continue
        anchor = priv_resolved if (item == priv_prefix or item.startswith(f"{priv_prefix}/")) else root_resolved
        if path.is_file() and _is_safe_vault_file(path, anchor):
            files.append(path)
        elif path.is_dir() and _is_safe_vault_file(path, anchor):
            for md in sorted(path.rglob("*.md")):
                if md.is_file() and _is_safe_vault_file(md, anchor):
                    files.append(md)
    return sorted(set(files))


def parse_kind(path: Path, root: Path, text: str, *, agent: str | None = None, private_root: str | Path | None = None) -> str:
    _, priv_rel = _resolve_agent_context(root, agent=agent, private_root=private_root)
    relative = rel(path, root)
    private_rel = priv_rel.as_posix().rstrip("/") + "/"
    if relative.startswith(f"{private_rel}lessons/"):
        match = re.search(r"^type:\s*\"?([^\"\n]+)\"?", text, re.MULTILINE)
        return f"lesson:{match.group(1).strip()}" if match else "lesson"
    if relative == f"{private_rel}memory_corrections.md":
        return "correction"
    if relative.startswith(private_rel):
        return "agent-memory"
    if relative.startswith("12-shared/"):
        return "shared-memory"
    if relative.startswith("wiki/"):
        return "wiki-context"
    return "memory"


def first_heading(text: str) -> str:
    match = HEADING_RE.search(text)
    return match.group(2).strip() if match else "(no heading)"


def snippet_for(text: str, terms: list[str], max_len: int = 220) -> str:
    body = strip_frontmatter(text).lstrip() or text
    lower = body.lower()
    positions = [lower.find(term) for term in terms if lower.find(term) >= 0]
    start = max(0, min(positions) - 80) if positions else 0
    snippet = re.sub(r"\s+", " ", body[start : start + max_len]).strip()
    return snippet


def score_text(text: str, query_terms: list[str]) -> tuple[int, list[str]]:
    lower = text.lower()
    matched = [term for term in query_terms if term in lower]
    if not matched:
        return 0, []
    score = 0
    fm_match = FRONTMATTER_RE.match(text)
    frontmatter = fm_match.group(1).lower() if fm_match else ""
    headings = " ".join(match.group(2).lower() for match in HEADING_RE.finditer(text))
    for term in matched:
        score += lower.count(term)
        if term in headings:
            score += 4
        if term in frontmatter:
            score += 2
    return score, matched


def confidence_for(score: int, matched_count: int, query_count: int) -> str:
    coverage = matched_count / max(query_count, 1)
    if score >= 12 and coverage >= 0.5:
        return "high"
    if score >= 5 and coverage >= 0.25:
        return "medium"
    return "low"


def query(root: Path, query_text: str, limit: int, *, agent: str | None = None, private_root: str | Path | None = None) -> list[Candidate]:
    _, priv_rel = _resolve_agent_context(root, agent=agent, private_root=private_root)
    query_terms = tokens(query_text)
    candidates: list[Candidate] = []
    if not query_terms:
        return candidates
    for path in candidate_files(root, agent=agent, private_root=private_root):
        raw_text = read_text(path)
        if not _eligible_file(path, root, priv_rel, raw_text):
            continue
        relative = rel(path, root)
        filtered = _filter_candidate_text(relative, raw_text)
        score, matched = score_text(filtered, query_terms)
        if score <= 0:
            continue
        kind = parse_kind(path, root, raw_text, agent=agent, private_root=private_root)
        confidence = confidence_for(score, len(matched), len(query_terms))
        candidates.append(
            Candidate(
                path=relative,
                kind=kind,
                confidence=confidence,
                score=score,
                reason=f"matched {len(matched)}/{len(query_terms)} query terms in {kind}",
                matched_terms=matched,
                heading=first_heading(filtered),
                snippet=snippet_for(filtered, matched),
            )
        )
    return sorted(candidates, key=lambda item: (-item.score, item.path))[:limit]


def read_jsonl(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    out: list[dict[str, object]] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            out.append({"invalid_json": line})
    return out


def event_id(prefix: str, payload: dict[str, object]) -> str:
    seed = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}-{digest}"


def _validate_write_target(
    target: Path,
    root: Path | None = None,
    allowed_roots: Iterable[Path] | None = None,
) -> Path:
    if target.is_symlink():
        raise ValueError(f"refusing symlink output target: {target}")
    anchors: list[Path] = []
    if allowed_roots is not None:
        anchors = [a.expanduser().resolve() for a in allowed_roots]
    elif root is not None:
        anchors = [root.expanduser().resolve()]
    parent_res = target.parent.resolve()
    resolved = target.resolve() if target.exists() else (parent_res / target.name)
    if anchors:
        matched = next((anchor for anchor in anchors if resolved == anchor or anchor in resolved.parents), None)
        if matched is None:
            raise ValueError(f"output path is outside permitted directories: {target}")
        cursor = matched
        for part in resolved.relative_to(matched).parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError(f"output path contains a symlink: {target}")
    if root is not None:
        root_resolved = root.expanduser().resolve()
        try:
            rel_parts = target.relative_to(root_resolved).parts
        except ValueError:
            rel_parts = ()
        if rel_parts:
            cursor = root_resolved
            for part in rel_parts:
                cursor = cursor / part
                if cursor.is_symlink():
                    raise ValueError(f"output path contains a symlink: {target}")
    return target


def _atomic_write_text(target: Path, payload: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def append_event(root: Path, relative_log: Path, payload: dict[str, object], apply: bool) -> int:
    target = root / relative_log
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    event = {"created": now, **payload}
    event["id"] = event_id(str(payload.get("kind", "retrieval")), event)
    if not apply:
        print(json.dumps(event, ensure_ascii=False, indent=2))
        print("\nDry-run only. Add --apply with MEMORY_OPERATOR_APPROVED=1 to append this event.")
        return 0
    if not approval_present():
        print("ERROR: apply mode requires MEMORY_OPERATOR_APPROVED=1", file=sys.stderr)
        return 1
    _validate_write_target(target, root)
    target.parent.mkdir(parents=True, exist_ok=True)
    with runtime_file_lock(root, target):
        existing = target.read_text(encoding="utf-8", errors="ignore") if target.exists() else ""
        if existing and not existing.endswith("\n"):
            existing += "\n"
        _atomic_write_text(target, existing + json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
    print(json.dumps(event, ensure_ascii=False, indent=2))
    print(f"\nappended: {target}")
    return 0


def render_candidates(candidates: Iterable[Candidate]) -> str:
    items = list(candidates)
    if not items:
        return "_No candidates._"
    return markdown_table(
        ["confidence", "score", "kind", "path", "reason", "matched_terms", "heading", "snippet"],
        (
            [
                item.confidence,
                item.score,
                item.kind,
                item.path,
                item.reason,
                ", ".join(item.matched_terms),
                item.heading,
                item.snippet,
            ]
            for item in items
        ),
    )


def candidate_paths(candidates: Iterable[Candidate]) -> list[str]:
    return [candidate.path for candidate in candidates]


def jaccard(left: Iterable[str], right: Iterable[str]) -> float:
    left_set = set(left)
    right_set = set(right)
    if not left_set and not right_set:
        return 1.0
    if not left_set or not right_set:
        return 0.0
    return len(left_set & right_set) / len(left_set | right_set)


def baseline_rows(root: Path, queries: list[str], limit: int, *, agent: str | None = None, private_root: str | Path | None = None) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for idx, query_text in enumerate(queries, start=1):
        started = time.perf_counter()
        candidates = query(root, query_text, limit, agent=agent, private_root=private_root)
        latency_ms = int((time.perf_counter() - started) * 1000)
        rows.append(
            {
                "schema_version": 1,
                "id": idx,
                "query": query_text,
                "limit": limit,
                "retrieved_paths": candidate_paths(candidates),
                "top_path": candidates[0].path if candidates else "",
                "latency_ms": latency_ms,
            }
        )
    return rows


def read_queries(path: Path) -> list[str]:
    queries: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="strict").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        queries.append(line)
    return queries


def write_jsonl(
    path: Path,
    rows: Iterable[dict[str, object]],
    apply: bool,
    *,
    root: Path | None = None,
    allowed_roots: Iterable[Path] | None = None,
) -> int:
    rows_list = list(rows)
    if not apply:
        for row in rows_list:
            print(json.dumps(row, ensure_ascii=False, sort_keys=True))
        print("\nDry-run only. Add --apply with MEMORY_OPERATOR_APPROVED=1 to write the baseline/report.")
        return 0
    if not approval_present():
        print("ERROR: apply mode requires MEMORY_OPERATOR_APPROVED=1", file=sys.stderr)
        return 1
    _validate_write_target(path, root, allowed_roots=allowed_roots)
    payload = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows_list)
    _atomic_write_text(path, payload)
    print(f"wrote: {path}")
    return 0


def load_baseline(path: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for line in path.read_text(encoding="utf-8", errors="strict").splitlines():
        if not line.strip():
            continue
        rows.append(json.loads(line))
    return rows


def replay_rows(root: Path, baseline: list[dict[str, object]], *, agent: str | None = None, private_root: str | Path | None = None) -> dict[str, object]:
    results: list[dict[str, object]] = []
    skipped = 0
    errored = 0
    for row in baseline:
        query_text = str(row.get("query", ""))
        if not query_text:
            skipped += 1
            continue
        limit = int(row.get("limit", 8) or 8)
        try:
            started = time.perf_counter()
            current = query(root, query_text, limit, agent=agent, private_root=private_root)
            latency_ms = int((time.perf_counter() - started) * 1000)
            captured_paths = [str(item) for item in row.get("retrieved_paths", []) if item]
            current_paths = candidate_paths(current)
            captured_top = str(row.get("top_path", ""))
            current_top = current_paths[0] if current_paths else ""
            captured_latency = int(row.get("latency_ms", 0) or 0)
            results.append(
                {
                    "id": row.get("id"),
                    "query": query_text,
                    "captured_paths": captured_paths,
                    "current_paths": current_paths,
                    "jaccard": round(jaccard(captured_paths, current_paths), 4),
                    "top1_match": captured_top == current_top,
                    "captured_top": captured_top,
                    "current_top": current_top,
                    "latency_delta_ms": latency_ms - captured_latency,
                }
            )
        except Exception as exc:  # replay should report row-level failures
            errored += 1
            results.append({"id": row.get("id"), "query": query_text, "error": str(exc)})
    replayed = [item for item in results if "error" not in item]
    mean_jaccard = sum(float(item["jaccard"]) for item in replayed) / len(replayed) if replayed else 0.0
    top1_rate = sum(1 for item in replayed if item.get("top1_match")) / len(replayed) if replayed else 0.0
    mean_latency_delta = sum(int(item["latency_delta_ms"]) for item in replayed) / len(replayed) if replayed else 0.0
    return {
        "schema_version": 1,
        "summary": {
            "rows_total": len(baseline),
            "rows_replayed": len(replayed),
            "rows_skipped": skipped,
            "rows_errored": errored,
            "mean_jaccard": round(mean_jaccard, 4),
            "top1_stability_rate": round(top1_rate, 4),
            "mean_latency_delta_ms": round(mean_latency_delta, 1),
        },
        "results": results,
    }


def render_report(root: Path, *, agent: str | None = None, private_root: str | Path | None = None) -> str:
    _, priv_rel = _resolve_agent_context(root, agent=agent, private_root=private_root)
    eval_dir = priv_rel / "retrieval-eval"
    miss_log = eval_dir / "missed-retrievals.jsonl"
    skip_log = eval_dir / "skipped-candidates.jsonl"
    baseline_dir = eval_dir / "baselines"
    replay_dir = eval_dir / "replay-reports"
    misses = read_jsonl(root / miss_log)
    skips = read_jsonl(root / skip_log)
    active_misses = [item for item in misses if item.get("status", "active") != "resolved"]
    skipped_by_path: dict[str, int] = {}
    for item in skips:
        path = str(item.get("candidate_path", ""))
        if path:
            skipped_by_path[path] = skipped_by_path.get(path, 0) + 1
    lines = [
        "# RETRIEVAL_EVAL report",
        "",
        "Nothing changed. This is a measurement layer before any semantic/vector index decision.",
        "",
        "## Summary",
        markdown_table(
            ["metric", "count"],
            [
                ["missed_retrieval_records", len(misses)],
                ["active_missed_retrievals", len(active_misses)],
                ["skipped_candidate_records", len(skips)],
                ["baseline_files", len(list((root / baseline_dir).glob("*.jsonl"))) if (root / baseline_dir).exists() else 0],
                ["replay_reports", len(list((root / replay_dir).glob("*.json"))) if (root / replay_dir).exists() else 0],
                ["search_files", len(candidate_files(root, agent=agent, private_root=private_root))],
            ],
        ),
        "",
        "## Active Misses",
        markdown_table(
            ["id", "query", "expected_path", "reason", "status"],
            (
                [
                    item.get("id", ""),
                    item.get("query", ""),
                    item.get("expected_path", ""),
                    item.get("reason", ""),
                    item.get("status", "active"),
                ]
                for item in active_misses
            ),
        ) if active_misses else "_No active missed retrievals recorded._",
        "",
        "## Frequently Skipped Candidates",
        markdown_table(
            ["candidate_path", "skipped_count"],
            sorted(skipped_by_path.items(), key=lambda item: (-item[1], item[0])),
        ) if skipped_by_path else "_No skipped candidates recorded._",
        "",
        approval_packet(
            "RETRIEVAL_EVAL",
            [*_search_roots(priv_rel), str(miss_log), str(skip_log)],
            files_to_write=[str(miss_log), str(skip_log)],
            risks=[
                "keyword candidates can miss semantic matches",
                "false positives must be recorded as skipped rather than hidden",
                "semantic index remains deferred until missed retrieval evidence exists",
            ],
            verification=[
                "python3 12-shared/scripts/retrieval_eval.py report",
                "python3 12-shared/scripts/retrieval_eval.py export-baseline --queries-file /path/to/queries.txt",
                f"python3 12-shared/scripts/retrieval_eval.py replay --against {eval_dir.as_posix()}/baselines/example.jsonl",
                "python3 12-shared/scripts/retrieval_eval.py query --query \"commit staging leak\"",
                "run your local release gate after reviewing findings",
            ],
        ),
    ]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Read-only retrieval evaluation before semantic index activation")
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--agent", "--agent-id", dest="agent", default=None)
    ap.add_argument("--private-root", default=None)
    sub = ap.add_subparsers(dest="mode", required=True)
    q = sub.add_parser("query", help="Show candidate memory hits for a query")
    q.add_argument("--query", required=True)
    q.add_argument("--limit", type=int, default=8)
    q.add_argument("--json", action="store_true")
    sub.add_parser("report", help="Show Phase 4 retrieval evaluation report")
    export = sub.add_parser("export-baseline", help="Dry-run or write a retrieval baseline from a query file")
    export.add_argument("--queries-file", required=True)
    export.add_argument("--output", default="")
    export.add_argument("--limit", type=int, default=8)
    export.add_argument("--apply", action="store_true")
    replay = sub.add_parser("replay", help="Replay current retrieval against a baseline")
    replay.add_argument("--against", required=True)
    replay.add_argument("--output", default="")
    replay.add_argument("--json", action="store_true")
    replay.add_argument("--apply", action="store_true")
    miss = sub.add_parser("record-miss", help="Dry-run or append a missed retrieval case")
    miss.add_argument("--query", required=True)
    miss.add_argument("--expected-path", required=True)
    miss.add_argument("--reason", required=True)
    miss.add_argument("--status", default="active", choices=["active", "resolved"])
    miss.add_argument("--apply", action="store_true")
    skip = sub.add_parser("record-skip", help="Dry-run or append a skipped candidate case")
    skip.add_argument("--query", required=True)
    skip.add_argument("--candidate-path", required=True)
    skip.add_argument("--reason", required=True)
    skip.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    root = Path(args.vault).expanduser().resolve()
    try:
        _, priv_rel = _resolve_agent_context(root, agent=args.agent, private_root=args.private_root)
        eval_dir = priv_rel / "retrieval-eval"
        allowed_outputs = [(root / priv_rel).resolve(), (root / "output" / "memory-operator").resolve()]
        if args.mode == "query":
            candidates = query(root, args.query, args.limit, agent=args.agent, private_root=args.private_root)
            if args.json:
                print(json.dumps({"mode": "dry-run", "query": args.query, "candidates": [asdict(item) for item in candidates]}, ensure_ascii=False, indent=2))
            else:
                print("# RETRIEVAL_EVAL query")
                print("")
                print("Nothing changed. Candidate lessons/context are advisory only.")
                print("")
                print(f"query: `{args.query}`")
                print("")
                print(render_candidates(candidates))
            return
        if args.mode == "report":
            print(render_report(root, agent=args.agent, private_root=args.private_root))
            return
        if args.mode == "export-baseline":
            rows = baseline_rows(root, read_queries(Path(args.queries_file)), args.limit, agent=args.agent, private_root=args.private_root)
            out_rel = Path(args.output).expanduser() if args.output else (eval_dir / "baselines" / "baseline.jsonl")
            out_path = out_rel if out_rel.is_absolute() else (root / out_rel)
            _validate_write_target(out_path, root, allowed_roots=allowed_outputs)
            raise SystemExit(write_jsonl(out_path, rows, args.apply, root=root, allowed_roots=allowed_outputs))
        if args.mode == "replay":
            if args.apply and not approval_present():
                print("ERROR: apply mode requires MEMORY_OPERATOR_APPROVED=1", file=sys.stderr)
                raise SystemExit(1)
            against = Path(args.against)
            baseline_path = against if against.is_absolute() else (root / against)
            out_rel = Path(args.output).expanduser() if args.output else (eval_dir / "replay-reports" / "replay-report.json")
            target = out_rel if out_rel.is_absolute() else (root / out_rel)
            _validate_write_target(target, root, allowed_roots=allowed_outputs)
            report = replay_rows(root, load_baseline(baseline_path), agent=args.agent, private_root=args.private_root)
            if args.apply:
                _validate_write_target(target, root, allowed_roots=allowed_outputs)
                _atomic_write_text(target, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            if args.json or not args.apply:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            if not args.apply:
                print("\nDry-run only. Add --apply with MEMORY_OPERATOR_APPROVED=1 to write the replay report.")
                return
            print(f"wrote: {target}")
            return
        if args.mode == "record-miss":
            raise SystemExit(
                append_event(
                    root,
                    eval_dir / "missed-retrievals.jsonl",
                    {
                        "kind": "missed-retrieval",
                        "query": args.query,
                        "expected_path": args.expected_path,
                        "reason": args.reason,
                        "status": args.status,
                    },
                    args.apply,
                )
            )
        if args.mode == "record-skip":
            raise SystemExit(
                append_event(
                    root,
                    eval_dir / "skipped-candidates.jsonl",
                    {
                        "kind": "skipped-candidate",
                        "query": args.query,
                        "candidate_path": args.candidate_path,
                        "reason": args.reason,
                    },
                    args.apply,
                )
            )
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
