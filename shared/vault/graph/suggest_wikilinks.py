"""
Beads-inspired graph action queue for Obsidian graphify.

Reads graph.json and review-state.jsonl, then writes:
- graphify-out/missing-links.md
- graphify-out/GRAPH_READY.md

The script never edits wiki/ or raw-sources/.
"""
from __future__ import annotations

import hashlib
import json
import os
from itertools import combinations
from pathlib import Path

from _graph_utils import node_link_graph

GRAPH_DIR = Path(__file__).resolve().parent
OUT_DIR = Path(os.environ.get("GRAPHIFY_OUT", GRAPH_DIR / "graphify-out")).resolve()
GRAPH = Path(os.environ.get("GRAPHIFY_GRAPH", OUT_DIR / "graph.json")).resolve()
OUT = OUT_DIR / "missing-links.md"
READY_OUT = OUT_DIR / "GRAPH_READY.md"
REVIEW_STATE = Path(os.environ.get("GRAPHIFY_REVIEW_STATE", GRAPH_DIR / "review-state.jsonl")).resolve()

MIN_COMMUNITY_SIZE = 3
MAX_SUGGESTIONS_PER_COMMUNITY = 8
MAX_TOTAL_SUGGESTIONS = 60
HISTORY_STATUSES = {"accepted", "skipped", "obsolete"}
# The full decision log stays in review-state.jsonl; the report shows recent decisions only.
HISTORY_LIMIT = int(os.environ.get("GRAPHIFY_HISTORY_LIMIT", "50"))


def stable_id(prefix: str, *parts: object, length: int = 10) -> str:
    payload = "\u241f".join(str(p) for p in parts)
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:length]
    return f"{prefix}-{digest}"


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
            # Re-insert so iteration order follows each ID's newest decision.
            state.pop(str(record_id), None)
            state[str(record_id)] = record
    return state


def status_for(action_id: str) -> str:
    status = review_state.get(action_id, {}).get("status")
    return status if status in {"open", "accepted", "skipped", "obsolete"} else "open"


def add_action(
    actions: list[dict],
    action_type: str,
    title: str,
    files: list[str],
    *,
    key_parts: tuple,
    reason: str,
    blocked_by: list[str] | None = None,
    meta: dict | None = None,
) -> dict:
    action_id = stable_id("gq", action_type, *key_parts)
    action = {
        "id": action_id,
        "type": action_type,
        "title": title,
        "files": files,
        "reason": reason,
        "status": status_for(action_id),
        "blocked_by": blocked_by or [],
        "meta": meta or {},
    }
    actions.append(action)
    return action


def node_label(node_id: str) -> str:
    return G.nodes[node_id].get("label", node_id)


def node_file(node_id: str) -> str:
    return G.nodes[node_id].get("source_file", "")


def is_missing(node_id: str) -> bool:
    return G.nodes[node_id].get("node_type") == "missing" or G.nodes[node_id].get("folder") == "__missing__"


def is_vault_node(node_id: str) -> bool:
    source = G.nodes[node_id].get("source_file", "")
    return (source.startswith("wiki/") or source.startswith("raw-sources/")) and not is_missing(node_id)


def active(actions: list[dict]) -> list[dict]:
    return [a for a in actions if a["status"] == "open"]


def historical(actions: list[dict]) -> list[dict]:
    return [a for a in actions if a["status"] in HISTORY_STATUSES]


def ready(actions: list[dict]) -> list[dict]:
    return [a for a in active(actions) if not a["blocked_by"]]


def blocked(actions: list[dict]) -> list[dict]:
    return [a for a in active(actions) if a["blocked_by"]]


def render_action(action: dict) -> list[str]:
    lines = [f"- [ ] `{action['id']}` **{action['title']}**"]
    lines.append(f"  - type: `{action['type']}`; status: `{action['status']}`")
    lines.append(f"  - reason: {action['reason']}")
    if action["blocked_by"]:
        lines.append(f"  - blocked_by: {', '.join(f'`{b}`' for b in action['blocked_by'])}")
    for file in action["files"][:4]:
        lines.append(f"  - `{file}`")
    return lines


def render_section(title: str, items: list[dict], empty: str) -> list[str]:
    lines = [f"## {title}", ""]
    if not items:
        lines.append(empty)
        lines.append("")
        return lines
    for action in items:
        lines.extend(render_action(action))
    lines.append("")
    return lines


if not GRAPH.is_file():
    raise SystemExit(f"suggest_wikilinks: graph.json not found at {GRAPH}; run extract_vault.py first")
review_state = load_review_state(REVIEW_STATE)
review_rank = {action_id: rank for rank, action_id in enumerate(review_state)}
data = json.loads(GRAPH.read_text(encoding="utf-8"))
G = node_link_graph(data)

