#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
GRAPH_SRC = next(candidate for candidate in (ROOT.parent / "graph", TEST_PATH.parents[2] / "vault/graph") if (candidate / "extract_vault.py").is_file())
SCRIPTS_DIR = ROOT


def load(name: str):
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def page(kind: str, title: str, body: str, created: str = "2026-01-01", updated: str = "2026-01-01", extra: str = "") -> str:
    return (
        f'---\ntitle: "{title}"\ntype: {kind}\ncreated: {created}\nupdated: {updated}\n'
        f"status: active\nconfidence: high\n{extra}---\n\n{body}\n"
    )


def base_vault(root: Path) -> None:
    write(root / "wiki/index.md", "[[Alpha]] [[summary-src]] [[domain-x]]\n")
    write(root / "wiki/entities/Alpha.md", page("entity", "Alpha", "Linked from summary."))
    write(root / "wiki/domains/domain-x.md", page("domain", "X", "[[Alpha]] [[summary-src]]"))
    write(root / "raw-sources/converted/src.md", "---\ntitle: Src\n---\nbody\n")
    write(
        root / "wiki/summaries/summary-src.md",
        page("summary", "Src", "About [[Alpha]]. Code `[[not-a-link]]` is ignored.", extra='source_file: "[[raw-sources/converted/src]]"\nsource_sha256: "abc"\n'),
    )
    write(root / "raw-sources/provenance/raw-local-manifest.jsonl", json.dumps({"source_id": "sha256:abc", "sha256": "abc", "converted_path": "raw-sources/converted/src.md"}) + "\n")


def test_clean_vault_has_no_findings() -> None:
    lint = load("wiki_lint")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base_vault(root)
        report = lint.lint(root, 100000)
        assert report["counts"] == {}, report["findings"]


def test_detects_broken_link_orphan_index_drift_and_provenance_gap() -> None:
    lint = load("wiki_lint")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base_vault(root)
        write(root / "wiki/concepts/Lonely.md", page("concept", "Lonely", "Points to [[Missing Page]]."))
        write(root / "wiki/summaries/summary-orphan-src.md", page("summary", "Orphan", "x", extra='source_file: "[[raw-sources/converted/nope]]"\nsource_sha256: "zzz"\n'))
        write(root / "raw-sources/converted/unsummarized.md", "---\ntitle: U\n---\n")
        f = lint.lint(root, 100000)["findings"]
        assert {"page": "wiki/concepts/Lonely.md", "target": "Missing Page"} in f["broken_wikilinks"]
        assert {"page": "wiki/concepts/Lonely.md"} in f["orphans"]
        assert {"page": "wiki/concepts/Lonely.md", "folder": "concepts"} in f["index_drift"]
        gaps = {g["item"]: g["gap"] for g in f["provenance_gaps"]}
        assert "source_file not found" in gaps["wiki/summaries/summary-orphan-src.md"]
        assert "source_sha256 not in manifest" in gaps["wiki/summaries/summary-orphan-src.md"]
        assert {"converted": "raw-sources/converted/unsummarized.md"} in f["converted_without_summary"]
        assert not any(item.get("target") == "not-a-link" for item in f["broken_wikilinks"]), "links inside code are ignored"


def test_frontmatter_type_mismatch_stale_and_duplicate_entities() -> None:
    lint = load("wiki_lint")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base_vault(root)
        write(root / "wiki/entities/al-pha.md", page("concept", "al-pha", "dup [[Alpha]]"))
        f = lint.lint(root, 30)["findings"]
        assert any("folder expects entity" in x["missing"] for x in f["incomplete_frontmatter"])
        assert any(x["page"] == "wiki/entities/Alpha.md" for x in f["stale"])
        assert f["duplicate_entities"], "Alpha and al-pha normalize to the same entity (case, space, _ - . ignored)"


