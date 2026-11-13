"""
Standalone fixture checks for Beads-inspired graphify behavior.

Run from 12-shared/graph:
    python tests/test_graphify_beads.py
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "minimal-vault"
EXTRACT = ROOT / "extract_vault.py"
SUGGEST = ROOT / "suggest_wikilinks.py"
HYBRID = ROOT / "hybrid_retrieval.py"
RAW_SOURCE = FIXTURE / "raw-sources" / "articles" / "raw-source.md"


def run_script(script: Path, out_dir: Path, review_state: Path, history_limit=None) -> None:
    env = os.environ.copy()
    env["GRAPHIFY_VAULT"] = str(FIXTURE)
    env["GRAPHIFY_OUT"] = str(out_dir)
    env["GRAPHIFY_REVIEW_STATE"] = str(review_state)
    if history_limit is not None:
        env["GRAPHIFY_HISTORY_LIMIT"] = str(history_limit)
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

        print("fixture checks passed")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