communities: dict[int, list[str]] = {}
for nid, d in G.nodes(data=True):
    cid = d.get("community")
    if cid is not None:
        communities.setdefault(int(cid), []).append(nid)

vault_nodes = {nid for nid in G.nodes if is_vault_node(nid)}
extracted_pairs: set[frozenset] = {
    frozenset((u, v))
    for u, v, d in G.edges(data=True)
    if d.get("confidence") == "EXTRACTED" and not is_missing(u) and not is_missing(v)
}

actions: list[dict] = []

for nid, _d in sorted(G.nodes(data=True)):
    if not is_missing(nid):
        continue
    sources = sorted({edata.get("source_file", "") for _, target, edata in G.edges(data=True) if target == nid})
    add_action(
        actions,
        "create_missing_page",
        f"누락 페이지 생성/수정: [[{node_label(nid)}]]",
        sources,
        key_parts=(nid, node_label(nid)),
        reason="vault에 존재하지 않는 페이지를 가리키는 wikilink가 있음.",
    )

community_suggestions = 0
for cid, members in sorted(communities.items(), key=lambda x: -len(x[1])):
    vault_members = [m for m in members if m in vault_nodes]
    if len(vault_members) < MIN_COMMUNITY_SIZE:
        continue
    ranked = sorted(vault_members, key=lambda n: G.degree(n), reverse=True)
    count = 0
    for a, b in combinations(ranked, 2):
        if count >= MAX_SUGGESTIONS_PER_COMMUNITY or community_suggestions >= MAX_TOTAL_SUGGESTIONS:
            break
        if frozenset((a, b)) in extracted_pairs:
            continue
        if not node_file(a).startswith("wiki/") and not node_file(b).startswith("wiki/"):
            continue
        pair_key = tuple(sorted((a, b)))
        add_action(
            actions,
            "add_wikilink",
            f"wikilink 검토: {node_label(a)} ↔ {node_label(b)}",
            [node_file(a), node_file(b)],
            key_parts=pair_key,
            reason=f"두 페이지가 같은 community-{cid}에 있지만 직접 wikilink가 없음.",
            meta={"community": cid, "degree_a": G.degree(a), "degree_b": G.degree(b)},
        )
        count += 1
        community_suggestions += 1

for u, v, d in G.edges(data=True):
    if d.get("confidence") != "INFERRED":
        continue
    if u not in vault_nodes or v not in vault_nodes:
        continue
    if frozenset((u, v)) in extracted_pairs:
        continue
    relation = d.get("relation", "")
    add_action(
        actions,
        "review_inferred_edge",
        f"추론된 연결 검토: {node_label(u)} ↔ {node_label(v)}",
        [node_file(u), node_file(v)],
        key_parts=(u, v, relation),
        reason=f"`{relation}` 기준으로 찾은 연결 — wikilink로 승격하기 전 사람의 판단 필요.",
        meta={"relation": relation},
    )

for nid in sorted(vault_nodes):
    if G.degree(nid) <= 1:
        add_action(
            actions,
            "attach_orphan",
            f"연결이 약한 노드 정리: {node_label(nid)}",
            [node_file(nid)],
            key_parts=(nid, G.degree(nid)),
            reason="연결이 1개 이하인 노드 — wikilink나 MOC 연결이 필요할 수 있음.",
            meta={"degree": G.degree(nid)},
        )

for cid, members in sorted(communities.items()):
    vault_members = [m for m in members if m in vault_nodes]
    if len(vault_members) < 5:
        continue
    has_domain = any(G.nodes[m].get("node_type") == "domain" for m in vault_members)
    if has_domain:
        continue
    top = sorted(vault_members, key=lambda n: G.degree(n), reverse=True)[:5]
    add_action(
        actions,
        "create_moc_candidate",
        f"community-{cid}의 MOC 후보 검토",
        [node_file(n) for n in top],
        key_parts=(cid, len(vault_members), tuple(top)),
        reason="community에 vault 페이지가 5개 이상인데 domain/MOC 노드가 없음.",
        meta={"community": cid, "size": len(vault_members)},
    )

for nid in sorted(vault_nodes):
    node = G.nodes[nid]
    if node.get("node_type") not in {"summary", "synthesis", "wing"}:
        continue
    if node.get("has_evidence"):
        continue
    add_action(
        actions,
        "add_source_evidence",
        f"원문 근거 추가: {node_label(nid)}",
        [node_file(nid)],
        key_parts=(nid, node_file(nid)),
        reason="해석이 담긴 페이지이지만 raw source / drawer / Source Evidence로의 명시적 링크가 없음.",
        meta={"node_type": node.get("node_type")},
    )

