#!/usr/bin/env python3
"""Shared helpers for Codex memory-operator dry-run scripts."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import time
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Iterable

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]


WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\]|#\\]+)(?:#[^\]|\\]+)?(?:\\?\|[^\]]+)?\]\]")
FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(|.*?\r?\n)---(?=[ \t]*(?:\r?\n|\Z))", re.DOTALL)
CANONICAL_TOP_DIRS = {"12-shared", "wiki", "raw-sources", "templates"}


def default_runtime_root(vault: Path) -> Path:
    override = os.environ.get("OBSIDIAN_MEMORY_RUNTIME_ROOT", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    vault_key = hashlib.sha256(str(vault.expanduser().resolve()).encode("utf-8")).hexdigest()[:16]
    return Path.home() / ".obsidian-memory" / "runtime" / vault_key


@contextlib.contextmanager
def runtime_file_lock(
    vault: Path,
    target: Path,
    *,
    runtime_root: Path | None = None,
    timeout: float = 10.0,
):
    """Acquire an inter-process lock in runtime_root/locks (outside the vault)."""
    rt_root = runtime_root.expanduser().resolve() if runtime_root is not None else default_runtime_root(vault)
    locks_dir = rt_root / "locks"
    locks_dir.mkdir(parents=True, exist_ok=True)
    target_key_path = target.resolve() if target.exists() else target.expanduser().resolve()
    key = hashlib.sha256(str(target_key_path).encode("utf-8")).hexdigest()[:12]
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", target.stem).strip("-.") or "file"
    lock_path = locks_dir / f"{stem}-{key}.lock"
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    deadline = time.monotonic() + max(0.1, timeout)
    fd: int | None = None
    used_excl = False
    try:
        if fcntl is not None:
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | o_nofollow, 0o600)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in {errno.EACCES, errno.EAGAIN} or time.monotonic() >= deadline:
                        raise TimeoutError(f"timed out acquiring lock: {lock_path}") from exc
                    time.sleep(0.01)
        else:
            while True:
                try:
                    fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | o_nofollow, 0o600)
                    os.write(fd, f"{os.getpid()}\n".encode("ascii"))
                    used_excl = True
                    break
                except FileExistsError:
                    try:
                        pid = int(lock_path.read_text(encoding="ascii").strip())
                        os.kill(pid, 0)
                    except (OSError, ValueError):
                        lock_path.unlink(missing_ok=True)
                        continue
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"timed out acquiring lock: {lock_path}")
                    time.sleep(0.01)
        yield
    finally:
        if fd is not None:
            if fcntl is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            os.close(fd)
        if used_excl:
            lock_path.unlink(missing_ok=True)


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


_INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_QUOTE_PREFIX_RE = re.compile(r"^\s*(?:>\s*)*")
_FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")


def blank_inline_code(line: str) -> str:
    """Replace inline code spans with equal-length spaces (keeps columns)."""
    return _INLINE_CODE_RE.sub(lambda m: " " * len(m.group(0)), line)


def strip_markdown_code(text: str) -> str:
    """Strip CommonMark fenced code blocks and inline code spans line-by-line."""
    kept: list[str] = []
    fence = ""
    fence_len = 0
    for line in text.splitlines():
        stripped = _QUOTE_PREFIX_RE.sub("", line).lstrip()
        fm = _FENCE_OPEN_RE.match(stripped)
        if fm:
            marker, info = fm.group(1), fm.group(2)
            if not fence:
                if marker[0] == "`" and "`" in info:
                    pass
                else:
                    fence, fence_len = marker[0], len(marker)
                    continue
            elif marker[0] == fence and len(marker) >= fence_len and info.strip() == "":
                fence, fence_len = "", 0
                continue
        if fence:
            continue
        kept.append(blank_inline_code(line))
    return "\n".join(kept)


def strip_frontmatter(text: str) -> str:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return text
    return re.sub(r"^[ \t]*\r?\n", "", text[match.end() :], count=1)


# --- Drawer / wing topic binding -------------------------------------------------
# A drawer holds exactly one topic: it is bound to at most one wing, and every item it
# asserts must mention one of its topic keywords (the wing's `topic_keywords`, or the
# drawer's own list when it has no wing). These helpers are shared by wiki_promote
# (proposal-time enforcement), memory_consolidate (drawer -> wing compile) and wiki_lint.

MIN_TOPIC_KEYWORD_CHARS = 2
# `## ` sections of a drawer whose items are knowledge and must stay on the drawer topic.
# Metadata sections (Session Context, Artifacts) and verbatim logs are not checked.
DRAWER_TOPIC_SECTIONS = frozenset({
    "what was done",
    "decisions made",
    "decisions",
    "discoveries & insights",
    "discoveries",
    "user feedback",
    "follow-up tasks",
    "lesson candidates",
    "lessons",
    "corrections",
    "source evidence",
})
_EVIDENCE_PREFIX_RE = re.compile(r"^`[^`]*`\s*\(line\s+\d+\)\s*:\s*")
_ITEM_MARKER_RE = re.compile(r"^\s*(?:>\s*)*(?:[-*+]\s+)?")
_EMPTY_LABEL_RE = re.compile(r"^\**[^:*]{1,60}:\**\s*$")  # template placeholders such as "Related raw source:"


def frontmatter_list(text: str, key: str) -> list[str]:
    """Read a YAML string list from frontmatter.

    Accepts an inline list (`key: [a, "b"]`), a block list (`key:` + `  - a` lines) or a
    comma-separated scalar (`key: a, b`). Quotes and blank entries are dropped.
    """
    match = FRONTMATTER_RE.match(text or "")
    if not match:
        return []
    lines = match.group(1).splitlines()
    key_re = re.compile(rf"^{re.escape(key)}:[ \t]*(.*?)[ \t]*$")
    for index, line in enumerate(lines):
        found = key_re.match(line)
        if not found:
            continue
        raw = found.group(1)
        items: list[str] = []
        if raw.startswith("["):
            try:
                loaded = json.loads(raw)
            except json.JSONDecodeError:
                loaded = None
            items = [str(item) for item in loaded] if isinstance(loaded, list) else raw.strip("[]").split(",")
        elif raw:
            items = raw.split(",")
        else:
            for follow in lines[index + 1 :]:
                item = re.match(r"^[ \t]*-[ \t]+(.*?)[ \t]*$", follow)
                if not item:
                    break
                items.append(item.group(1))
        cleaned = (str(item).strip().strip('"').strip("'").strip() for item in items)
        return [item for item in cleaned if item]
    return []


def topic_match_text(text: str) -> str:
    """Normalize text for keyword matching (NFC, casefold, collapsed whitespace)."""
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def matched_topic_keywords(text: str, keywords: Iterable[str]) -> list[str]:
    """Keywords that occur in `text` (case-insensitive substring match)."""
    hay = topic_match_text(text)
    return [keyword for keyword in keywords if (needle := topic_match_text(keyword)) and needle in hay]


def invalid_topic_keywords(keywords: Iterable[str]) -> list[str]:
    return [keyword for keyword in keywords if len(topic_match_text(keyword)) < MIN_TOPIC_KEYWORD_CHARS]


def link_stem(value: str) -> str:
    """Casefolded page stem from `wiki/wings/x.md`, `x`, `x.md` or `[[x]]` / `[[x|alias]]`."""
    raw = str(value or "").strip().strip('"').strip("'").strip()
    if raw.startswith("[[") and raw.endswith("]]"):
        raw = raw[2:-2].split("|", 1)[0]
    name = PurePosixPath(raw).name if raw else ""
    if name.casefold().endswith(".md"):
        name = name[:-3]
    return name.strip().casefold()


wing_stem = link_stem


def retired_drawer_stems(drawer_texts: dict[str, str]) -> set[str]:
    """Casefolded stems of drawers that have a successor.

    A locked drawer is never rewritten; when it is split or replaced, the successor drawer
    declares `supersedes: ["[[old-drawer]]"]` (a drawer may also carry `superseded_by`).
    Retired drawers stay as history: they are exempt from topic-binding checks and must not
    be reused or newly linked.
    """
    retired: set[str] = set()
    for stem, text in drawer_texts.items():
        retired.update(link_stem(item) for item in frontmatter_list(text, "supersedes"))
        if frontmatter_list(text, "superseded_by"):
            retired.add(stem.casefold())
    retired.discard("")
    return retired


def drawer_bound_wings(text: str) -> set[str]:
    """Casefolded wing stems a drawer declares through `wing_target` and `wings_updated`."""
    match = FRONTMATTER_RE.match(text or "")
    if not match:
        return set()
    stems = {wing_stem(item) for item in frontmatter_list(text, "wings_updated")}
    target = re.search(r"(?m)^wing_target:[ \t]*(.*?)[ \t]*$", match.group(1))
    if target:
        stems.add(wing_stem(target.group(1)))
    return {stem for stem in stems if stem}


def drawer_topic_items(text: str, sections: Iterable[str] = DRAWER_TOPIC_SECTIONS) -> list[tuple[int, str]]:
    """(1-based line, text) of each knowledge item under the given `## ` drawer sections.

    An item is a top-level bullet (with its nested/continuation lines) or a paragraph.
    Template placeholders (`-`, `(none)`) and HTML comments are skipped. In
    `## Source Evidence`, the `` `path` (line N): `` prefix is dropped so a keyword that
    only appears in a file path does not count.
    """
    wanted = {section.casefold() for section in sections}
    match = FRONTMATTER_RE.match(text or "")
    skip = text[: match.end()].count("\n") + 1 if match else 0
    items: list[list] = []
    current: list | None = None
    section = ""
    for number, raw in enumerate((text or "").splitlines(), 1):
        if number <= skip:
            continue
        line = raw.rstrip()
        stripped = line.strip()
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            current = None
            level = len(heading.group(1))
            if level == 2:
                section = heading.group(2).strip().casefold()
            elif level == 1:
                section = ""
            continue
        if not stripped:
            current = None
            continue
        if section not in wanted or stripped in {"-", "*", "(none)", "- (none)"} or stripped.startswith("<!--"):
            continue
        content = _ITEM_MARKER_RE.sub("", line, count=1).strip()
        if section == "source evidence":
            content = _EVIDENCE_PREFIX_RE.sub("", content, count=1)
        if not content or _EMPTY_LABEL_RE.match(content):
            continue
        if current is None or re.match(r"^[-*+]\s+", line):
            current = [number, content]
            items.append(current)
        else:
            current[1] = f"{current[1]} {content}"
    return [(number, content) for number, content in items]


def off_topic_drawer_items(text: str, keywords: Iterable[str]) -> list[tuple[int, str]]:
    """Drawer knowledge items that mention none of `keywords`."""
    keyword_list = list(keywords)
    return [(number, content) for number, content in drawer_topic_items(text) if not matched_topic_keywords(content, keyword_list)]


def load_json(path: Path) -> dict:
    raw = read_text(path).strip()
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


_CANONICAL_TOP_CASEFOLD = {d.casefold() for d in CANONICAL_TOP_DIRS}


def validate_agent_id(agent_id: str | None) -> str:
    aid = (agent_id or "").strip()
    if (
        not aid
        or "/" in aid
        or "\\" in aid
        or aid in {".", ".."}
        or aid.casefold() == "shared"
        or not re.fullmatch(r"[A-Za-z0-9._-]+", aid)
    ):
        raise ValueError("agent_id or private_root must be a simple identifier (and not 'shared')")
    return aid


def _safe_private_rel(private_rel: str) -> str:
    raw = str(private_rel or "").strip()
    if "\\" in raw:
        raise ValueError(f"unsafe private_root path: {private_rel!r}")
    pure = PurePosixPath(raw)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise ValueError(f"unsafe private_root path: {private_rel!r}")
    norm = pure.as_posix().rstrip("/")
    if not norm or norm == "." or pure.parts[0].casefold() in _CANONICAL_TOP_CASEFOLD:
        raise ValueError(f"private_root cannot point inside canonical folder: {private_rel!r}")
    return norm


def resolve_private_root(vault_root: Path, agent_id: str | None = None, private_root: str | None = None) -> Path:
    root = vault_root.expanduser().resolve()
    explicit_aid = (agent_id or "").strip()
    env_agent = os.environ.get("OBSIDIAN_AGENT_ID", "").strip()
    aid = explicit_aid or env_agent
    if aid:
        aid = validate_agent_id(aid)
    chosen: str | None = None
    if private_root is not None and private_root.strip():
        chosen = _safe_private_rel(private_root)
    else:
        env_priv = os.environ.get("OBSIDIAN_PRIVATE_ROOT", "").strip()
        if env_priv and (not explicit_aid or (env_agent and env_agent == explicit_aid)):
            chosen = _safe_private_rel(env_priv)
        elif aid:
            routing = load_json(root / "12-shared/memory_routing.json")
            agents = routing.get("agents") if isinstance(routing, dict) else None
            info = agents.get(aid) if isinstance(agents, dict) else None
            raw = str(info.get("vault_private_root") or "").strip() if isinstance(info, dict) else ""
            chosen = _safe_private_rel(raw) if raw else None
    if chosen is None:
        aid = validate_agent_id(aid)
        chosen = _safe_private_rel(f"12-{aid}")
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
