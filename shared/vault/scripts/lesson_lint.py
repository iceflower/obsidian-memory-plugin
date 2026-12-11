#!/usr/bin/env python3
"""Dry-run lint for private agent operational lessons."""
from __future__ import annotations

import argparse
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from _operator_utils import FRONTMATTER_RE, approval_packet, markdown_table, rel, resolve_private_root, vault_root

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover
    yaml = None


LESSON_TYPES = {"case", "pattern", "principle"}
STATUSES = {"draft", "active", "weakened", "deprecated"}
REQUIRED_FIELDS = {
    "id",
    "type",
    "status",
    "created",
    "updated",
    "source",
    "confidence_1_5",
    "impact_1_5",
    "confirmed_count",
    "contradicted_count",
    "anchors",
    "summary",
    "rule",
    "evidence",
}
REQUIRED_ANCHORS = {
    "domain",
    "situation",
    "trigger",
    "stakes",
    "actors",
    "environment",
    "circumstances",
    "purpose",
    "method",
}


@dataclass
class Finding:
    severity: str
    file: str
    issue: str
    suggested_fix: str


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""


def _split_flow_items(inner: str) -> list[str]:
    items: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    escaped = False
    for ch in inner:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if quote and ch == "\\":
            buf.append(ch)
            escaped = True
            continue
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in {'"', "'"}:
            quote = ch
            buf.append(ch)
        elif ch == ",":
            items.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def parse_scalar(value: str) -> Any:
    value = value.strip()
    if value in {"", "null", "None", "~"}:
        return ""
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [parse_scalar(item) for item in _split_flow_items(inner)]
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    try:
        return int(value)
    except ValueError:
        return value


def _split_yaml_kv(text: str) -> tuple[str, str] | None:
    quote: str | None = None
    escaped = False
    for idx, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if quote == '"' and ch == "\\":
            escaped = True
            continue
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in {'"', "'"}:
            quote = ch
        elif ch == ":":
            rest = text[idx + 1 :]
            if not rest or rest[0] in {" ", "\t"}:
                return text[:idx].strip(), rest.strip()
            return None
    return None


def parse_simple_mapping(lines: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    i = 0
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("- "):
            i += 1
            continue
        kv = _split_yaml_kv(stripped)
        if kv is None:
            i += 1
            continue
        key, value = kv
        key = key.strip().strip('"').strip("'")
        if value:
            out[key] = parse_scalar(value)
            i += 1
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        sub: list[str] = []
        i += 1
        while i < len(lines):
            nxt = lines[i]
            if not nxt.strip():
                i += 1
                continue
            nxt_indent = len(nxt) - len(nxt.lstrip(" "))
            if nxt_indent <= indent:
                break
            sub.append(nxt)
            i += 1
        if not sub:
            out[key] = ""
        elif sub[0].lstrip().startswith("- "):
            out[key] = parse_simple_list(sub)
        else:
            out[key] = parse_simple_mapping(sub)
    return out


def parse_simple_list(lines: list[str]) -> list[Any]:
    items: list[Any] = []
    current: dict[str, Any] | None = None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("- "):
            if current is not None:
                items.append(current)
                current = None
            rest = stripped[2:].strip()
            kv = _split_yaml_kv(rest)
            if kv is not None:
                key, value = kv
                current = {key.strip(): parse_scalar(value)}
            else:
                items.append(parse_scalar(rest))
            continue
        if current is not None:
            kv = _split_yaml_kv(stripped)
            if kv is not None:
                key, value = kv
                current[key.strip()] = parse_scalar(value)
    if current is not None:
        items.append(current)
    return items


def parse_simple_yaml(raw: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    lines = raw.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.startswith(" "):
            i += 1
            continue
        if ":" not in line:
            i += 1
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if value:
            out[key] = parse_scalar(value)
            i += 1
            continue

        block: list[str] = []
        i += 1
        while i < len(lines) and (lines[i].startswith("  ") or not lines[i].strip()):
            if lines[i].strip():
                block.append(lines[i])
            i += 1
        if not block:
            out[key] = ""
        elif block[0].lstrip().startswith("- "):
            out[key] = parse_simple_list(block)
        else:
            out[key] = parse_simple_mapping(block)
    return out


def parse_frontmatter(text: str) -> dict[str, Any]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}
    raw = match.group(1)
    if yaml is not None:
        try:
            loaded = yaml.safe_load(raw) or {}
        except yaml.YAMLError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return parse_simple_yaml(raw)


def lessons_dir(root: Path, agent: str) -> Path:
    return resolve_private_root(root, agent) / "lessons"


def lesson_files(root: Path, agent: str = "agent") -> list[Path]:
    base = lessons_dir(root, agent)
    if not base.exists() or base.is_symlink():
        return []
    base_res = base.resolve()
    out: list[Path] = []
    for path in sorted(base.rglob("*.md")):
        if path.is_symlink() or path.name.lower() == "readme.md":
            continue
        cur = base
        symlinked = False
        for part in path.relative_to(base).parts:
            cur = cur / part
            if cur.is_symlink():
                symlinked = True
                break
        if symlinked:
            continue
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if (resolved == base_res or base_res in resolved.parents) and resolved.is_file():
            out.append(path)
    return out


def is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) == 0
    return False


