"""
Obsidian vault -> graphify knowledge graph with Beads-inspired metadata.

Corpus: wiki/ + raw-sources/ (markdown only; PDFs/audio deferred).
Output: graphify-out/GRAPH_REPORT.md + graph.json + wikilink suggestions.

Environment overrides for tests:
    GRAPHIFY_VAULT=C:/path/to/vault
    GRAPHIFY_OUT=C:/path/to/output
    GRAPHIFY_REVIEW_STATE=C:/path/to/review-state.jsonl

Run:
    python extract_vault.py
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from _graph_utils import (
    build_graph,
    connected_communities,
    generate_report,
    god_nodes,
    node_link_data,
    score_communities,
    strip_code,
    suggest_questions,
    surprising_connections,
    validate_extraction,
)

GRAPH_DIR = Path(__file__).resolve().parent
VAULT = Path(os.environ.get("GRAPHIFY_VAULT", GRAPH_DIR.parent.parent)).resolve()
CORPUS_ROOTS = [
    VAULT / "wiki",
    VAULT / "raw-sources",
]
SKIP_FILES = {"CLAUDE.md", "AGENTS.md", "index.md", "log.md"}
OUT = Path(os.environ.get("GRAPHIFY_OUT", GRAPH_DIR / "graphify-out")).resolve()
OUT.mkdir(parents=True, exist_ok=True)
REVIEW_STATE = Path(os.environ.get("GRAPHIFY_REVIEW_STATE", GRAPH_DIR / "review-state.jsonl")).resolve()

WIKILINK_RE = re.compile(r"\[\[([^\]\|#\\]+)(?:#[^\]\|\\]+)?(?:\\?\|[^\]]+)?\]\]")
H1_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
TAG_RE = re.compile(r"(?:^|\s)#([^\W\d_][\w/-]+)", re.IGNORECASE)
FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(|.*?\r?\n)---(?=[ \t]*(?:\r?\n|\Z))", re.DOTALL)
EVIDENCE_LINK_RE = re.compile(r"(?:←\s*)?\[\[([^\]\|#\\]+)(?:#[^\]\|\\]+)?(?:\\?\|[^\]]+)?\]\]")

FOLDER_TYPE = {
    "entities": "document",
    "domains": "document",
    "concepts": "document",
    "summaries": "document",
    "synthesis": "document",
    "drawers": "document",
    "wings": "document",
    "books": "paper",
    "articles": "paper",
    "converted": "document",
    "pdfs": "paper",
}

WIKI_NODE_TYPES = {
    "entities": "entity",
    "domains": "domain",
    "concepts": "concept",
    "summaries": "summary",
    "synthesis": "synthesis",
    "drawers": "drawer",
    "wings": "wing",
}


def stable_id(prefix: str, *parts: object, length: int = 10) -> str:
    payload = "\u241f".join(str(p) for p in parts)
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:length]
    return f"{prefix}-{digest}"


def slugify(name: str) -> str:
    return re.sub(r"[\W_]+", "-", name.lower()).strip("-")


def _is_safe_vault_md(path: Path, root: Path, vault_resolved: Path) -> bool:
    if path.is_symlink():
        return False
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        return False
    cur = root
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    resolved = path.resolve()
    if resolved != vault_resolved and vault_resolved not in resolved.parents:
        return False
    try:
        vrel = resolved.relative_to(vault_resolved).parts
    except ValueError:
        return False
    if len(vrel) >= 2 and vrel[0] == "raw-sources" and vrel[1] == "quarantine":
        return False
    return True


def collect_md(roots: list[Path]) -> list[Path]:
    files = []
    vault_res = VAULT.resolve()
    for root in roots:
        if not root.exists() or root.is_symlink():
            continue
        for f in sorted(root.rglob("*.md")):
            if f.name in SKIP_FILES:
                continue
            if not _is_safe_vault_md(f, root, vault_res):
                continue
            files.append(f)
    return files


def label_of(f: Path, text: str, fm: dict[str, str] | None = None) -> str:
    if fm and fm.get("title"):
        return fm["title"].strip()
    fm_match = FRONTMATTER_RE.match(text)
    body = text[fm_match.end():] if fm_match else text
    m = H1_RE.search(strip_code(body))
    return m.group(1).strip() if m else f.stem


EMPTY_YAML_SCALARS = {"[]", "null", "~", "none"}


def parse_frontmatter(text: str) -> dict[str, str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}
    values: dict[str, str] = {}
    for raw_line in match.group(1).splitlines():
        if ":" not in raw_line or raw_line.startswith((" ", "\t", "-")):
            continue
        key, value = raw_line.split(":", 1)
        cleaned = value.strip().strip('"').strip("'")
        if cleaned.lower() in EMPTY_YAML_SCALARS:
            cleaned = ""
        values[key.strip()] = cleaned
    return values


def rel(f: Path) -> str:
    try:
        return str(f.relative_to(VAULT)).replace("\\", "/")
    except ValueError:
        return f.name


def node_type_of(f: Path | None, folder: str) -> str:
    if folder == "__missing__":
        return "missing"
    if f is None:
        return "wiki"
    path = rel(f)
    if path.startswith("raw-sources/"):
        return "raw_source"
    if path.startswith("wiki/"):
        return WIKI_NODE_TYPES.get(folder, "wiki")
    return "document"


def load_review_state(path: Path) -> dict[str, dict]:
    state: dict[str, dict] = {}
    if not path.exists():
        return state
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            print(f"warning: ignored invalid review-state line {line_no}: {stripped[:80]}")
            continue
        record_id = record.get("id") or record.get("action_id") or record.get("edge_id")
        if record_id:
            state[str(record_id)] = record
    return state


def status_for(review_state: dict[str, dict], item_id: str, default: str) -> str:
    status = review_state.get(item_id, {}).get("status")
    return status if status in {"open", "accepted", "skipped", "obsolete"} else default


def make_edge(source: str, target: str, relation: str, confidence: str, source_file: str, review_state: dict[str, dict]) -> dict:
    edge_id = stable_id("ge", source, target, relation, source_file)
    default_status = "accepted" if confidence == "EXTRACTED" else "open"
    if nodes.get(target, {}).get("folder") == "__missing__":
        default_status = "open"
    return {
        "source": source,
        "target": target,
        "relation": relation,
        "confidence": confidence,
        "source_file": source_file,
        "edge_id": edge_id,
        "stable_id": edge_id,
        "review_status": status_for(review_state, edge_id, default_status),
    }


def ensure_derived_node(node_id: str, label: str, node_type: str, source_file: str = "") -> None:
    if node_id in nodes:
        return
    nodes[node_id] = {
        "id": node_id,
        "label": label,
        "file_type": "document",
        "source_file": source_file,
        "source_path": source_file,
        "folder": f"__{node_type}__",
        "node_type": node_type,
        "stable_id": stable_id("gn", node_type, label),
    }


review_state = load_review_state(REVIEW_STATE)

files = collect_md(CORPUS_ROOTS)
total_words = 0

nodes: dict[str, dict] = {}
stem_to_id: dict[str, str] = {}
id_to_text: dict[str, str] = {}

for f in files:
    text = f.read_text(encoding="utf-8", errors="replace")
    fm = parse_frontmatter(text)
    total_words += len(text.split())
    folder = f.parent.name
    source_path = rel(f)
    base_id = slugify(f.stem) or slugify(source_path) or stable_id("n", source_path)
    if base_id not in nodes:
        node_id = base_id
    else:
        rel_id = slugify(str(f.relative_to(VAULT).with_suffix("")))
        node_id = rel_id if rel_id and rel_id not in nodes else f"{base_id}-{stable_id('c', source_path, length=6)}"
    lbl = label_of(f, text, fm)
    ftype = FOLDER_TYPE.get(folder, "document")
    node = {
        "id": node_id,
        "label": lbl,
        "file_type": ftype,
        "source_file": source_path,
        "source_path": source_path,
        "folder": folder,
        "node_type": node_type_of(f, folder),
        "stable_id": stable_id("gn", source_path),
        "updated": fm.get("updated", ""),
        "valid_from": fm.get("valid_from", ""),
        "valid_to": fm.get("valid_to", ""),
        "supersedes": fm.get("supersedes", ""),
        "superseded_by": fm.get("superseded_by", ""),
        "claim_id": fm.get("claim_id", ""),
        "claim_value": fm.get("claim_value", ""),
        "source": fm.get("source") or fm.get("source_file", ""),
        "has_evidence": bool(
            fm.get("source")
            or fm.get("source_file")
            or "## Source Evidence" in text
            or "## Used Evidence" in text
            or "## Sources" in text
            or "## Evidence" in text
            or "← [[" in text
            or "raw-sources/" in text
            or "wiki/drawers/" in text
        ),
    }
    nodes[node_id] = node
    stem_to_id.setdefault(f.stem.lower(), node_id)
    stem_to_id[str(f.relative_to(VAULT).with_suffix("")).replace("\\", "/").lower()] = node_id
    stem_to_id.setdefault(lbl.lower(), node_id)
    id_to_text[node_id] = text

edges: list[dict] = []
tag_to_nodes: dict[str, set] = {}

HEX_COLOR_RE = re.compile(r"^[0-9a-f]{3}(?:[0-9a-f]{3})?$")
# 너무 많은 페이지가 공유하는 태그는 관계가 아니라 분류다 — 모든 쌍을 잇지 않는다
MAX_TAG_NODES = int(os.environ.get("GRAPHIFY_MAX_TAG_NODES", "25"))


for node_id, raw_text in id_to_text.items():
    src_file = nodes[node_id]["source_file"]
    node = nodes[node_id]
    text = strip_code(raw_text)
    # RAW 원문은 인용된 자료다. 배열·위키텍스트·HTML 조각의 `[[…]]`·`#…`는 이 vault의 링크·태그가 아니다.
    is_raw = src_file.startswith("raw-sources/")

    for m in WIKILINK_RE.finditer(text):
        target_name = m.group(1).strip()
        tgt_id = (
            stem_to_id.get(target_name.lower())
            or stem_to_id.get(target_name.rsplit("/", 1)[-1].lower())
            or slugify(target_name)
        )
        # 코드 안의 `[[`, `]]` 같은 문자열은 빈 대상이 된다 — 링크로 보지 않는다
        if not tgt_id or tgt_id == node_id:
            continue
        # RAW의 링크는 실제 페이지로 풀릴 때만 연결한다 — 누락 페이지 제안을 만들지 않는다
        if is_raw and (tgt_id not in nodes or nodes[tgt_id].get("folder") == "__missing__"):
            continue
        if tgt_id not in nodes:
            nodes[tgt_id] = {
                "id": tgt_id,
                "label": target_name,
                "file_type": "document",
                "source_file": src_file,
                "source_path": src_file,
                "folder": "__missing__",
                "node_type": "missing",
                "stable_id": stable_id("gn", "missing", target_name),
            }
        edges.append(make_edge(node_id, tgt_id, "links_to", "EXTRACTED", src_file, review_state))

        target_file = nodes.get(tgt_id, {}).get("source_file", "")
        if target_file.startswith("raw-sources/") or target_file.startswith("wiki/drawers/") or "raw-sources/" in target_name or "drawer-" in target_name:
            edges.append(make_edge(node_id, tgt_id, "derived_from", "EXTRACTED", src_file, review_state))

    if is_raw:
        continue
    # frontmatter 값(예: title의 "Slack #채널명")은 본문 태그가 아니다
    frontmatter = FRONTMATTER_RE.match(text)
    for tm in TAG_RE.finditer(text[frontmatter.end() if frontmatter else 0:]):
        tag = tm.group(1).lower()
        # CSS 색상(`background-color: #ecf1e8`)은 태그가 아니다
        if tag in ("md", "markdown", "obsidian") or HEX_COLOR_RE.match(tag):
            continue
        tag_to_nodes.setdefault(tag, set()).add(node_id)

vault_ids = {n["id"] for n in nodes.values() if n.get("folder") != "__missing__"}
for tag, ids in tag_to_nodes.items():
    ids = sorted(ids & vault_ids)
    if len(ids) > MAX_TAG_NODES:
        continue
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            relation = f"shares_tag:{tag}"
            edges.append(make_edge(ids[i], ids[j], relation, "INFERRED", "__tag_index__", review_state))

for node_id, node in list(nodes.items()):
    supersedes = node.get("supersedes", "")
    if supersedes:
        target_name = re.split(r"\\?\|", supersedes.strip().strip("[]"), maxsplit=1)[0].split("#", 1)[0].strip()
        if not target_name or target_name.lower() in EMPTY_YAML_SCALARS:
            target_id = ""
        else:
            target_id = stem_to_id.get(target_name.lower()) or slugify(target_name)
        if target_id:
            if target_id not in nodes:
                ensure_derived_node(target_id, target_name, "missing", node.get("source_file", ""))
            edges.append(make_edge(node_id, target_id, "supersedes", "EXTRACTED", node.get("source_file", ""), review_state))

    valid_from = node.get("valid_from", "")
    valid_to = node.get("valid_to", "")
    if valid_from or valid_to:
        label = f"{valid_from or 'unknown'}..{valid_to or 'open'}"
        temporal_id = stable_id("time", label)
        ensure_derived_node(temporal_id, label, "temporal_period")
        edges.append(make_edge(node_id, temporal_id, "valid_during", "EXTRACTED", node.get("source_file", ""), review_state))

extraction = {"nodes": list(nodes.values()), "edges": edges}
errors = validate_extraction(extraction)
if errors:
    print(f"Validation errors ({len(errors)}):")
    for e in errors[:5]:
        print(" ", e)
    raise SystemExit(1)

print(f"corpus: {len(files)} files · {total_words:,} words")
print(f"graph:  {len(nodes)} nodes · {len(edges)} edges")

G = build_graph([extraction])
communities = connected_communities(G)
cohesion = score_communities(G, communities)
gods = god_nodes(G, top_n=10)
surprises = surprising_connections(G, communities, top_n=7)
questions = suggest_questions(G, communities, top_n=7)

print(f"result: {G.number_of_nodes()} nodes · {G.number_of_edges()} edges · {len(communities)} communities")

for cid, nids in communities.items():
    for nid in nids:
        if G.has_node(nid):
            G.nodes[nid]["community"] = cid

md = generate_report(
    G,
    communities=communities,
    cohesion_scores=cohesion,
    god_node_list=gods,
    surprise_list=surprises,
    detection_result={"total_files": len(files), "total_words": total_words},
    root=str(VAULT),
    suggested_questions=questions,
)
(OUT / "GRAPH_REPORT.md").write_text(md, encoding="utf-8")
print(f"wrote {OUT}/GRAPH_REPORT.md")

data = node_link_data(G)
data["graph"] = {"vault": str(VAULT)}
(OUT / "graph.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
print(f"wrote {OUT}/graph.json")

missing = {n["id"]: n["label"] for n in nodes.values() if n.get("folder") == "__missing__"}
# 누락 대상이 없어도 항상 다시 써서 이전 실행의 보고서가 남지 않게 한다
lines = [
    "# Wikilink Suggestions - missing targets",
    "",
    "These wikilinks point to pages that do not exist yet. Review and create the page or fix spelling.",
    "",
]
if not missing:
    lines.append("No missing targets.")
    lines.append("")
for nid, lbl in sorted(missing.items()):
    sources = sorted({e["source_file"] for e in edges if e["target"] == nid})
    lines.append(f"## [[{lbl}]]")
    lines.append(f"- action_id: `{stable_id('gq', 'create_missing_page', nid, lbl)}`")
    for s in sources[:5]:
        lines.append(f"- source: `{s}`")
    lines.append("")
(OUT / "wikilink-suggestions.md").write_text("\n".join(lines), encoding="utf-8")
print(f"wrote {OUT}/wikilink-suggestions.md  ({len(missing)} missing targets)")
