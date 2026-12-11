"""
Standalone fixture checks for Beads-inspired graphify behavior.

Run in-place or from 12-shared/graph:
    python3 shared/tests/graph/test_graphify_beads.py
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TEST_DIR = Path(__file__).resolve().parent
FIXTURE = TEST_DIR / "fixtures" / "minimal-vault"
ROOT = next(c for c in (TEST_DIR.parent, TEST_DIR.parents[1] / "vault/graph") if (c / "extract_vault.py").is_file())
EXTRACT = ROOT / "extract_vault.py"
SUGGEST = ROOT / "suggest_wikilinks.py"
HYBRID = ROOT / "hybrid_retrieval.py"
RAW_SOURCE = FIXTURE / "raw-sources" / "articles" / "raw-source.md"


def run_script(script: Path, out_dir: Path, review_state: Path, history_limit=None, vault: Path = FIXTURE, max_tag_nodes=None) -> None:
    env = os.environ.copy()
    env["GRAPHIFY_VAULT"] = str(vault)
    env["GRAPHIFY_OUT"] = str(out_dir)
    env["GRAPHIFY_GRAPH"] = str(out_dir / "graph.json")
    env["GRAPHIFY_REVIEW_STATE"] = str(review_state)
    if history_limit is not None:
        env["GRAPHIFY_HISTORY_LIMIT"] = str(history_limit)
    if max_tag_nodes is not None:
        env["GRAPHIFY_MAX_TAG_NODES"] = str(max_tag_nodes)
    subprocess.run([sys.executable, str(script)], cwd=str(ROOT), env=env, check=True)


def run_hybrid(out_dir: Path, query: str) -> None:
    env = os.environ.copy()
    env["GRAPHIFY_OUT"] = str(out_dir)
    env["GRAPHIFY_GRAPH"] = str(out_dir / "graph.json")
    subprocess.run([sys.executable, str(HYBRID), query], cwd=str(ROOT), env=env, check=True)


def graph_ids(out_dir: Path) -> tuple[set[str], set[str], dict]:
    data = json.loads((out_dir / "graph.json").read_text(encoding="utf-8"))
    node_ids = {n["stable_id"] for n in data["nodes"]}
    edge_ids = {e["edge_id"] for e in data["links"]}
    return node_ids, edge_ids, data


def check_raw_and_frontmatter_noise(tmp: Path) -> None:
    """RAW text and frontmatter values are not link/tag sources, but real links and body tags still are."""
    vault = tmp / "noisy-vault"
    shutil.copytree(FIXTURE, vault)
    (vault / "raw-sources" / "converted").mkdir(parents=True)
    (vault / "raw-sources" / "converted" / "noisy-raw.md").write_text(
        "# Noisy Raw\n\n"
        "Matrix [[0,7]] and wikitext [[radial basis functions]].\n"
        "#include <stdio.h>\n"
        "<a href=\"#top\"> #mobile-menu #shared/test\n"
        "Quotes [[Target Concept]].\n",
        encoding="utf-8",
    )
    for name in ("channel-one", "channel-two"):
        (vault / "wiki" / "summaries" / f"{name}.md").write_text(
            f"---\ntitle: \"Slack #channel-x — {name}\"\ntype: summary\n"
            f"source_file: \"[[raw-sources/converted/noisy-raw]]\"\n---\n\nSee [[Source Concept]].\n",
            encoding="utf-8",
        )
    # A wiki path that merely contains "raw-sources" is still a wiki page.
    (vault / "wiki" / "concepts" / "raw-sources-notes.md").write_text(
        "# Raw Sources Notes\n\nPoints at [[Lookalike Missing]].\n\n#shared/test\n",
        encoding="utf-8",
    )
    review_state = tmp / "noisy-review-state.jsonl"
    review_state.write_text("", encoding="utf-8")
    out = tmp / "noisy-out"
    out.mkdir()
    run_script(EXTRACT, out, review_state, vault=vault)
    run_script(SUGGEST, out, review_state, vault=vault)
    data = json.loads((out / "graph.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in data["nodes"]}
    missing = {n["label"] for n in nodes.values() if n.get("folder") == "__missing__"}
    assert "Missing Concept" in missing, "missing link from a wiki page must still be reported"
    assert "Lookalike Missing" in missing, "wiki path containing 'raw-sources' was treated as RAW"
    assert not missing & {"0,7", "radial basis functions"}, f"RAW text created missing pages: {missing}"
    raw_id = next(i for i, n in nodes.items() if n.get("source_file") == "raw-sources/converted/noisy-raw.md")
    raw_links = {(e["target"], e["relation"]) for e in data["links"] if e["source"] == raw_id}
    assert ("target-concept", "links_to") in raw_links, "RAW link to an existing page was dropped"
    page_edges = {(e["source"], e["target"], e["relation"]) for e in data["links"]}
    for relation in ("links_to", "derived_from"):
        assert ("channel-one", raw_id, relation) in page_edges, f"frontmatter source_file {relation} edge was dropped"
    lookalike_tags = [e for e in data["links"] if e["relation"] == "shares_tag:shared/test" and "raw-sources-notes" in (e["source"], e["target"])]
    assert lookalike_tags, "body tag on a lookalike wiki path was dropped"
    relations = {e["relation"] for e in data["links"]}
    assert "shares_tag:shared/test" in relations, "body tag shared by wiki pages was dropped"
    for noise in ("include", "mobile-menu", "top", "channel-x"):
        assert f"shares_tag:{noise}" not in relations, f"noise tag became an edge: {noise}"
    raw_tag_edges = [e for e in data["links"] if e["relation"].startswith("shares_tag:") and raw_id in (e["source"], e["target"])]
    assert not raw_tag_edges, "RAW text contributed hashtags"
    ready = (out / "GRAPH_READY.md").read_text(encoding="utf-8")
    assert "[[0,7]]" not in ready and "radial basis functions" not in ready


def check_suggestions_refresh_without_missing(tmp: Path) -> None:
    """With zero missing targets, an old wikilink-suggestions.md must not survive the rebuild."""
    vault = tmp / "clean-vault"
    shutil.copytree(FIXTURE, vault)
    source = vault / "wiki" / "concepts" / "source-concept.md"
    source.write_text(source.read_text(encoding="utf-8").replace(" and [[Missing Concept]]", ""), encoding="utf-8")
    out = tmp / "clean-out"
    out.mkdir()
    stale = out / "wikilink-suggestions.md"
    stale.write_text("## [[stale target]]\n", encoding="utf-8")
    review_state = tmp / "clean-review-state.jsonl"
    review_state.write_text("", encoding="utf-8")
    run_script(EXTRACT, out, review_state, vault=vault)
    text = stale.read_text(encoding="utf-8")
    assert "stale target" not in text, "stale wikilink-suggestions.md was left in place"
    assert "## [[" not in text, "clean vault reported missing targets"


def check_oversized_tag_clique(tmp: Path) -> None:
    """A tag shared by too many pages is a classification, not a pairwise relationship."""
    vault = tmp / "clique-vault"
    shutil.copytree(FIXTURE, vault)
    for index in range(26):
        (vault / "wiki" / "summaries" / f"briefing-{index:02d}.md").write_text(
            f"# Briefing {index}\n\n#broadcast/test\n", encoding="utf-8"
        )
    out = tmp / "clique-out"
    out.mkdir()
    review_state = tmp / "clique-review-state.jsonl"
    review_state.write_text("", encoding="utf-8")
    run_script(EXTRACT, out, review_state, vault=vault)
    data = json.loads((out / "graph.json").read_text(encoding="utf-8"))
    relations = {e["relation"] for e in data["links"]}
    assert "shares_tag:broadcast/test" not in relations, "oversized tag became a clique"
    assert "shares_tag:shared/test" in relations, "small shared tag was dropped"

    # Boundary: exactly 25 pages is allowed, while an explicit limit of 24 rejects them.
    (vault / "wiki" / "summaries" / "briefing-25.md").unlink()
    out25 = tmp / "clique-out-25"
    out25.mkdir()
    run_script(EXTRACT, out25, review_state, vault=vault)
    data25 = json.loads((out25 / "graph.json").read_text(encoding="utf-8"))
    assert "shares_tag:broadcast/test" in {e["relation"] for e in data25["links"]}, "25-page boundary was rejected"
    out_override = tmp / "clique-out-override"
    out_override.mkdir()
    run_script(EXTRACT, out_override, review_state, vault=vault, max_tag_nodes=24)
    data_override = json.loads((out_override / "graph.json").read_text(encoding="utf-8"))
    assert "shares_tag:broadcast/test" not in {e["relation"] for e in data_override["links"]}, "GRAPHIFY_MAX_TAG_NODES override was ignored"


def check_hybrid_graph_expansion_backlinks_and_supersession(tmp: Path) -> None:
    """Hybrid retrieval uses body seeds, 1-hop backlinks/outlinks/tags, multi-seed convergence, and supersession."""
    vault = tmp / "hybrid-vault"
    shutil.copytree(FIXTURE, vault)
    (vault / "wiki" / "entities").mkdir(parents=True, exist_ok=True)
    (vault / "wiki" / "synthesis").mkdir(parents=True, exist_ok=True)
    (vault / "wiki" / "entities" / "kure-model.md").write_text(
        "# KURE Model\n\nUses KUREv3 bidirectional embeddings.\n", encoding="utf-8"
    )
    (vault / "wiki" / "entities" / "pgvector-store.md").write_text(
        "# Pgvector Store\n\nUses halfvec HNSW indexing. See [[Outlink Target]].\n", encoding="utf-8"
    )
    (vault / "wiki" / "concepts" / "outlink-target.md").write_text(
        "# Outlink Target\n\nPassive concept page.\n", encoding="utf-8"
    )
    (vault / "wiki" / "summaries" / "summary-kure-bench.md").write_text(
        "# Benchmark Note\n\nLatency dropped 40% when testing [[KURE Model]].\n", encoding="utf-8"
    )
    (vault / "wiki" / "synthesis" / "synthesis-rag-stack.md").write_text(
        "# RAG Stack\n\nCombines [[KURE Model]] with [[Pgvector Store]].\n", encoding="utf-8"
    )
    review_state = tmp / "hybrid-review-state.jsonl"
    review_state.write_text("", encoding="utf-8")
    out = tmp / "hybrid-out"
    out.mkdir()
    run_script(EXTRACT, out, review_state, vault=vault)

    def read_candidates() -> list[dict]:
        return [
            json.loads(line)
            for line in (out / "retrieval_candidates.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    # 1. Zero-match filtering: no unrelated nodes pass on recency/quality priors alone.
    run_hybrid(out, "zzzznonexistentterm")
    assert read_candidates() == [], "zero-match query returned candidates"

    # 2. Synthetic node exclusion + supersession ranking.
    run_hybrid(out, "project alpha active")
    alpha = read_candidates()
    assert alpha, "project alpha query returned no candidates"
    assert all(c["node_type"] not in {"missing", "temporal_period"} for c in alpha)
    ids = [c["id"] for c in alpha]
    assert ids[0] == "project-alpha-current", ids
    assert ids.index("project-alpha-old") < ids.index("project-alpha-legacy"), ids
    legacy = next(c for c in alpha if c["id"] == "project-alpha-legacy")
    assert legacy["superseded"] is True

    # 3. Body seed + 1-hop backlink expansion.
    run_hybrid(out, "KUREv3")
    kure_hits = read_candidates()
    assert kure_hits and kure_hits[0]["id"] == "kure-model", kure_hits
    assert "kurev3" in kure_hits[0]["matched_terms"]
    bench = next((c for c in kure_hits if c["id"] == "summary-kure-bench"), None)
    assert bench is not None, "backlink neighbor summary-kure-bench missing"
    assert any("backlink←" in reason for reason in bench["via"]), bench

    # 4. 1-hop outlink & shared-tag expansion.
    run_hybrid(out, "halfvec")
    halfvec_hits = {c["id"]: c for c in read_candidates()}
    assert "outlink-target" in halfvec_hits and any("outlink←" in r for r in halfvec_hits["outlink-target"]["via"]), halfvec_hits
    run_hybrid(out, "Source Concept")
    src_hits = {c["id"]: c for c in read_candidates()}
    assert "target-concept" in src_hits and src_hits["target-concept"]["via"]
    assert "shared-summary" in src_hits and any("shares_tag:shared/test←" in r for r in src_hits["shared-summary"]["via"])

    # 5. Multi-seed convergence ranks multi-seed neighbor above single-seed neighbor.
    run_hybrid(out, "KUREv3 halfvec")
    multi_hits = read_candidates()
    multi_ids = [c["id"] for c in multi_hits]
    rag = next(c for c in multi_hits if c["id"] == "synthesis-rag-stack")
    assert len(rag["via"]) >= 2, rag
    assert multi_ids.index("synthesis-rag-stack") < multi_ids.index("summary-kure-bench"), multi_ids


def main() -> None:
    original_raw = RAW_SOURCE.read_text(encoding="utf-8")
    tmp = Path(tempfile.mkdtemp(prefix="graphify-beads-"))
    try:
        review_state = tmp / "review-state.jsonl"
        out1 = tmp / "out1"
        out2 = tmp / "out2"
        out1.mkdir()
        out2.mkdir()
        review_state.write_text("", encoding="utf-8")

        run_script(EXTRACT, out1, review_state)
        run_script(SUGGEST, out1, review_state)
        nodes1, edges1, data1 = graph_ids(out1)

        run_script(EXTRACT, out2, review_state)
        run_script(SUGGEST, out2, review_state)
        nodes2, edges2, _ = graph_ids(out2)

        assert nodes1 == nodes2, "node stable IDs changed between runs"
        assert edges1 == edges2, "edge stable IDs changed between runs"
        assert all("node_type" in n and "source_path" in n and "stable_id" in n for n in data1["nodes"])
        assert all("edge_id" in e and "review_status" in e and "source_file" in e for e in data1["links"])
        relations = {e["relation"] for e in data1["links"]}
        assert "derived_from" in relations, "derived_from relation missing"
        assert "supersedes" in relations, "supersedes relation missing"
        assert "valid_during" in relations, "valid_during relation missing"

        ready_text = (out1 / "GRAPH_READY.md").read_text(encoding="utf-8")
        assert "검토 대기" in ready_text
        assert "차단됨" in ready_text
        assert "판단 필요" in ready_text
        assert "이전에 수락/거절됨" in ready_text
        assert "create_missing_page" in ready_text
        assert "add_source_evidence" in ready_text
        assert "review_temporal_conflict" in ready_text

        run_hybrid(out1, "project alpha active")
        candidates = [
            json.loads(line)
            for line in (out1 / "retrieval_candidates.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert candidates, "hybrid retrieval candidates not generated"
        assert candidates[0]["score"] >= candidates[-1]["score"], "hybrid candidates not sorted"
        assert any("alpha" in c["label"].lower() for c in candidates[:3]), "alpha candidate did not rank near top"

        match = re.search(r"`(gq-[0-9a-f]+)` \*\*누락 페이지 생성/수정", ready_text)
        assert match, "missing-page action ID not found"
        skipped_id = match.group(1)
        review_state.write_text(
            json.dumps({"id": skipped_id, "status": "skipped", "reason": "fixture"}) + "\n",
            encoding="utf-8",
        )

        out3 = tmp / "out3"
        out3.mkdir()
        run_script(EXTRACT, out3, review_state)
        run_script(SUGGEST, out3, review_state)
        ready3 = (out3 / "GRAPH_READY.md").read_text(encoding="utf-8")
        ready_section = ready3.split("## 차단됨", 1)[0]
        history_section = ready3.split("## 이전에 수락/거절됨", 1)[1]
        assert skipped_id not in ready_section, "skipped action returned as ready"
        assert skipped_id in history_section, "skipped action missing from history"
        assert RAW_SOURCE.read_text(encoding="utf-8") == original_raw, "raw source was modified"

        # The report caps skipped/obsolete history but retains accepted actions for proposals.
        second_id = next(
            action_id for action_id in re.findall(r"`(gq-[0-9a-f]+)`", ready_section)
            if action_id != skipped_id
        )
        third_id = next(
            action_id for action_id in re.findall(r"`(gq-[0-9a-f]+)`", ready_section)
            if action_id not in {skipped_id, second_id}
        )
        with review_state.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"id": second_id, "status": "accepted", "reason": "accepted for proposal"}) + "\n")
            handle.write(json.dumps({"id": third_id, "status": "skipped", "reason": "newest"}) + "\n")
        out4 = tmp / "out4"
        out4.mkdir()
        run_script(EXTRACT, out4, review_state)
        run_script(SUGGEST, out4, review_state, history_limit=1)
        ready4 = (out4 / "GRAPH_READY.md").read_text(encoding="utf-8")
        history4 = ready4.split("## 이전에 수락/거절됨", 1)[1]
        assert history4.count("- [ ] `gq-") == 2, "accepted action or newest skipped action was dropped"
        assert second_id in history4, "accepted action must remain available for graph_review propose"
        assert third_id in history4, "newest skipped decision is not shown"
        assert skipped_id not in history4, "older skipped decision exceeded the history cap"
        assert "historical=3" in ready4, "total historical count was lost"
        assert len(review_state.read_text(encoding="utf-8").splitlines()) == 3

        check_raw_and_frontmatter_noise(tmp)
        check_suggestions_refresh_without_missing(tmp)
        check_oversized_tag_clique(tmp)
        check_hybrid_graph_expansion_backlinks_and_supersession(tmp)
        assert RAW_SOURCE.read_text(encoding="utf-8") == original_raw, "raw source was modified"

        print("fixture checks passed")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