claims: dict[str, list[str]] = {}
for nid in sorted(vault_nodes):
    claim_id = G.nodes[nid].get("claim_id")
    valid_to = G.nodes[nid].get("valid_to")
    if claim_id and not valid_to:
        claims.setdefault(str(claim_id), []).append(nid)

for claim_id, members in sorted(claims.items()):
    values = {str(G.nodes[n].get("claim_value", "")) for n in members}
    if len(members) < 2 or len(values) < 2:
        continue
    add_action(
        actions,
        "review_temporal_conflict",
        f"시점 충돌 정리: {claim_id}",
        [node_file(n) for n in members],
        key_parts=(claim_id, tuple(sorted(values)), tuple(sorted(members))),
        reason="같은 claim_id에 claim_value가 다른 활성 사실이 여러 개 있고 valid_to가 비어 있음.",
        meta={"claim_id": claim_id, "claim_values": sorted(values)},
    )

ready_actions = ready(actions)
blocked_actions = blocked(actions)
historical_actions = sorted(historical(actions), key=lambda a: review_rank.get(a["id"], -1), reverse=True)
# Accepted actions stay visible for graph_review propose; cap only skipped/obsolete history.
history_display = sorted(
    [a for a in historical_actions if a["status"] == "accepted"]
    + [a for a in historical_actions if a["status"] != "accepted"][:HISTORY_LIMIT],
    key=lambda a: review_rank.get(a["id"], -1), reverse=True,
)
needs_decision = [a for a in ready_actions if a["type"] in {"review_inferred_edge", "add_wikilink", "create_moc_candidate"}]

missing_lines = [
    "# Missing Links - Graph Review Queue",
    "",
    f"Generated from graph.json: {G.number_of_nodes()} nodes, {G.number_of_edges()} edges, {len(communities)} communities.",
    "",
    "이 파일은 vault를 자동으로 수정하지 않는다. 제안을 수락/거절하려면 action_id를 review-state.jsonl에 기록한다.",
    "",
]
missing_lines.extend(render_section("검토 대기", ready_actions[:MAX_TOTAL_SUGGESTIONS], "검토 대기 작업 없음."))
missing_lines.extend(render_section("차단됨", blocked_actions, "차단된 작업 없음."))
missing_lines.extend(render_section("판단 필요", needs_decision[:MAX_TOTAL_SUGGESTIONS], "판단 필요 항목 없음."))
missing_lines.extend(render_section("이전에 수락/거절됨", historical_actions[:MAX_TOTAL_SUGGESTIONS], "저장된 결정 없음."))
missing_lines.append(f"_합계: ready={len(ready_actions)}, blocked={len(blocked_actions)}, historical={len(historical_actions)}_")
OUT.write_text("\n".join(missing_lines), encoding="utf-8")

ready_lines = [
    "# GRAPH_READY - Beads-style queue",
    "",
    "그래프 기반 작업 큐. 파생 보고서이며 정본이 아니고 wiki/raw-sources를 수정하지 않는다.",
    "",
    f"- graph: `{GRAPH}`",
    f"- review_state: `{REVIEW_STATE}`",
    f"- nodes: {G.number_of_nodes()}",
    f"- edges: {G.number_of_edges()}",
    f"- communities: {len(communities)}",
    "",
]
ready_lines.extend(render_section("검토 대기", ready_actions, "검토 대기 작업 없음."))
ready_lines.extend(render_section("차단됨", blocked_actions, "차단된 작업 없음."))
ready_lines.extend(render_section("판단 필요", needs_decision, "판단 필요 항목 없음."))
ready_lines.extend(render_section("이전에 수락/거절됨", history_display, "저장된 결정 없음."))
nonaccepted_history = len([a for a in historical_actions if a["status"] != "accepted"])
if nonaccepted_history > HISTORY_LIMIT:
    ready_lines.append(f"_수락한 작업은 모두 표시하고, 나머지 이력은 최근 {HISTORY_LIMIT}개만 표시. 전체 {len(historical_actions)}건은 review-state.jsonl에 있음._")
ready_lines.append(f"_합계: ready={len(ready_actions)}, blocked={len(blocked_actions)}, needs_decision={len(needs_decision)}, historical={len(historical_actions)}_")
READY_OUT.write_text("\n".join(ready_lines), encoding="utf-8")

print(f"wrote {OUT}")
print(f"wrote {READY_OUT}")
print(f"  ready: {len(ready_actions)}")
print(f"  blocked: {len(blocked_actions)}")
print(f"  historical: {len(historical_actions)}")