def test_wiki_review_candidates() -> None:
    review = load("wiki_review")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base_vault(root)
        write(root / "wiki/summaries/summary-newer.md", page("summary", "Newer", "Update on [[Alpha]] and [[Topic]].", created="2026-02-01", updated="2026-02-01"))
        write(root / "wiki/concepts/Topic.md", page("concept", "Topic", "## Definition\n\nx [[Alpha]]", created="2026-01-01", updated="2026-01-01"))
        write(root / "wiki/concepts/Covered.md", page("concept", "Covered", "## 한계·반대 견해\n\n- y\n\n[[Alpha]] [[Topic]]"))
        write(root / "wiki/entities/Big.md", page("entity", "Big", "## Key Facts\n\n" + "\n".join(f"- fact {i}" for i in range(30))))
        report = review.review(root, max_chars=12000, max_bullets=25, recent_days=100000, min_links=2)
        c = report["candidates"]
        newer = {x["page"] for x in c["newer_evidence"]}
        assert {"wiki/entities/Alpha.md", "wiki/concepts/Topic.md"} <= newer, newer
        assert {"page": "wiki/concepts/Topic.md", "type": "concept"} in c["missing_limits"]
        assert not any(x["page"] == "wiki/concepts/Covered.md" for x in c["missing_limits"])
        assert any(x["page"] == "wiki/entities/Big.md" and "30 bullets" in x["detail"] for x in c["oversized"])
        write(root / "wiki/summaries/summary-long.md", page("summary", "Long", "x" * 20000 + " [[Alpha]]"))
        write(root / "wiki/concepts/Checked.md", page("concept", "Checked", "## 한계\n\n[[Alpha]] [[Topic]]", extra="reviewed: 2026-03-01\n"))
        write(root / "wiki/summaries/summary-newer2.md", page("summary", "Newer2", "[[Checked]] [[Alpha]]", created="2026-02-01", updated="2026-02-01"))
        c = review.review(root, max_chars=12000, max_bullets=25, recent_days=100000, min_links=2)["candidates"]
        assert not any(x["page"] == "wiki/summaries/summary-long.md" for x in c.get("oversized", [])), "summaries are not size-gated"
        assert not any(x["page"] == "wiki/concepts/Checked.md" for x in c["newer_evidence"]), "reviewed: date counts"
        weak = {x["page"] for x in c["weakly_linked"]}
        assert "wiki/concepts/Topic.md" in weak and "wiki/concepts/Covered.md" not in weak
        assert not any(x["page"].startswith("wiki/summaries/") for x in c["weakly_linked"]), "summaries are not link-gated"


def test_lint_refreshes_derived_graph_and_supports_no_graph_and_json() -> None:
    lint = load("wiki_lint")
    bridge = load("bridge_health")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base_vault(root)
        graph_dir = root / "12-shared/graph"
        graph_dir.mkdir(parents=True)
        for src in GRAPH_SRC.glob("*.py"):
            (graph_dir / src.name).write_bytes(src.read_bytes())

        write(root / "wiki/concepts/Broken.md", page("concept", "Broken", "Points to [[Missing Target]]."))
        report = lint.lint(root, 100000)
        assert report["graph"]["refreshed"] is True, report["graph"]
        ready_path = graph_dir / "graphify-out/GRAPH_READY.md"
        assert ready_path.is_file()
        assert "create_missing_page" in ready_path.read_text(encoding="utf-8")
        assert not (graph_dir / "review-state.jsonl").exists()

        write(root / "wiki/concepts/Broken.md", page("concept", "Broken", "Points to [[Alpha]]."))
        report2 = lint.lint(root, 100000)
        assert report2["graph"]["refreshed"] is True, report2["graph"]
        assert "create_missing_page" not in ready_path.read_text(encoding="utf-8")
        assert bridge.bridge_wiki_to_graph(root) == []

        proc = subprocess.run(
            [sys.executable, str(ROOT / "wiki_lint.py"), "--vault", str(root), "--json"],
            capture_output=True, text=True, check=True,
        )
        payload = json.loads(proc.stdout)
        assert payload["graph"]["refreshed"] is True

        shutil.rmtree(graph_dir / "graphify-out")
        proc_no_graph = subprocess.run(
            [sys.executable, str(ROOT / "wiki_lint.py"), "--vault", str(root), "--no-graph", "--json"],
            capture_output=True, text=True, check=True,
        )
        payload_no_graph = json.loads(proc_no_graph.stdout)
        assert payload_no_graph["graph"]["refreshed"] is False
        assert not (graph_dir / "graphify-out").exists()


