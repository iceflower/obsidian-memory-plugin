#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())


def load_module(name: str):
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


READY = """# GRAPH_READY - Beads-style queue

## 검토 대기

- [ ] `gq-aaaa000001` **wikilink 검토: Alpha ↔ Beta**
  - type: `add_wikilink`; status: `open`
  - reason: 같은 community
  - `wiki/entities/Alpha.md`
  - `wiki/entities/Beta.md`
- [ ] `gq-bbbb000002` **고립 노드: Gamma**
  - type: `connect_isolated_node`; status: `open`
  - reason: degree 0
  - blocked_by: `gq-aaaa000001`
  - `wiki/entities/Gamma.md`

## 이전에 수락/거절됨

- [ ] `gq-cccc000003` **wikilink 검토: Alpha ↔ Gamma**
  - type: `add_wikilink`; status: `skipped`
  - reason: x
  - `wiki/entities/Alpha.md`
  - `wiki/entities/Gamma.md`
"""


def setup_vault(tmp: str) -> Path:
    vault = Path(tmp) / "vault"
    write(vault / "12-shared/graph/graphify-out/GRAPH_READY.md", READY)
    write(vault / "12-shared/graph/review-state.jsonl", '{"id": "gq-cccc000003", "status": "skipped", "reason": "x"}\n')
    write(vault / "wiki/entities/Alpha.md", "---\ntitle: Alpha\ntype: entity\n---\n\nAlpha body.\n\n## Related\n\n- [[Delta]]\n")
    write(vault / "wiki/entities/Beta.md", "---\ntitle: Beta\ntype: entity\n---\n\nBeta body.\n")
    write(vault / "wiki/entities/Gamma.md", "---\ntitle: Gamma\n---\n")
    return vault


def test_list_parses_actions_and_overlays_review_state() -> None:
    mod = load_module("graph_review")
    with tempfile.TemporaryDirectory() as tmp:
        vault = setup_vault(tmp)
        actions = {a["id"]: a for a in mod.load_actions(vault)}
        assert actions["gq-aaaa000001"]["files"] == ["wiki/entities/Alpha.md", "wiki/entities/Beta.md"]
        assert actions["gq-bbbb000002"]["blocked_by"] == ["gq-aaaa000001"]
        report = mod.list_actions(vault)
        assert [a["id"] for a in report["actions"]] == ["gq-aaaa000001", "gq-bbbb000002"]
        assert report["counts"] == {"open": 2, "skipped": 1}


def test_mark_requires_approval_and_known_id() -> None:
    mod = load_module("graph_review")
    with tempfile.TemporaryDirectory() as tmp:
        vault = setup_vault(tmp)
        os.environ.pop("MEMORY_OPERATOR_APPROVED", None)
        try:
            mod.mark_action(vault, "gq-aaaa000001", "accepted", "relevant")
        except mod.GraphReviewError:
            pass
        else:
            raise AssertionError("mark without approval must fail")
        os.environ["MEMORY_OPERATOR_APPROVED"] = "1"
        try:
            try:
                mod.mark_action(vault, "gq-ffff999999", "accepted", "x")
            except mod.GraphReviewError:
                pass
            else:
                raise AssertionError("unknown id must fail")
            record = mod.mark_action(vault, "gq-aaaa000001", "accepted", "relevant", "agent")
            # A decided ID absent from the capped GRAPH_READY history can still be re-decided.
            with (vault / "12-shared/graph/review-state.jsonl").open("a", encoding="utf-8") as handle:
                handle.write('{"id": "gq-dddd000004", "status": "skipped", "reason": "old"}\n')
            assert mod.mark_action(vault, "gq-dddd000004", "accepted", "revisit")["status"] == "accepted"
        finally:
            os.environ.pop("MEMORY_OPERATOR_APPROVED", None)
        assert record["status"] == "accepted"
        lines = (vault / "12-shared/graph/review-state.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 4 and json.loads(lines[1])["id"] == "gq-aaaa000001"
        assert json.loads(lines[-1])["id"] == "gq-dddd000004"
        assert mod.list_actions(vault)["accepted_unproposed_links"] == ["gq-aaaa000001"]


def test_propose_adds_link_to_related_section_without_editing_wiki() -> None:
    mod = load_module("graph_review")
    with tempfile.TemporaryDirectory() as tmp:
        vault = setup_vault(tmp)
        runtime = Path(tmp) / "runtime"
        try:
            mod.propose_link(vault, runtime, "gq-aaaa000001", "agent")
        except mod.GraphReviewError:
            pass
        else:
            raise AssertionError("open action must not be proposable")
        with open(vault / "12-shared/graph/review-state.jsonl", "a", encoding="utf-8") as handle:
            handle.write('{"id": "gq-aaaa000001", "status": "accepted", "reason": "ok"}\n')
        before = (vault / "wiki/entities/Alpha.md").read_bytes()
        proposal = mod.propose_link(vault, runtime, "gq-aaaa000001", "agent")
        assert proposal["kind"] == "graph_review"
        change = proposal["changes"][0]
        assert change["target_path"] == "wiki/entities/Alpha.md"
        assert change["new_text"].endswith("## Related\n\n- [[Delta]]\n- [[Beta]]\n")
        assert proposal["evidence"][0]["source_path"] == "wiki/entities/Beta.md"
        assert (vault / "wiki/entities/Alpha.md").read_bytes() == before


def test_related_section_is_created_and_duplicates_rejected() -> None:
    mod = load_module("graph_review")
    assert mod._add_related("body\n", "- [[X]]") == "body\n\n## Related\n\n- [[X]]\n"
    assert mod._add_related("a\n\n## 관련\n\n- [[Y]]\n\n## Next\n\nz\n", "- [[X]]") == "a\n\n## 관련\n\n- [[Y]]\n- [[X]]\n\n## Next\n\nz\n"
    assert mod._already_linked("see [[wiki/entities/Beta|B]]", "Beta")


if __name__ == "__main__":
    test_list_parses_actions_and_overlays_review_state()
    test_mark_requires_approval_and_known_id()
    test_propose_adds_link_to_related_section_without_editing_wiki()
    test_related_section_is_created_and_duplicates_rejected()
    print("graph_review tests passed")
