"""
Graph-expanded hybrid retrieval candidate report for Obsidian memory.

Combines IDF-weighted multi-zone lexical seed matching (graph metadata + bounded
Markdown headings/bodies) with hub-damped 1-hop bidirectional graph expansion
(backlinks, outlinks, derived_from, shares_tag, and supersession ranking).

This is a derived report over graph.json. It never edits wiki/ or raw-sources/.

Run:
    python hybrid_retrieval.py "project alpha status" [--limit 15] [--json] [--vault PATH]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from _graph_utils import strip_code


GRAPH_DIR = Path(__file__).resolve().parent
OUT_DIR = Path(os.environ.get("GRAPHIFY_OUT", GRAPH_DIR / "graphify-out")).resolve()
GRAPH = Path(os.environ.get("GRAPHIFY_GRAPH", OUT_DIR / "graph.json")).resolve()
OUT = OUT_DIR / "retrieval_candidates.jsonl"

FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(|.*?\r?\n)---(?=[ \t]*(?:\r?\n|\Z))", re.DOTALL)
HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)
TOKEN_RE = re.compile(r"[^\W_]+")

STOPWORDS_2 = {
    "am", "an", "as", "at", "be", "by", "do", "he", "if", "in", "is", "it",
    "me", "my", "no", "of", "on", "or", "so", "to", "up", "us", "we",
}
STOPWORDS_3 = {
    "and", "are", "but", "can", "did", "for", "from", "had", "has", "her",
    "him", "his", "how", "its", "may", "not", "now", "off", "one", "our",
    "out", "own", "per", "put", "run", "say", "see", "she", "the", "too",
    "two", "use", "via", "was", "way", "who", "why", "with", "yet", "you",
    "это", "как", "что", "или", "для", "при", "без", "где", "уже",
}


def tokenize(text: str) -> set[str]:
    out: set[str] = set()
    for t in TOKEN_RE.findall(text.lower()):
        if len(t) >= 3 and t not in STOPWORDS_3:
            out.add(t)
        elif len(t) == 2 and not t.isascii():
            out.add(t)
        elif len(t) == 2 and t.isascii() and t not in STOPWORDS_2:
            out.add(t)
    return out


def parse_date(value: str) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(value[:16] if "T" in fmt else value[:10], fmt)
        except ValueError:
            continue
    return None


def recency_score(node: dict) -> float:
    dt = parse_date(str(node.get("updated") or node.get("valid_from") or ""))
    if not dt:
        return 0.0
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    age_days = max((now - dt).days, 0)
    return max(0.0, 1.0 - min(age_days, 365) / 365)


def source_quality(node: dict) -> float:
    node_type = node.get("node_type")
    source_file = str(node.get("source_file", ""))
    if node_type == "drawer" or source_file.startswith("wiki/drawers/"):
        return 0.85
    if node_type == "raw_source" or source_file.startswith("raw-sources/"):
        return 0.70
    if source_file.startswith("wiki/") and node.get("has_evidence"):
        return 0.80
    if node_type in {"summary", "synthesis", "entity", "concept", "wing"}:
        return 0.65
    return 0.50


def _extract_frontmatter_identity(fm_body: str) -> list[str]:
    parts: list[str] = []
    in_aliases = False
    for line in fm_body.splitlines():
        if in_aliases:
            m_item = re.match(r"^\s+-\s*(.+)$", line)
            if m_item:
                val = m_item.group(1).strip().strip('"').strip("'")
                if val:
                    parts.append(val)
                continue
            if line.strip() and not line.startswith((" ", "\t")):
                in_aliases = False
        m_kv = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if not m_kv:
            continue
        key, val = m_kv.group(1).lower(), m_kv.group(2).strip()
        if key == "title":
            cleaned = val.strip('"').strip("'")
            if cleaned:
                parts.append(cleaned)
        elif key == "aliases":
            in_aliases = True
            cleaned = val.strip("[]").strip()
            if cleaned:
                for item in cleaned.split(","):
                    entry = item.strip().strip('"').strip("'")
                    if entry:
                        parts.append(entry)
    return parts


def _safe_vault_file(vault_root: Path, source_file: str) -> Path | None:
    if "\\" in source_file:
        return None
    pure = PurePosixPath(source_file)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        return None
    if len(pure.parts) >= 2 and pure.parts[0] == "raw-sources" and pure.parts[1] == "quarantine":
        return None
    cur = vault_root
    for part in pure.parts:
        cur = cur / part
        if cur.is_symlink():
            return None
    resolved = (vault_root / Path(*pure.parts)).resolve()
    vroot_res = vault_root.resolve()
    if resolved != vroot_res and vroot_res not in resolved.parents:
        return None
    return resolved if resolved.is_file() else None


def load_page_zones(vault_root: Path | None, node: dict) -> tuple[str, str, str, str]:
    identity_parts = [
        str(node.get(k, "") or "")
        for k in ("label", "source_file", "claim_id", "claim_value", "source")
    ]
    headings_text = ""
    body_text = ""
    raw_body_for_snippet = ""
    source_file = str(node.get("source_file", "") or "")
    if vault_root is not None and source_file:
        path = _safe_vault_file(vault_root, source_file)
        if path is not None:
            try:
                max_chars = 8192 if source_file.startswith("raw-sources/") else 32768
                raw_text = path.read_text(encoding="utf-8", errors="replace")[:max_chars]
            except OSError:
                raw_text = ""
            if raw_text:
                fm_match = FRONTMATTER_RE.match(raw_text)
                if fm_match:
                    identity_parts.extend(_extract_frontmatter_identity(fm_match.group(1)))
                    body_src = raw_text[fm_match.end():]
                else:
                    body_src = raw_text
                cleaned = strip_code(body_src)
                headings = [m.group(1).strip() for m in HEADING_RE.finditer(cleaned) if m.group(1).strip()]
                headings_text = "\n".join(headings)
                body_text = cleaned
                raw_body_for_snippet = "\n".join(
                    line.strip() for line in cleaned.splitlines() if line.strip()
                )
    return " ".join(p for p in identity_parts if p), headings_text, body_text, raw_body_for_snippet


def _extract_snippet(raw_body: str, headings_text: str, matched_terms: set[str], limit: int = 160) -> str:
    text = raw_body or headings_text
    if not text:
        return ""
    lines = [re.sub(r"^#{1,6}\s+", "", ln).strip() for ln in text.splitlines() if ln.strip()]
    lines = [ln for ln in lines if ln]
    if not lines:
        return ""
    chosen = ""
    if matched_terms:
        for ln in lines:
            ln_terms = tokenize(ln)
            if ln_terms & matched_terms:
                chosen = ln
                break
        if not chosen:
            lowered_lines = [(ln, ln.lower()) for ln in lines]
            for ln, low in lowered_lines:
                if any(t in low for t in matched_terms):
                    chosen = ln
                    break
    if not chosen:
        chosen = lines[0]
    chosen = re.sub(r"\s+", " ", chosen).strip()
    if len(chosen) <= limit:
        return chosen
    return chosen[: limit - 1].rstrip() + "…"


def _resolve_vault(data: dict, explicit_vault: str = "") -> Path | None:
    vault_str = (
        explicit_vault.strip()
        or os.environ.get("GRAPHIFY_VAULT", "").strip()
        or str((data.get("graph") or {}).get("vault", "")).strip()
        or str(GRAPH_DIR.parent.parent)
    )
    if not vault_str:
        return None
    candidate = Path(vault_str).expanduser().resolve()
    return candidate if candidate.is_dir() else None


def retrieve_candidates(data: dict, query: str, *, vault_root: Path | None = None) -> list[dict]:
    query_terms = tokenize(query)
    if not query_terms:
        return []

    valid_nodes: dict[str, dict] = {}
    for node in data.get("nodes", []):
        nid = node.get("id")
        if not nid:
            continue
        if node.get("node_type") in {"missing", "temporal_period"}:
            continue
        if str(node.get("folder", "")).startswith("__"):
            continue
        if not str(node.get("source_file", "")).strip():
            continue
        valid_nodes[nid] = node

    if not valid_nodes:
        return []

    def label_of(nid: str) -> str:
        return str(valid_nodes[nid].get("label") or nid)

    links = data.get("links", data.get("edges", []))
    superseded_by_map: dict[str, set[str]] = defaultdict(set)
    for link in links:
        if link.get("review_status") in {"skipped", "obsolete"}:
            continue
        if link.get("relation") == "supersedes":
            src = link.get("source")
            tgt = link.get("target")
            if src and tgt:
                superseded_by_map[tgt].add(src)

    def _non_empty_meta(val: object) -> bool:
        s = str(val or "").strip()
        return bool(s) and s.lower() not in {"[]", "null", "none", "~"}

    superseded_flags: dict[str, bool] = {}
    for nid, node in valid_nodes.items():
        superseded_flags[nid] = (
            bool(superseded_by_map.get(nid))
            or _non_empty_meta(node.get("superseded_by"))
            or _non_empty_meta(node.get("valid_to"))
        )

    adj_best: dict[str, dict[str, tuple[float, str]]] = defaultdict(dict)

    def add_adj(u: str, v: str, weight: float, reason: str) -> None:
        prev = adj_best[u].get(v)
        if prev is None or weight > prev[0]:
            adj_best[u][v] = (weight, reason)

    for link in links:
        if link.get("review_status") in {"skipped", "obsolete"}:
            continue
        src = link.get("source")
        tgt = link.get("target")
        if src not in valid_nodes or tgt not in valid_nodes or src == tgt:
            continue
        relation = str(link.get("relation", ""))
        if relation == "supersedes":
            add_adj(tgt, src, 0.85, f"supersedes←{label_of(tgt)}")
            add_adj(src, tgt, 0.20, f"superseded_by←{label_of(src)}")
        elif relation == "links_to":
            add_adj(tgt, src, 0.60, f"backlink←{label_of(tgt)}")
            add_adj(src, tgt, 0.55, f"outlink←{label_of(src)}")
        elif relation == "derived_from":
            add_adj(tgt, src, 0.65, f"summarizes←{label_of(tgt)}")
            add_adj(src, tgt, 0.50, f"derived_from←{label_of(src)}")
        elif relation.startswith("shares_tag:"):
            add_adj(src, tgt, 0.30, f"{relation}←{label_of(src)}")
            add_adj(tgt, src, 0.30, f"{relation}←{label_of(tgt)}")

    adj: dict[str, list[tuple[str, float, str]]] = {
        u: [(v, w, r) for v, (w, r) in targets.items()]
        for u, targets in adj_best.items()
    }

    zones_by_node: dict[str, tuple[str, str, str, str]] = {}
    id_terms_by_node: dict[str, set[str]] = {}
    heading_terms_by_node: dict[str, set[str]] = {}
    all_terms_by_node: dict[str, set[str]] = {}
    df: Counter[str] = Counter()

    for nid, node in valid_nodes.items():
        id_text, h_text, b_text, raw_snip = load_page_zones(vault_root, node)
        zones_by_node[nid] = (id_text, h_text, b_text, raw_snip)
        id_t = tokenize(id_text)
        h_t = tokenize(h_text)
        b_t = tokenize(b_text)
        all_t = id_t | h_t | b_t
        id_terms_by_node[nid] = id_t
        heading_terms_by_node[nid] = h_t
        all_terms_by_node[nid] = all_t
        for t in all_t & query_terms:
            df[t] += 1

    num_nodes = len(valid_nodes)
    idf = {t: math.log(1.0 + (num_nodes + 1.0) / (df[t] + 1.0)) for t in query_terms}
    total_idf = sum(idf.values()) or 1.0
    phrase_norm = " ".join(query.lower().split())

    seed_score: dict[str, float] = {}
    exact_overlap: dict[str, float] = {}
    matched_by_node: dict[str, set[str]] = {}

    for nid in valid_nodes:
        matched = query_terms & all_terms_by_node[nid]
        matched_by_node[nid] = matched
        if not matched:
            seed_score[nid] = 0.0
            exact_overlap[nid] = 0.0
            continue
        id_t = id_terms_by_node[nid]
        h_t = heading_terms_by_node[nid]
        weighted_sum = 0.0
        for t in matched:
            zone_w = 1.0 if t in id_t else (0.78 if t in h_t else 0.52)
            weighted_sum += idf[t] * zone_w
        weighted_hit = weighted_sum / total_idf
        coverage = len(matched) / len(query_terms)
        id_text, _h_text, b_text, _raw_snip = zones_by_node[nid]
        phrase_bonus = (
            0.12
            if len(query_terms) >= 2 and phrase_norm and (phrase_norm in id_text.lower() or phrase_norm in b_text.lower())
            else 0.0
        )
        seed_score[nid] = round(weighted_hit * 0.75 + coverage * 0.25 + phrase_bonus, 4)
        exact_overlap[nid] = round(coverage, 4)

    seeds = sorted((nid for nid, s in seed_score.items() if s >= 0.12), key=lambda n: seed_score[n], reverse=True)[:25]
    incoming_contribs: dict[str, list[tuple[float, str, str]]] = defaultdict(list)

    for u in seeds:
        neighbors = adj.get(u, ())
        if not neighbors:
            continue
        deg = len(neighbors)
        hub_damping = 1.0 / math.sqrt(1.0 + max(0, deg - 3) * 0.35)
        sup_scale = 0.4 if superseded_flags.get(u) else 1.0
        for v, rel_weight, reason in neighbors:
            contrib = seed_score[u] * rel_weight * hub_damping * sup_scale * 0.45
            if contrib > 0:
                incoming_contribs[v].append((contrib, u, reason))

    graph_boost: dict[str, float] = {}
    via: dict[str, list[str]] = {}
    for v, contribs in incoming_contribs.items():
        contribs.sort(key=lambda item: item[0], reverse=True)
        top3 = contribs[:3]
        raw_boost = sum(c for c, _u, _r in top3)
        distinct_seeds = {u for _c, u, _r in contribs}
        if len(distinct_seeds) >= 2:
            raw_boost += 0.08
        # Damp boost on nodes that already matched strongly so citations cannot outrank exact identity matches.
        seed_damping = max(0.35, 1.0 - 0.65 * min(1.0, seed_score.get(v, 0.0)))
        graph_boost[v] = min(0.55, raw_boost) * seed_damping
        via[v] = [reason for _c, _u, reason in top3]

    candidates: list[dict] = []
    for nid, node in valid_nodes.items():
        s_score = seed_score[nid]
        g_boost = graph_boost.get(nid, 0.0)
        if s_score <= 0.0 and g_boost <= 0.0:
            continue
        id_text, h_text, _b_text, raw_snip = zones_by_node[nid]
        id_lower = id_text.lower()
        base = s_score + g_boost
        person_project = 0.2 if node.get("node_type") == "wing" or "person-" in id_lower or "project-" in id_lower else 0.0
        rec = recency_score(node)
        qual = source_quality(node)
        meta_scale = min(1.0, base / 0.35)
        raw_total = (base * 0.78) + meta_scale * ((person_project * 0.05) + (rec * 0.07) + (qual * 0.10))
        is_superseded = superseded_flags[nid]
        total = round(raw_total * 0.55, 4) if is_superseded else round(raw_total, 4)
        matched = matched_by_node[nid]
        candidates.append(
            {
                "id": node.get("id"),
                "label": node.get("label"),
                "source_file": node.get("source_file"),
                "node_type": node.get("node_type"),
                "score": total,
                "matched_terms": sorted(matched),
                "via": via.get(nid, []),
                "superseded": is_superseded,
                "snippet": _extract_snippet(raw_snip, h_text, matched),
                "score_parts": {
                    "exact_keyword_overlap": exact_overlap[nid],
                    "seed_score": s_score,
                    "graph_boost": round(g_boost, 4),
                    "person_project_boost": person_project,
                    "recency": round(rec, 4),
                    "source_quality": qual,
                    "superseded_penalty": 0.55 if is_superseded else 1.0,
                },
            }
        )

    candidates.sort(key=lambda c: (-c["score"], str(c["source_file"])))
    return candidates


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("query", nargs="*")
    ap.add_argument("--limit", type=int, default=15)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--vault", default="")
    args = ap.parse_args(argv)

    query = " ".join(args.query).strip() or os.environ.get("GRAPHIFY_QUERY", "").strip()
    graph_path = GRAPH
    out_path = OUT
    if args.vault and "GRAPHIFY_GRAPH" not in os.environ and "GRAPHIFY_OUT" not in os.environ:
        vroot = Path(args.vault).expanduser().resolve()
        vault_out = vroot / "12-shared" / "graph" / "graphify-out"
        if not (vault_out / "graph.json").is_file():
            legacy_out = vroot / "memory" / "graph" / "graphify-out"
            if (legacy_out / "graph.json").is_file():
                vault_out = legacy_out
        graph_path = vault_out / "graph.json"
        out_path = vault_out / "retrieval_candidates.jsonl"
    if not graph_path.is_file():
        msg = f"graph.json not found at {graph_path}; run extract_vault.py first"
        if args.json:
            print(json.dumps({"error": msg, "query": query, "total": 0, "candidates": []}, ensure_ascii=False, indent=2))
        else:
            print(f"hybrid_retrieval: {msg}", file=sys.stderr)
        return 2
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    vault_root = _resolve_vault(data, args.vault)
    candidates = retrieve_candidates(data, query, vault_root=vault_root)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    top_jsonl = candidates[:100]
    out_path.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in top_jsonl) + ("\n" if top_jsonl else ""),
        encoding="utf-8",
    )

    shown = candidates[: max(1, args.limit)]
    if args.json:
        print(json.dumps({"query": query, "total": len(candidates), "candidates": shown}, ensure_ascii=False, indent=2))
    else:
        print(f"wrote {out_path} ({len(top_jsonl)} candidates)")
        for c in shown:
            tags = f"[{c.get('node_type') or 'page'}]" + (" [superseded]" if c.get("superseded") else "")
            reasons: list[str] = []
            if c.get("matched_terms"):
                reasons.append("matched=" + ",".join(c["matched_terms"]))
            if c.get("via"):
                reasons.append("via=" + "; ".join(c["via"]))
            why = " | ".join(reasons) if reasons else "graph neighbor"
            print(f"- {c['score']:.4f} {tags} {c['source_file']} — {why}")
            if c.get("snippet"):
                print(f"    {c['snippet']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