def test_nonstandard_annotation_delimiters() -> None:
    lint = load("wiki_lint")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base_vault(root)
        write(
            root / "wiki/concepts/DelimTest.md",
            page(
                "concept",
                "DelimTest",
                "\n".join([
                    "- [[Alpha]] — dash note",
                    "- [[Alpha]]: colon note",
                    "- [[Alpha]] (parenthesis note)",
                    "- `[[Alpha]]: inline code`",
                    "```markdown",
                    "[[Alpha]] — fenced",
                    "```",
                    "- **[[Alpha]]:** bold label",
                    "- **[[Alpha]]**: bold label",
                ]),
            ),
        )
        items = lint.lint(root, 100000)["findings"]["nonstandard_annotation_delimiters"]
        assert [(x["style"], x["line"]) for x in items] == [("em-dash", 10), ("colon", 11)], items


def test_wings_and_drawers_validation() -> None:
    lint = load("wiki_lint")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base_vault(root)
        write(root / "wiki/wings/proj.md", page("wing", "Proj", "Evidence [[drawer-2026-12-11-x]]"))
        write(root / "wiki/drawers/drawer-2026-12-11-x.md", page("drawer", "X", "Snapshot"))
        f = lint.lint(root, 100000, refresh_graph=False)["findings"]
        assert {"page": "wiki/wings/proj.md", "folder": "wings"} in f["index_drift"]
        assert not any(x["page"] == "wiki/drawers/drawer-2026-12-11-x.md" for x in f.get("index_drift", []))
        assert not any(x["page"] == "wiki/drawers/drawer-2026-12-11-x.md" for x in f.get("orphans", []))

        # Wrong drawer frontmatter type is flagged; adding wing to index resolves wing drift/orphan
        write(root / "wiki/index.md", "[[Alpha]] [[summary-src]] [[domain-x]] [[proj]]\n")
        write(root / "wiki/drawers/drawer-2026-12-11-x.md", page("entity", "X", "Wrong type"))
        f2 = lint.lint(root, 100000, refresh_graph=False)["findings"]
        assert any(x["page"] == "wiki/drawers/drawer-2026-12-11-x.md" and "folder expects drawer" in x["missing"] for x in f2["incomplete_frontmatter"])