def as_int(value: Any) -> int | None:
    if isinstance(value, (bool, float)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def validate_lesson(path: Path, root: Path) -> list[Finding]:
    path_rel = rel(path, root)
    fm = parse_frontmatter(read_text(path))
    findings: list[Finding] = []
    if not fm:
        return [Finding("blocker", path_rel, "missing or invalid YAML frontmatter", "add the required lesson schema frontmatter")]

    missing = sorted(field for field in REQUIRED_FIELDS if field not in fm)
    if missing:
        findings.append(Finding("blocker", path_rel, f"missing required fields: {', '.join(missing)}", "fill all required lesson fields before activation or promotion"))
    for field in ("id", "type", "status", "created", "updated"):
        if field in fm and is_blank(fm.get(field)):
            findings.append(Finding("blocker", path_rel, f"{field} must not be empty", "fill a non-empty value for every required lesson field"))

    lesson_id = str(fm.get("id") or "").strip()
    if lesson_id and not re.fullmatch(r"(case|pattern|principle)-[a-z0-9][a-z0-9-]*", lesson_id):
        findings.append(Finding("warn", path_rel, f"id has non-standard format: {lesson_id}", "use case-*, pattern-*, or principle-* slug identifiers"))
    if lesson_id and path.stem != lesson_id:
        findings.append(Finding("warn", path_rel, f"filename does not match id: {lesson_id}", "rename file or update id so stable references are unambiguous"))

    lesson_type = str(fm.get("type") or "").strip()
    if lesson_type and lesson_type not in LESSON_TYPES:
        findings.append(Finding("blocker", path_rel, f"invalid type: {lesson_type}", f"use one of: {', '.join(sorted(LESSON_TYPES))}"))
    status = str(fm.get("status") or "").strip()
    if status and status not in STATUSES:
        findings.append(Finding("blocker", path_rel, f"invalid status: {status}", f"use one of: {', '.join(sorted(STATUSES))}"))

    for field in ("confidence_1_5", "impact_1_5"):
        value = as_int(fm.get(field))
        if value is None or value < 1 or value > 5:
            findings.append(Finding("blocker", path_rel, f"{field} must be integer 1..5", "set a calibrated 1..5 score"))
    for field in ("confirmed_count", "contradicted_count"):
        value = as_int(fm.get(field))
        if value is None or value < 0:
            findings.append(Finding("blocker", path_rel, f"{field} must be a non-negative integer", "set 0 or a positive count"))
    for field in ("source", "summary", "rule", "evidence"):
        if field in fm and is_blank(fm.get(field)):
            findings.append(Finding("blocker", path_rel, f"{field} must not be empty", "record the source/evidence before trusting this lesson"))

    anchors = fm.get("anchors")
    if not isinstance(anchors, dict):
        findings.append(Finding("blocker", path_rel, "anchors must be a mapping", "add the required context anchors under anchors:"))
    else:
        missing_anchors = sorted(anchor for anchor in REQUIRED_ANCHORS if is_blank(anchors.get(anchor)))
        if missing_anchors:
            findings.append(Finding("blocker", path_rel, f"anchors missing values: {', '.join(missing_anchors)}", "fill every required context anchor"))

    contradictions = fm.get("contradictions", [])
    if contradictions is None:
        contradictions = []
    if not isinstance(contradictions, list):
        findings.append(Finding("blocker", path_rel, "contradictions must be a list", "use contradictions: [] or a list of records"))

    raw_hr = fm.get("human_reviewed", False)
    if isinstance(raw_hr, bool):
        human_reviewed = raw_hr
    elif isinstance(raw_hr, str) and raw_hr.strip().lower() in {"true", "false"}:
        human_reviewed = raw_hr.strip().lower() == "true"
    else:
        human_reviewed = False
        findings.append(Finding("blocker", path_rel, "human_reviewed must be a boolean", "set human_reviewed: true or false"))
    if lesson_type == "pattern" and status in {"active", "weakened", "deprecated"}:
        if len(as_list(fm.get("source_cases"))) < 2:
            findings.append(Finding("blocker", path_rel, "active pattern needs at least 2 source_cases", "keep as draft or link 2+ reviewed cases"))
        if not human_reviewed:
            findings.append(Finding("blocker", path_rel, "active pattern needs human_reviewed: true", "promote only after explicit human review"))
    if lesson_type == "principle" and status in {"active", "weakened", "deprecated"}:
        source_patterns = as_list(fm.get("source_patterns"))
        domains = as_list((anchors or {}).get("domain")) if isinstance(anchors, dict) else []
        if len(source_patterns) < 2 and len(domains) < 2:
            findings.append(Finding("blocker", path_rel, "active principle needs 2+ source_patterns or 2+ domains", "keep as draft until cross-pattern or cross-domain evidence exists"))
        if not human_reviewed:
            findings.append(Finding("blocker", path_rel, "active principle needs human_reviewed: true", "promote only after explicit human review"))
    return findings


def lint(root: Path, agent: str | None = None) -> list[Finding]:
    resolved_agent = agent if agent is not None else (os.environ.get("OBSIDIAN_AGENT_ID") or "agent")
    findings: list[Finding] = []
    try:
        base = lessons_dir(root, resolved_agent)
    except ValueError as exc:
        return [Finding("blocker", str(resolved_agent or "(empty agent)"), str(exc), "pass a valid agent id or private root")]
    readme = base / "README.md"
    if not base.exists():
        return [Finding("warn", rel(base, root), "lessons directory is missing", f"create {rel(readme, root)} before adding operational lessons")]
    if not readme.exists():
        findings.append(Finding("warn", rel(readme, root), "lessons README is missing", "document the operational lessons schema and rollback policy"))
    for path in lesson_files(root, resolved_agent):
        findings.extend(validate_lesson(path, root))
    return findings


def render_markdown(findings: list[Finding], agent: str, root: Path | None = None) -> str:
    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding.severity] = counts.get(finding.severity, 0) + 1
    try:
        scope = rel(lessons_dir(root, agent), root) if root is not None else f"12-{agent}/lessons"
    except ValueError:
        scope = f"12-{agent}/lessons"
    return "\n".join(
        [
            "# LESSON_LINT dry-run",
            "",
            f"아무것도 변경하지 않음. private operational lessons 레이어만 점검: `{scope}`.",
            "",
            "## Summary",
            markdown_table(["severity", "count"], ([key, counts[key]] for key in ("blocker", "warn", "info") if key in counts)) if counts else "_No findings._",
            "",
            "## Findings",
            markdown_table(["severity", "file", "issue", "suggested_fix"], ([f.severity, f.file, f.issue, f.suggested_fix] for f in findings)) if findings else "_No findings._",
            "",
            approval_packet(
                "LESSON_LINT",
                [f"{scope}/"],
                files_to_write=[],
                risks=["invalid lessons can cause future false activation if promoted without review"],
                verification=["python3 12-shared/scripts/lesson_lint.py", "git status --short"],
            ),
        ]
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Dry-run lint for private agent operational lessons")
    ap.add_argument("--vault", "--root", dest="vault", default=str(vault_root()))
    ap.add_argument("--agent", default=os.environ.get("OBSIDIAN_AGENT_ID") or "agent")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    root = Path(args.vault).resolve()
    findings = lint(root, args.agent)
    if args.json:
        print(json.dumps({"mode": "dry-run", "agent": args.agent, "findings": [asdict(item) for item in findings]}, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(findings, args.agent, root=root))
    raise SystemExit(1 if any(item.severity == "blocker" for item in findings) else 0)


if __name__ == "__main__":
    main()