def test_drawer_topic_integrity_findings() -> None:
    lint = load("wiki_lint")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base_vault(root)
        write(root / "wiki/index.md", "[[Alpha]] [[summary-src]] [[domain-x]] [[wing-a]] [[wing-b]] [[Concept-c]]\n")
        write(root / "wiki/wings/wing-a.md", page("wing", "A", "[[drawer-2026-12-11-mixed]] [[drawer-2026-12-12-a]] [[drawer-2026-12-13-shared]]", extra="topic_keywords: [alpha-svc]\n"))
        write(root / "wiki/wings/wing-b.md", page("wing", "B", "[[drawer-2026-12-13-shared]]"))
        # Declared binding to two wings (the 2026-12-11 pattern).
        write(root / "wiki/drawers/drawer-2026-12-11-mixed.md", page("drawer", "Mixed", "## Discoveries & Insights\n- alpha-svc", extra='wings_updated: ["wing-a", "wing-b"]\n'))
        # No declared binding, but linked from two wings.
        write(root / "wiki/drawers/drawer-2026-12-13-shared.md", page("drawer", "Shared", "## Discoveries & Insights\n- alpha-svc"))
        # Single-topic drawer of wing-a with one off-topic item, cited by a concept without the [[wing-a]] bridge (the 2026-12-12 pattern).
        a_body = "## Discoveries & Insights\n- [실측] alpha-svc deploy\n- Kotlin JdbcClient pitfall\n"
        a_extra = 'wing_target: "wiki/wings/wing-a.md"\nwings_updated: ["wing-a"]\n'
        write(root / "wiki/drawers/drawer-2026-12-12-a.md", page("drawer", "A drawer", a_body, extra=a_extra))
        write(root / "wiki/concepts/Concept-c.md", page("concept", "C", "[[drawer-2026-12-12-a]] [[Alpha]]"))

        f = lint.lint(root, 100000, refresh_graph=False)["findings"]
        assert f["mixed_drawers"] == [
            {"drawer": "wiki/drawers/drawer-2026-12-11-mixed.md", "wings": "wing-a, wing-b"},
            {"drawer": "wiki/drawers/drawer-2026-12-13-shared.md", "wings": "wing-a, wing-b"},
        ], f.get("mixed_drawers")
        assert f["drawer_wing_bridge_missing"] == [{"page": "wiki/concepts/Concept-c.md", "drawer": "drawer-2026-12-12-a", "wing": "wing-a"}]
        assert [(x["drawer"], x["item"]) for x in f["drawer_off_topic_items"]] == [("wiki/drawers/drawer-2026-12-12-a.md", "Kotlin JdbcClient pitfall")]
        assert f["wing_topic_keywords_missing"] == [{"page": "wiki/wings/wing-b.md"}]
        assert "## mixed_drawers (2)" in lint.render_md(lint.lint(root, 100000, refresh_graph=False))

        # Bridging the concept and removing the other topic clears those findings.
        write(root / "wiki/concepts/Concept-c.md", page("concept", "C", "[[drawer-2026-12-12-a]] [[wing-a]] [[Alpha]]"))
        write(root / "wiki/drawers/drawer-2026-12-12-a.md", page("drawer", "A drawer", a_body.replace("- Kotlin JdbcClient pitfall\n", ""), extra=a_extra))
        f2 = lint.lint(root, 100000, refresh_graph=False)["findings"]
        assert "drawer_wing_bridge_missing" not in f2 and "drawer_off_topic_items" not in f2, f2

        # A locked mixed drawer is never rewritten: a successor declares `supersedes` and the old one becomes history.
        write(
            root / "wiki/drawers/drawer-2026-12-14-a-split.md",
            page("drawer", "A split", "## Discoveries & Insights\n- alpha-svc split", extra='wings_updated: ["wing-a"]\nsupersedes: ["[[drawer-2026-12-11-mixed]]"]\n'),
        )
        write(root / "wiki/wings/wing-a.md", page("wing", "A", "[[drawer-2026-12-11-mixed]] [[drawer-2026-12-12-a]] [[drawer-2026-12-13-shared]] [[drawer-2026-12-14-a-split]]", extra="topic_keywords: [alpha-svc]\n"))
        f3 = lint.lint(root, 100000, refresh_graph=False)["findings"]
        assert f3["mixed_drawers"] == [{"drawer": "wiki/drawers/drawer-2026-12-13-shared.md", "wings": "wing-a, wing-b"}], f3["mixed_drawers"]


if __name__ == "__main__":
    test_clean_vault_has_no_findings()
    test_detects_broken_link_orphan_index_drift_and_provenance_gap()
    test_frontmatter_type_mismatch_stale_and_duplicate_entities()
    test_wiki_review_candidates()
    test_lint_refreshes_derived_graph_and_supports_no_graph_and_json()
    test_nonstandard_annotation_delimiters()
    test_wings_and_drawers_validation()
    test_drawer_topic_integrity_findings()
    print("wiki_lint / wiki_review tests passed")
