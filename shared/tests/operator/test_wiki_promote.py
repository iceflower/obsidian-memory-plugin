#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


TEST_PATH = Path(__file__).resolve()
ROOT = next(candidate for candidate in (TEST_PATH.parents[1], TEST_PATH.parents[2] / "vault/scripts") if (candidate / "_operator_utils.py").is_file())
SCRIPT = ROOT / "wiki_promote.py"


def load(name: str):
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


def base_vault(vault: Path) -> None:
    write(
        vault / "wiki/index.md",
        """---
title: "Wiki Index"
type: domain
created: 2026-01-01
updated: 2026-01-01
status: active
confidence: high
---

## Entities

| File | Type | Domain | Date |
|------|------|--------|------|
| — | — | — | — |

## Concepts

| File | Domain | Date |
|------|--------|------|
| — | — | — |

## Wings (MemPalace)

### Projects

| File | Client | Status | Updated |
|------|--------|--------|---------|
| — | — | — | — |

### People

| File | Relationship | Domain | Updated |
|------|-------------|--------|---------|
| — | — | — | — |

## Synthesis

| File | Theme | Domain | Date |
|------|-------|--------|------|
| — | — | — | — |
""",
    )
    write(
        vault / "wiki/log.md",
        """---
title: "Wiki Log"
type: domain
created: 2026-01-01
updated: 2026-01-01
status: active
confidence: high
---

Chronological log of all operations. Newest entries at the top.

---

## 2026-01-01 — INIT | System initialization

- Created: wiki/
""",
    )


def test_candidate_discovery_sources_and_all_agents() -> None:
    wp = load("wiki_promote")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        base_vault(vault)

        write(
            vault / "12-shared/memory_decisions.md",
            "---\nupdated: 2026-12-10\n---\n"
            "- 2026-12-01: Old rule. Attribution: user (agent-a). Status: superseded.\n"
            "- 2026-12-09: Unreviewed candidate. Attribution: agent (agent-a). Status: review.\n"
            "- 2026-12-10: Keep Kotlin 2.4 until Kover supports 2.5 bytecode. Attribution: agent (agent-a). Status: active.\n",
        )
        write(
            vault / "12-agent-a/memory_corrections.md",
            "---\ntype: memory-corrections\nagent: agent-a\n---\n\n"
            "## 2026-12-10 — Kover branch coverage drop\n"
            "- Error: Kotlin 2.5 lowered branch coverage\n"
            "- Fix: Hold Kotlin upgrade until Kover updates\n",
        )
        write(
            vault / "12-agent-a/lessons/case-kover.md",
            "---\nid: case-kover\ntype: case\nstatus: active\nsummary: Check Kover support\nrule: Verify Kover before bumping Kotlin\n---\n",
        )
        write(
            vault / "12-agent-a/lessons/case-draft.md",
            "---\nid: case-draft\ntype: case\nstatus: draft\nsummary: Draft rule\nrule: Not active yet\n---\n",
        )
        write(
            vault / "12-agent-a/memory_active.md",
            "---\nupdated: 2026-12-10\n---\n\n## Current Focus\n- ongoing\n\n## Recently Done\n- 2026-12-10: Deployed pinpoint web on port 20001\n",
        )
        pruned_cid = wp.make_candidate_id("done", "agent-a", "2026-12-08|Found mdadm chattr +i trick")
        done_cid = wp.make_candidate_id("done", "agent-a", "2026-12-10|Deployed pinpoint web on port 20001")
        write(
            vault / "12-agent-a/wiki-promote-queue.jsonl",
            json.dumps({
                "candidate_id": done_cid,
                "source_kind": "done",
                "source_path": "12-agent-a/memory_active.md",
                "date": "2026-12-10",
                "title": "Deployed pinpoint web on port 20001",
                "text": "Deployed pinpoint web on port 20001",
                "queued_at": "2026-12-10T10:50:12.000Z",
                "agent_id": "agent-a",
            }) + "\n" + json.dumps({
                "candidate_id": pruned_cid,
                "source_kind": "done",
                "source_path": "12-agent-a/memory_active.md",
                "date": "2026-12-08",
                "title": "Found mdadm chattr +i trick",
                "text": "Found mdadm chattr +i trick",
                "queued_at": "2026-12-08T10:50:12.000Z",
                "agent_id": "agent-a",
            }) + "\n",
        )
        write(
            vault / "12-agent-a/session-drafts/draft-2026-12-10-agent-a-11111111.md",
            "---\ntype: session-draft\nstatus: draft\nsession_date: 2026-12-10\n---\n- Check draft prompt\n",
        )
        write(
            vault / "12-agent-b/memory_corrections.md",
            "---\ntype: memory-corrections\nagent: agent-b\n---\n\n"
            "## 2026-12-10 — Expect Tcl brace trap\n"
            "- Error: Missing eof action block\n"
            "- Fix: Use multi-arg expect syntax\n",
        )
        write(
            vault / "12-agent-b/session-drafts/draft-2026-12-10-agent-b-22222222.md",
            "---\ntype: session-draft\nstatus: draft\nsession_date: 2026-12-10\n---\n- Other draft\n",
        )

        # Verify colon inside ISO timestamp quote parses cleanly
        parsed_path, parsed_line, parsed_quote = wp._parse_evidence(
            '12-agent-a/wiki-promote-queue.jsonl:2:{"queued_at": "2026-12-08T10:50:12.000Z"}'
        )
        assert parsed_path == "12-agent-a/wiki-promote-queue.jsonl" and parsed_line == 2 and "10:50:12" in parsed_quote

        res = wp.discover_candidates(vault, runtime_root=runtime, agent_id="agent-a")
        by_id = {c["candidate_id"]: c for c in res["candidates"]}
        assert done_cid in by_id
        assert by_id[done_cid]["queued"] is True
        assert by_id[done_cid]["source_path"] == "12-agent-a/memory_active.md"
        assert pruned_cid in by_id and by_id[pruned_cid]["source_path"] == "12-agent-a/wiki-promote-queue.jsonl"
        assert not any("Old rule" in c["text"] or "Unreviewed candidate" in c["text"] for c in res["candidates"])
        assert not any(c["title"] == "case-draft" for c in res["candidates"])
        assert not any(c["source_kind"] == "draft" for c in res["candidates"])
        assert not any(c["agent_id"] == "agent-b" for c in res["candidates"])

        res_all = wp.discover_candidates(vault, runtime_root=runtime, agent_id="agent-a", all_agents=True)
        assert any(c["agent_id"] == "agent-b" and "Expect Tcl brace trap" in c["title"] for c in res_all["candidates"])
        assert not any(c["agent_id"] == "agent-b" and c["source_kind"] == "draft" for c in res_all["candidates"])

        res_drafts = wp.discover_candidates(vault, runtime_root=runtime, agent_id="agent-a", all_agents=True, include_drafts=True)
        assert any(c["agent_id"] == "agent-b" and c["source_kind"] == "draft" for c in res_drafts["candidates"])


def test_tiered_identifier_sanitization_and_secret_blocking() -> None:
    wp = load("wiki_promote")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        base_vault(vault)
        write(vault / "12-shared/memory_decisions.md", "- 2026-12-10: Use node 192.168.1.101. Status: active.\n")
        ev = [("12-shared/memory_decisions.md", 1, "Use node 192.168.1.101")]

        for bad in ("192.168.1.101", "node.example-tailnet.ts.net", "dev@example.com"):
            try:
                wp.build_proposal(
                    vault_root=vault,
                    runtime_root=runtime,
                    agent_id="agent-a",
                    candidate_ids=["wp-111111111111"],
                    scope="core_wiki",
                    mode="new_page",
                    targets=[("wiki/entities/Kotlin.md", f"---\ntitle: Kotlin\ntype: entity\ncreated: 2026-12-10\nupdated: 2026-12-10\nstatus: active\n---\n\n- [실측] Host {bad}\n")],
                    evidence=ev,
                    today="2026-12-11",
                )
            except wp.promotion.ProposalError as exc:
                assert "generalize" in str(exc) or "identifier" in str(exc)
            else:
                raise AssertionError(f"core_wiki must reject {bad}")

        # Wings permit private IP / Tailscale / email
        wing_ok = wp.build_proposal(
            vault_root=vault,
            runtime_root=runtime,
            agent_id="agent-a",
            candidate_ids=["wp-111111111111"],
            scope="project_wing",
            mode="new_page",
            targets=[(
                "wiki/wings/example-service.md",
                "---\ntitle: Example Service\ntype: wing\nwing_type: project\ncreated: 2026-12-10\nupdated: 2026-12-10\nstatus: active\ntopic_keywords: [\"192.168.1.101\"]\n---\n\n"
                "- [결정] 192.168.1.101 (`node.example-tailnet.ts.net`), contact dev@example.com.\n",
            )],
            evidence=ev,
            today="2026-12-11",
        )
        assert wing_ok["proposal"]["kind"] == "wiki_promote"

        # Secrets blocked everywhere (including wings and drawers)
        for secret in ("ghp_" + "0123456789abcdef012345", "password=" + "supersecretpass"):
            try:
                wp.build_proposal(
                    vault_root=vault,
                    runtime_root=runtime,
                    agent_id="agent-a",
                    candidate_ids=["wp-222222222222"],
                    scope="project_wing",
                    mode="new_page",
                    targets=[(
                        "wiki/wings/secret-test.md",
                        f"---\ntitle: Secret\ntype: wing\nwing_type: project\ncreated: 2026-12-10\nupdated: 2026-12-10\nstatus: active\n---\n\n- [결정] {secret}\n",
                    )],
                    evidence=ev,
                    today="2026-12-11",
                )
            except wp.promotion.ProposalError as exc:
                assert "secret" in str(exc)
            else:
                raise AssertionError(f"secret must be rejected: {secret}")


def test_scope_both_drawer_zero_hop_index_log_and_zero_lint_findings() -> None:
    wp = load("wiki_promote")
    lint = load("wiki_lint")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        base_vault(vault)
        write(
            vault / "12-agent-a/memory_corrections.md",
            "## 2026-12-10 — Kotlin Kover issue\n- Error: Kover misses 2.5 bytecode\n- Fix: Hold Kotlin upgrade\n",
        )
        cid = wp.make_candidate_id("correction", "agent-a", "2026-12-10|Kotlin Kover issue")
        ev = [("12-agent-a/memory_corrections.md", 1, "## 2026-12-10 — Kotlin Kover issue")]

        core_text = (
            "---\ntitle: Kotlin\ntype: entity\ncreated: 2026-12-11\nupdated: 2026-12-11\nstatus: active\nconfidence: high\n---\n\n"
            "## 실전 검증 및 함정\n"
            "- [함정] Kover 미지원 Kotlin 바이트코드로 브랜치 지표가 하락할 수 있음 (상세: [[example-service]] · 근거: [[drawer-2026-12-11-kotlin-kover]]).\n"
        )
        wing_text = (
            "---\ntitle: Example Service\ntype: wing\nwing_type: project\ncreated: 2026-12-11\nupdated: 2026-12-11\nstatus: active\nconfidence: high\ntopic_keywords: [Kotlin, Kover]\n---\n\n"
            "## Decisions\n"
            "- [결정] [[Kotlin]] 버전 업그레이드는 Kover 지원 전까지 보류.\n\n"
            "## Source Evidence\n"
            "- Drawers: [[drawer-2026-12-11-kotlin-kover]]\n"
        )

        # Missing drawer for private-origin evidence must fail
        try:
            wp.build_proposal(
                vault_root=vault, runtime_root=runtime, agent_id="agent-a", candidate_ids=[cid],
                scope="both", mode="new_page",
                targets=[("wiki/entities/Kotlin.md", core_text), ("wiki/wings/example-service.md", wing_text)],
                evidence=ev, today="2026-12-11",
            )
        except wp.promotion.ProposalError as exc:
            assert "drawer" in str(exc)
        else:
            raise AssertionError("private evidence without drawer must fail")

        # Missing 0-hop wing link in core page must fail
        try:
            wp.build_proposal(
                vault_root=vault, runtime_root=runtime, agent_id="agent-a", candidate_ids=[cid],
                scope="both", mode="new_page",
                targets=[
                    ("wiki/entities/Kotlin.md", core_text.replace("[[example-service]]", "project wing")),
                    ("wiki/wings/example-service.md", wing_text),
                ],
                evidence=ev, today="2026-12-11", drawer_slug="kotlin-kover", auto_drawer=True,
            )
        except wp.promotion.ProposalError as exc:
            assert "0-hop" in str(exc)
        else:
            raise AssertionError("scope=both without 0-hop link must fail")

        # Missing epistemic tag must fail
        try:
            wp.build_proposal(
                vault_root=vault, runtime_root=runtime, agent_id="agent-a", candidate_ids=[cid],
                scope="both", mode="new_page",
                targets=[("wiki/entities/Kotlin.md", core_text.replace("[함정] ", "")), ("wiki/wings/example-service.md", wing_text)],
                evidence=ev, today="2026-12-11", drawer_slug="kotlin-kover", auto_drawer=True,
            )
        except wp.promotion.ProposalError as exc:
            assert "epistemic tag" in str(exc)
        else:
            raise AssertionError("missing epistemic tag must fail")

        res = wp.build_proposal(
            vault_root=vault,
            runtime_root=runtime,
            agent_id="agent-a",
            candidate_ids=[cid],
            scope="both",
            mode="new_page",
            targets=[("wiki/entities/Kotlin.md", core_text), ("wiki/wings/example-service.md", wing_text)],
            evidence=ev,
            today="2026-12-11",
            drawer_slug="kotlin-kover",
            auto_drawer=True,
            drawer_title="Kotlin Kover Pitfall Snapshot",
        )
        prop_id = res["proposal"]["proposal_id"]
        assert not (vault / "wiki/entities/Kotlin.md").exists()
        assert not (vault / "wiki/wings/example-service.md").exists()
        assert not (vault / "wiki/drawers/drawer-2026-12-11-kotlin-kover.md").exists()

        wp.promotion.approve_proposal(runtime_root=runtime, proposal_id=prop_id, operator_approved=True, note="ok")
        wp.promotion.apply_proposal(vault_root=vault, runtime_root=runtime, proposal_id=prop_id, operator_approved=True)

        assert (vault / "wiki/entities/Kotlin.md").is_file()
        assert (vault / "wiki/wings/example-service.md").is_file()
        drawer_text = (vault / "wiki/drawers/drawer-2026-12-11-kotlin-kover.md").read_text(encoding="utf-8")
        assert "status: locked" in drawer_text and "type: drawer" in drawer_text
        index_text = (vault / "wiki/index.md").read_text(encoding="utf-8")
        assert "| [[Kotlin]] |" in index_text and "| [[example-service]] |" in index_text
        entities_block = index_text.split("## Entities", 1)[1].split("## Concepts", 1)[0]
        projects_block = index_text.split("### Projects", 1)[1].split("### People", 1)[0]
        assert "| — |" not in entities_block and "| — |" not in projects_block
        log_text = (vault / "wiki/log.md").read_text(encoding="utf-8")
        assert "## 2026-12-11 — PROMOTE | Kotlin, example-service" in log_text
        assert "## 2026-01-01 — INIT" in log_text

        lint_report = lint.lint(vault, 100000, refresh_graph=False)
        assert lint_report["counts"] == {}, lint_report["findings"]

        after = wp.discover_candidates(vault, runtime_root=runtime, agent_id="agent-a")
        assert not any(c["candidate_id"] == cid for c in after["candidates"])


def test_supersede_atomic_decision_sync_and_mark() -> None:
    wp = load("wiki_promote")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        base_vault(vault)
        write(
            vault / "12-shared/memory_decisions.md",
            "---\nupdated: 2026-12-01\n---\n"
            "- 2026-12-01: Use port 8080 for Pinpoint UI. Attribution: user (agent-a). Status: active.\n"
            "- 2026-12-02: Prefer tabs for Makefiles. Attribution: user (agent-a). Status: active.\n",
        )
        write(
            vault / "wiki/wings/example-infra.md",
            "---\ntitle: Example Infra\ntype: wing\nwing_type: project\ncreated: 2026-12-01\nupdated: 2026-12-01\nstatus: active\n---\n\n"
            "## Decisions\n- [결정] Pinpoint UI exposed on :8080.\n",
        )
        idx = (vault / "wiki/index.md").read_text(encoding="utf-8").replace("| — | — | — | — |\n", "| [[example-infra]] | - | active | 2026-12-01 |\n", 1)
        write(vault / "wiki/index.md", idx)

        ev = [("12-shared/memory_decisions.md", 4, "Use port 8080 for Pinpoint UI")]
        # Supersede without History must fail
        try:
            wp.build_proposal(
                vault_root=vault, runtime_root=runtime, agent_id="agent-a", candidate_ids=[],
                scope="project_wing", mode="supersede",
                targets=[("wiki/wings/example-infra.md", "---\ntitle: Example Infra\ntype: wing\nwing_type: project\ncreated: 2026-12-01\nupdated: 2026-12-01\nstatus: active\ntopic_keywords: [Pinpoint]\n---\n\n- [결정] Pinpoint UI moved to :20001.\n")],
                evidence=ev, today="2026-12-11", supersede_decision_line=4, new_decision="Move Pinpoint UI to :20001", by="user",
            )
        except wp.promotion.ProposalError as exc:
            assert "History" in str(exc)
        else:
            raise AssertionError("supersede without History must fail")

        res = wp.build_proposal(
            vault_root=vault, runtime_root=runtime, agent_id="agent-a",
            candidate_ids=[wp.make_candidate_id("decision", "12-shared", "Use port 8080 for Pinpoint UI")],
            scope="project_wing", mode="supersede",
            targets=[(
                "wiki/wings/example-infra.md",
                "---\ntitle: Example Infra\ntype: wing\nwing_type: project\ncreated: 2026-12-01\nupdated: 2026-12-01\nstatus: active\ntopic_keywords: [Pinpoint]\n---\n\n"
                "## Decisions\n- [결정] Pinpoint UI exposed on :20001.\n\n"
                "## History\n- 2026-12-01 ~ 2026-12-11: Formerly exposed on :8080.\n",
            )],
            evidence=ev, today="2026-12-11",
            supersede_decision_line=4, new_decision="Move Pinpoint UI to :20001", by="user",
        )
        prop_id = res["proposal"]["proposal_id"]
        wp.promotion.approve_proposal(runtime_root=runtime, proposal_id=prop_id, operator_approved=True, note="ok")
        wp.promotion.apply_proposal(vault_root=vault, runtime_root=runtime, proposal_id=prop_id, operator_approved=True)

        dec_text = (vault / "12-shared/memory_decisions.md").read_text(encoding="utf-8")
        assert "Status: superseded. Superseded-by: 2026-12-11." in dec_text
        assert "Use port 8080 for Pinpoint UI" in dec_text
        assert "Move Pinpoint UI to :20001. Attribution: user (agent-a). Status: active." in dec_text
        assert "| [[example-infra]] | - | active | 2026-12-11 |" in (vault / "wiki/index.md").read_text(encoding="utf-8")

        # mark dry-run vs --apply requiring MEMORY_OPERATOR_APPROVED=1
        tabs_cid = wp.make_candidate_id("decision", "12-shared", "Prefer tabs for Makefiles")
        dry = wp.mark_state(vault_root=vault, runtime_root=runtime, agent_id="agent-a", candidate_ids=[tabs_cid], status="skipped", scope="memory_only", note="style pref", apply=False, operator_approved=False)
        assert dry["mode"] == "dry-run"
        try:
            wp.mark_state(vault_root=vault, runtime_root=runtime, agent_id="agent-a", candidate_ids=[tabs_cid], status="skipped", scope="memory_only", note="style pref", apply=True, operator_approved=False)
        except wp.promotion.ProposalError:
            pass
        else:
            raise AssertionError("mark --apply must require operator approval")
        applied = wp.mark_state(vault_root=vault, runtime_root=runtime, agent_id="agent-a", candidate_ids=[tabs_cid], status="skipped", scope="memory_only", note="style pref", apply=True, operator_approved=True)
        assert applied["mode"] == "applied"
        after = wp.discover_candidates(vault, runtime_root=runtime, agent_id="agent-a")
        assert not any(c["candidate_id"] == tabs_cid for c in after["candidates"])

        # CLI smoke check
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert wp.main(["candidates", "--vault", str(vault), "--runtime-root", str(runtime), "--agent-id", "agent-a", "--json"]) == 0
        payload = json.loads(out.getvalue())
        assert payload["resolved_count"] == 1
        assert any("Move Pinpoint UI to :20001" in c["text"] for c in payload["candidates"])


def test_index_minimal_gfm_separator_not_overwritten() -> None:
    wp = load("wiki_promote")
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        write(
            vault / "wiki/index.md",
            """---
title: "Wiki Index"
type: domain
created: 2026-01-01
updated: 2026-01-01
status: active
---

## Entities

| File | Type | Domain | Date |
| - | - | - | - |
| — | — | — | — |

## Concepts

| File | Domain | Date |
| - | - | - |
""",
        )
        next_idx = wp._update_index(
            (vault / "wiki/index.md").read_text(encoding="utf-8"),
            [
                ("wiki/entities/Kotlin.md", "entities", {"entity_type": "tool", "domain": "backend"}),
                ("wiki/concepts/Subsequence.md", "concepts", {"domain": "algo"}),
            ],
            "2026-12-11",
        )
        assert "| - | - | - | - |" in next_idx
        assert "| - | - | - |" in next_idx
        assert "| [[Kotlin]] | tool | backend | 2026-12-11 |" in next_idx
        assert "| [[Subsequence]] | algo | 2026-12-11 |" in next_idx


def test_custom_private_root_discovery_and_drawer_enforcement() -> None:
    wp = load("wiki_promote")
    prev_agent = os.environ.get("OBSIDIAN_AGENT_ID")
    prev_priv = os.environ.get("OBSIDIAN_PRIVATE_ROOT")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            runtime = root / "runtime"
            base_vault(vault)
            write(
                vault / "custom-priv-agent/memory_corrections.md",
                "## 2026-12-10 — Custom root pitfall\n- Error: missed path\n- Fix: use OBSIDIAN_PRIVATE_ROOT\n",
            )
            queued_cid = wp.make_candidate_id("done", "agent-x", "2026-12-11|Custom queued item")
            write(
                vault / "custom-priv-agent/wiki-promote-queue.jsonl",
                json.dumps({
                    "candidate_id": queued_cid,
                    "source_kind": "done",
                    "source_path": "custom-priv-agent/memory_active.md",
                    "date": "2026-12-11",
                    "title": "Custom queued item",
                    "text": "Custom queued item",
                    "agent_id": "agent-x",
                }) + "\n",
            )
            os.environ["OBSIDIAN_AGENT_ID"] = "agent-x"
            os.environ["OBSIDIAN_PRIVATE_ROOT"] = "custom-priv-agent"

            res = wp.discover_candidates(vault, runtime_root=runtime, agent_id="agent-x")
            cids = {c["candidate_id"] for c in res["candidates"]}
            corr_cid = wp.make_candidate_id("correction", "agent-x", "2026-12-10|Custom root pitfall")
            assert queued_cid in cids and corr_cid in cids

            wing_text = (
                "---\ntitle: Custom Priv Wing\ntype: wing\nwing_type: project\ncreated: 2026-12-11\nupdated: 2026-12-11\nstatus: active\ntopic_keywords: [OBSIDIAN_PRIVATE_ROOT, Custom root]\n---\n\n"
                "## Decisions\n- [함정] Honor OBSIDIAN_PRIVATE_ROOT [[drawer-2026-12-11-priv]].\n"
            )
            ev = [("custom-priv-agent/memory_corrections.md", 1, "## 2026-12-10 — Custom root pitfall")]
            try:
                wp.build_proposal(
                    vault_root=vault,
                    runtime_root=runtime,
                    agent_id="agent-x",
                    candidate_ids=[corr_cid],
                    scope="project_wing",
                    mode="new_page",
                    targets=[("wiki/wings/custom-wing.md", wing_text)],
                    evidence=ev,
                    today="2026-12-11",
                )
            except wp.promotion.ProposalError as exc:
                assert "drawer" in str(exc)
            else:
                raise AssertionError("custom private_root evidence must require a locked drawer")

            prop = wp.build_proposal(
                vault_root=vault,
                runtime_root=runtime,
                agent_id="agent-x",
                candidate_ids=[corr_cid],
                scope="project_wing",
                mode="new_page",
                targets=[("wiki/wings/custom-wing.md", wing_text)],
                evidence=ev,
                today="2026-12-11",
                drawer_slug="priv",
                auto_drawer=True,
            )["proposal"]
            wp.promotion.approve_proposal(runtime_root=runtime, proposal_id=prop["proposal_id"], operator_approved=True, note="ok")
            wp.promotion.apply_proposal(vault_root=vault, runtime_root=runtime, proposal_id=prop["proposal_id"], operator_approved=True)
            assert (vault / "wiki/drawers/drawer-2026-12-11-priv.md").is_file()
    finally:
        if prev_agent is None:
            os.environ.pop("OBSIDIAN_AGENT_ID", None)
        else:
            os.environ["OBSIDIAN_AGENT_ID"] = prev_agent
        if prev_priv is None:
            os.environ.pop("OBSIDIAN_PRIVATE_ROOT", None)
        else:
            os.environ["OBSIDIAN_PRIVATE_ROOT"] = prev_priv


def test_concurrent_state_ledger_append_and_mark_lock() -> None:
    wp = load("wiki_promote")
    vlock = load("vault_lock")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        base_vault(vault)
        write(
            vault / "12-shared/memory_decisions.md",
            "- 2026-12-11: Rule A for wiki. Status: active.\n- 2026-12-11: Rule B for skip. Status: active.\n",
        )
        cid_a = wp.make_candidate_id("decision", "12-shared", "Rule A for wiki")
        cid_b = wp.make_candidate_id("decision", "12-shared", "Rule B for skip")
        prop = wp.build_proposal(
            vault_root=vault,
            runtime_root=runtime,
            agent_id="agent-a",
            candidate_ids=[cid_a],
            scope="project_wing",
            mode="new_page",
            targets=[(
                "wiki/wings/concurrent-wing.md",
                "---\ntitle: Concurrent\ntype: wing\nwing_type: project\ncreated: 2026-12-11\nupdated: 2026-12-11\nstatus: active\ntopic_keywords: [Rule A]\n---\n\n- [결정] Rule A.\n",
            )],
            evidence=[("12-shared/memory_decisions.md", 1, "Rule A for wiki")],
            today="2026-12-11",
        )["proposal"]

        # Concurrent mark --apply changes 12-shared/wiki_promote_state.jsonl before proposal A applies
        wp.mark_state(
            vault_root=vault,
            runtime_root=runtime,
            agent_id="agent-b",
            candidate_ids=[cid_b],
            status="skipped",
            scope="memory_only",
            note="concurrent mark",
            apply=True,
            operator_approved=True,
        )

        # Proposal A still applies cleanly and preserves both rows in append-only ledger
        wp.promotion.approve_proposal(runtime_root=runtime, proposal_id=prop["proposal_id"], operator_approved=True, note="ok")
        wp.promotion.apply_proposal(vault_root=vault, runtime_root=runtime, proposal_id=prop["proposal_id"], operator_approved=True)
        rows = [
            json.loads(line)
            for line in (vault / "12-shared/wiki_promote_state.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert [r["candidate_id"] for r in rows] == [cid_b, cid_a], rows

        # Active external vault_lock lease on wiki-promote-state blocks mark_state --apply
        vlock.acquire(vault, "wiki-promote-state", agent_id="other-agent", device_id="other-dev", apply=True)
        try:
            wp.mark_state(
                vault_root=vault,
                runtime_root=runtime,
                agent_id="agent-a",
                candidate_ids=["wp-deadbeef0000"],
                status="deferred",
                scope="memory_only",
                note="should fail while locked",
                apply=True,
                operator_approved=True,
            )
        except wp.promotion.ProposalError as exc:
            assert "locked" in str(exc)
        else:
            raise AssertionError("mark_state --apply must fail while another owner holds wiki-promote-state lock")
        finally:
            vlock.release(vault, "wiki-promote-state", agent_id="other-agent", device_id="other-dev", apply=True)


def test_resolve_private_root_rejects_shared_and_cross_agent_env_hijack() -> None:
    wp = load("wiki_promote")
    utils = load("_operator_utils")
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        vault.mkdir()
        try:
            utils.resolve_private_root(vault, "shared")
        except ValueError as exc:
            assert "shared" in str(exc)
        else:
            raise AssertionError("resolve_private_root('shared') must fail")

        try:
            wp._validate_agent_id("shared")
        except wp.promotion.ProposalError as exc:
            assert "shared" in str(exc)
        else:
            raise AssertionError("_validate_agent_id('shared') must fail")

        old_priv = os.environ.get("OBSIDIAN_PRIVATE_ROOT")
        old_aid = os.environ.pop("OBSIDIAN_AGENT_ID", None)
        os.environ["OBSIDIAN_PRIVATE_ROOT"] = "12-alice"
        try:
            resolved = utils.resolve_private_root(vault, "bob")
            assert resolved == (vault / "12-bob").resolve(), resolved
        finally:
            if old_priv is None:
                os.environ.pop("OBSIDIAN_PRIVATE_ROOT", None)
            else:
                os.environ["OBSIDIAN_PRIVATE_ROOT"] = old_priv
            if old_aid is not None:
                os.environ["OBSIDIAN_AGENT_ID"] = old_aid


def _wing(title: str, keywords_line: str, body: str) -> str:
    return (
        f"---\ntitle: {title}\ntype: wing\nwing_type: project\ncreated: 2026-12-11\nupdated: 2026-12-11\nstatus: active\n"
        f"{keywords_line}---\n\n{body}"
    )


def _entity(title: str, body: str, folder_type: str = "entity") -> str:
    return f"---\ntitle: {title}\ntype: {folder_type}\ncreated: 2026-12-11\nupdated: 2026-12-11\nstatus: active\n---\n\n{body}"


def test_one_topic_per_drawer_blocks_mixed_promotions() -> None:
    """Replays the 2026-12-11 (two wings + unrelated evidence) and 2026-12-12 (unbridged core page) jumbles."""
    wp = load("wiki_promote")
    lint = load("wiki_lint")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vault = root / "vault"
        runtime = root / "runtime"
        base_vault(vault)
        write(
            vault / "12-shared/memory_decisions.md",
            "- 2026-12-11: 사내 k3s 공용 PostgreSQL(postgres-k8s) 운영 표준 확정(OPS-15). Status: active.\n"
            "- 2026-12-11: 신제품 기술 스택은 Kotlin + Spring Boot + PostgreSQL 까지만 확정. Status: active.\n"
            "- 2026-12-11: Jira 티켓은 jira-ticket 스킬로 만들고 보드 배치를 검증한다. Status: active.\n",
        )
        k3s_ev = ("12-shared/memory_decisions.md", 1, "- 2026-12-11: 사내 k3s 공용 PostgreSQL(postgres-k8s) 운영 표준 확정(OPS-15)")
        b2b_ev = ("12-shared/memory_decisions.md", 2, "신제품 기술 스택은 Kotlin + Spring Boot + PostgreSQL 까지만 확정")
        jira_ev = ("12-shared/memory_decisions.md", 3, "Jira 티켓은 jira-ticket 스킬로 만들고 보드 배치를 검증한다")
        k3s_kw = 'topic_keywords: [k3s, postgres-k8s, "OPS-15"]\n'
        k3s_wing = _wing(
            "K3s Infra",
            k3s_kw,
            "## Decisions\n- [결정] postgres-k8s 운영 표준 (OPS-15).\n\n## Source Evidence\n- Drawers: [[drawer-2026-12-11-k3s-postgres]]\n",
        )
        b2b_wing = _wing(
            "New Product",
            "topic_keywords: [신제품]\n",
            "## Decisions\n- [결정] 신제품 확정 스택.\n\n## Source Evidence\n- Drawers: [[drawer-2026-12-11-k3s-postgres]]\n",
        )
        pg = _entity("PostgreSQL", "- [실측] 공용 PostgreSQL 운영 (상세: [[wing-k3s]] · 근거: [[drawer-2026-12-11-k3s-postgres]])\n")
        kotlin = _entity("Kotlin", "- [함정] JdbcClient.single() NULL 컬럼 [[drawer-2026-12-11-k3s-postgres]]\n")

        def propose(**kw):
            base = dict(vault_root=vault, runtime_root=runtime, agent_id="agent-a", candidate_ids=[], today="2026-12-11")
            base.update(kw)
            return wp.build_proposal(**base)

        def rejects(fragment: str, **kw) -> str:
            try:
                propose(**kw)
            except wp.promotion.ProposalError as exc:
                assert fragment in str(exc), str(exc)
                return str(exc)
            raise AssertionError(f"expected a rejection containing {fragment!r}")

        # 1. Two wings in one proposal (the 2026-12-11 jumble) are rejected before any drawer is written.
        rejects(
            "at most one wiki/wings page", scope="project_wing", mode="new_page",
            targets=[("wiki/wings/wing-k3s.md", k3s_wing), ("wiki/wings/wing-product.md", b2b_wing)],
            evidence=[k3s_ev, b2b_ev, jira_ev], drawer_slug="k3s-postgres", auto_drawer=True,
        )
        # 2. One wing, but evidence from other topics: each off-topic line is named.
        msg = rejects(
            "outside the topic of [[wing-k3s]]", scope="project_wing", mode="new_page",
            targets=[("wiki/wings/wing-k3s.md", k3s_wing)], evidence=[k3s_ev, b2b_ev, jira_ev],
            drawer_slug="k3s-postgres", auto_drawer=True,
        )
        assert "memory_decisions.md:2" in msg and "memory_decisions.md:3" in msg and "memory_decisions.md:1," not in msg
        # 3. A wing has to declare its topic.
        rejects(
            "must declare topic_keywords", scope="project_wing", mode="new_page",
            targets=[("wiki/wings/wing-k3s.md", k3s_wing.replace(k3s_kw, ""))], evidence=[k3s_ev],
        )
        # 4. Free-text drawer content cannot smuggle another topic in.
        rejects(
            "would mix topics", scope="project_wing", mode="new_page",
            targets=[("wiki/wings/wing-k3s.md", k3s_wing)], evidence=[k3s_ev],
            drawer_slug="k3s-postgres", auto_drawer=True,
            drawer_summary="- [결정] postgres-k8s 운영 표준\n- [결정] 신제품 스택 확정",
        )
        # 5. scope=both with a core page that is not about the wing (the 2026-12-12 case).
        rejects(
            "in every core wiki target (missing in: Kotlin)", scope="both", mode="new_page",
            targets=[("wiki/entities/PostgreSQL.md", pg), ("wiki/entities/Kotlin.md", kotlin), ("wiki/wings/wing-k3s.md", k3s_wing)],
            evidence=[k3s_ev], drawer_slug="k3s-postgres", auto_drawer=True,
        )
        # 6. --topic-keyword cannot widen a wing's topic.
        rejects(
            "only applies to drawers without a wing", scope="project_wing", mode="new_page",
            targets=[("wiki/wings/wing-k3s.md", k3s_wing)], evidence=[k3s_ev],
            drawer_slug="k3s-postgres", auto_drawer=True, topic_keywords=["Jira"],
        )
        # 7. The wing of a drawer must link it.
        rejects(
            "must link [[drawer-2026-12-11-k3s-postgres]]", scope="both", mode="new_page",
            targets=[("wiki/entities/PostgreSQL.md", pg), ("wiki/wings/wing-k3s.md", k3s_wing.replace("- Drawers: [[drawer-2026-12-11-k3s-postgres]]\n", "-\n"))],
            evidence=[k3s_ev], drawer_slug="k3s-postgres", auto_drawer=True,
        )

        # 8. A single-topic proposal passes: the drawer is bound to exactly that wing and keeps clean bullets.
        prop = propose(
            scope="both", mode="new_page",
            targets=[("wiki/entities/PostgreSQL.md", pg), ("wiki/wings/wing-k3s.md", k3s_wing)],
            evidence=[k3s_ev], drawer_slug="k3s-postgres", auto_drawer=True,
        )["proposal"]
        drawer_text = next(c for c in prop["changes"] if c["target_path"] == "wiki/drawers/drawer-2026-12-11-k3s-postgres.md")["new_text"]
        assert 'wing_target: "wiki/wings/wing-k3s.md"' in drawer_text
        assert 'wings_updated: ["wing-k3s"]' in drawer_text
        assert 'topic_keywords: ["k3s", "postgres-k8s", "OPS-15"]' in drawer_text
        assert "- - " not in drawer_text and "- 2026-12-11: 사내 k3s 공용" in drawer_text
        wp.promotion.approve_proposal(runtime_root=runtime, proposal_id=prop["proposal_id"], operator_approved=True, note="ok")
        wp.promotion.apply_proposal(vault_root=vault, runtime_root=runtime, proposal_id=prop["proposal_id"], operator_approved=True)
        report = lint.lint(vault, 100000, refresh_graph=False)
        assert not {"mixed_drawers", "drawer_wing_bridge_missing", "drawer_off_topic_items", "wing_topic_keywords_missing"} & set(report["counts"]), report["findings"]

        # 9. That drawer cannot be reused by, or linked from, another wing ...
        rejects(
            "belongs to wing(s) wing-k3s", scope="project_wing", mode="new_page",
            targets=[("wiki/wings/wing-product.md", b2b_wing)], evidence=[b2b_ev], drawer_slug="drawer-2026-12-11-k3s-postgres",
        )
        rejects(
            "which belongs to wing wing-k3s", scope="project_wing", mode="new_page",
            targets=[("wiki/wings/wing-product.md", b2b_wing)], evidence=[b2b_ev],
        )
        # ... and a core page citing it must carry the 0-hop [[wing-k3s]] bridge.
        rejects(
            "without the 0-hop link [[wing-k3s]]", scope="core_wiki", mode="new_page",
            targets=[("wiki/entities/Kotlin.md", kotlin)], evidence=[k3s_ev],
        )

        # 10. Private evidence must be frozen in this topic's drawer, not just "some linked drawer".
        write(vault / "12-agent-a/memory_active.md", "---\nupdated: 2026-12-11\n---\n\n## Recently Done\n- 2026-12-11: k3s postgres-k8s 백업 CronJob 검증 완료\n")
        done_ev = ("12-agent-a/memory_active.md", 6, "k3s postgres-k8s 백업 CronJob 검증 완료")
        wing_now = (vault / "wiki/wings/wing-k3s.md").read_text(encoding="utf-8")
        additive = wing_now.replace("## Source Evidence", "- [실측] postgres-k8s 백업 검증.\n\n## Source Evidence")
        rejects(
            "not frozen in any linked drawer of this topic", scope="project_wing", mode="additive",
            targets=[("wiki/wings/wing-k3s.md", additive)], evidence=[done_ev],
        )
        with_backup = additive.replace(
            "- Drawers: [[drawer-2026-12-11-k3s-postgres]]",
            "- Drawers: [[drawer-2026-12-11-k3s-postgres]] · [[drawer-2026-12-11-k3s-backup]]",
        )
        ok = propose(scope="project_wing", mode="additive", targets=[("wiki/wings/wing-k3s.md", with_backup)], evidence=[done_ev], drawer_slug="k3s-backup", auto_drawer=True)
        assert ok["proposal"]["metadata"]["drawer"] == "wiki/drawers/drawer-2026-12-11-k3s-backup.md"

        # 11. --drawer-file: another wing's binding or keywords are rejected; binding and evidence are filled in.
        with_notes = with_backup.replace("k3s-backup", "k3s-notes")
        file_text = (
            "---\ntitle: K3s backup notes\ntype: drawer\ncreated: 2026-12-11\nupdated: 2026-12-11\nstatus: locked\n"
            "wing_target: \"wiki/wings/wing-product.md\"\n---\n\n## Discoveries & Insights\n- [실측] postgres-k8s 백업 검증\n\n## Source Evidence\n- Related raw source:\n"
        )
        rejects(
            "is bound to another wing (wing-product)", scope="project_wing", mode="additive",
            targets=[("wiki/wings/wing-k3s.md", with_notes)], evidence=[done_ev], drawer_slug="k3s-notes", drawer_text=file_text,
        )
        unbound = file_text.replace('wing_target: "wiki/wings/wing-product.md"\n', "")
        rejects(
            "must equal the topic_keywords", scope="project_wing", mode="additive",
            targets=[("wiki/wings/wing-k3s.md", with_notes)], evidence=[done_ev], drawer_slug="k3s-notes",
            drawer_text=unbound.replace("status: locked\n", "status: locked\ntopic_keywords:\n  - Jira\n"),
        )
        notes = propose(
            scope="project_wing", mode="additive", targets=[("wiki/wings/wing-k3s.md", with_notes)], evidence=[done_ev],
            drawer_slug="k3s-notes", drawer_text=unbound,
        )["proposal"]
        notes_text = next(c for c in notes["changes"] if c["target_path"] == "wiki/drawers/drawer-2026-12-11-k3s-notes.md")["new_text"]
        assert 'wing_target: "wiki/wings/wing-k3s.md"' in notes_text and 'wings_updated: ["wing-k3s"]' in notes_text
        assert "- Related raw source:\n- `12-agent-a/memory_active.md` (line 6): k3s postgres-k8s 백업 CronJob 검증 완료\n" in notes_text

        # 12. A drawer without a wing backs exactly one core page and declares its own topic.
        write(
            vault / "12-agent-a/memory_corrections.md",
            "## 2026-12-12 — JdbcClient single NULL\n- Error: Kotlin JdbcClient.single() failed on a NULL column\n- Fix: use optional()\n",
        )
        corr_ev = ("12-agent-a/memory_corrections.md", 2, "Kotlin JdbcClient.single() failed on a NULL column")
        kotlin_core = kotlin.replace("drawer-2026-12-11-k3s-postgres", "drawer-2026-12-11-kotlin-jdbc")
        spring = _entity("Spring Kotlin", "- [함정] JdbcClient NULL [[drawer-2026-12-11-kotlin-jdbc]]\n", "concept")
        rejects(
            "must declare its topic", scope="core_wiki", mode="new_page",
            targets=[("wiki/entities/Kotlin.md", kotlin_core)], evidence=[corr_ev], drawer_slug="kotlin-jdbc", auto_drawer=True,
        )
        rejects(
            "may back only one core wiki page", scope="core_wiki", mode="new_page",
            targets=[("wiki/entities/Kotlin.md", kotlin_core), ("wiki/concepts/Spring Kotlin.md", spring)],
            evidence=[corr_ev], drawer_slug="kotlin-jdbc", auto_drawer=True, topic_keywords=["JdbcClient"],
        )
        rejects(
            "would mix topics", scope="core_wiki", mode="new_page",
            targets=[("wiki/entities/Kotlin.md", kotlin_core)], evidence=[corr_ev, k3s_ev],
            drawer_slug="kotlin-jdbc", auto_drawer=True, topic_keywords=["JdbcClient"],
        )
        core_prop = propose(
            scope="core_wiki", mode="new_page", targets=[("wiki/entities/Kotlin.md", kotlin_core)], evidence=[corr_ev],
            drawer_slug="kotlin-jdbc", auto_drawer=True, topic_keywords=["JdbcClient", "jdbcclient"],
        )["proposal"]
        core_drawer = next(c for c in core_prop["changes"] if c["target_path"].startswith("wiki/drawers/"))["new_text"]
        assert 'wing_target: ""' in core_drawer and "wings_updated: []" in core_drawer and 'topic_keywords: ["JdbcClient"]' in core_drawer

        # The CLI wires --topic-keyword (repeatable) through to the drawer.
        replacement = root / "kotlin-core.md"
        replacement.write_text(kotlin_core, encoding="utf-8")
        cli_args = [
            "propose", "--vault", str(vault), "--runtime-root", str(runtime), "--agent-id", "agent-a",
            "--scope", "core_wiki", "--mode", "new_page", "--target", "wiki/entities/Kotlin.md", "--replacement", str(replacement),
            "--evidence", f"{corr_ev[0]}:{corr_ev[1]}:{corr_ev[2]}", "--drawer-slug", "kotlin-jdbc", "--auto-drawer", "--today", "2026-12-11",
        ]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            assert wp.main(cli_args) == 2
        assert "must declare its topic" in err.getvalue(), err.getvalue()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert wp.main([*cli_args, "--topic-keyword", "JdbcClient", "--topic-keyword", "Kotlin"]) == 0
        cli_drawer = next(c for c in json.loads(out.getvalue())["proposal"]["changes"] if c["target_path"].startswith("wiki/drawers/"))["new_text"]
        assert 'topic_keywords: ["JdbcClient", "Kotlin"]' in cli_drawer

        # 13. Candidates are grouped by wing topic so agents can split proposals per wing.
        cands = wp.discover_candidates(vault, runtime_root=runtime, agent_id="agent-a")["candidates"]
        k3s_c = next(c for c in cands if c["source_kind"] == "decision" and "postgres-k8s" in c["text"])
        b2b_c = next(c for c in cands if c["source_kind"] == "decision" and "신제품" in c["text"])
        assert k3s_c["topic_wings"] == ["wiki/wings/wing-k3s.md"] and b2b_c["topic_wings"] == []

        # 14. A drawer named in a successor's `supersedes` is retired history: no reuse, no new links.
        write(
            vault / "wiki/drawers/drawer-2026-12-14-k3s-postgres-v2.md",
            "---\ntitle: v2\ntype: drawer\ncreated: 2026-12-14\nupdated: 2026-12-14\nstatus: locked\n"
            'wing_target: "wiki/wings/wing-k3s.md"\nwings_updated: ["wing-k3s"]\nsupersedes: ["[[drawer-2026-12-11-k3s-postgres]]"]\n---\n\n'
            "## Discoveries & Insights\n- k3s postgres-k8s\n",
        )
        rejects(
            "is superseded", scope="project_wing", mode="additive",
            targets=[("wiki/wings/wing-k3s.md", additive)], evidence=[k3s_ev], drawer_slug="drawer-2026-12-11-k3s-postgres",
        )
        rejects(
            "a superseded drawer kept as history", scope="core_wiki", mode="new_page",
            targets=[("wiki/entities/Kotlin.md", kotlin.replace("[[drawer-", "[[wing-k3s]] [[drawer-"))], evidence=[k3s_ev],
        )


def test_frontmatter_list_and_topic_matching_helpers() -> None:
    utils = load("_operator_utils")
    text = (
        "---\ntitle: X\ntopic_keywords: [\"PR #26\", k3s]\nwings_updated:\n  - \"wiki/wings/a.md\"\n  - b\n"
        "wing_target: \"[[c]]\"\nblank:\n---\n\nbody\n"
    )
    assert utils.frontmatter_list(text, "topic_keywords") == ["PR #26", "k3s"]
    assert utils.frontmatter_list(text, "wings_updated") == ["wiki/wings/a.md", "b"]
    assert utils.frontmatter_list(text, "blank") == [] and utils.frontmatter_list(text, "missing") == []
    assert utils.frontmatter_list("---\nk: a, b\n---\n", "k") == ["a", "b"]
    assert utils.drawer_bound_wings(text) == {"a", "b", "c"}
    assert utils.matched_topic_keywords("Deploy  K3S   cluster", ["k3s cluster", "kafka"]) == ["k3s cluster"]
    assert utils.invalid_topic_keywords(["a", " b ", "ok"]) == ["a", " b "]
    drawer = (
        "---\ntype: drawer\n---\n\n## Session Context\n- **Agent:** off topic\n\n## Discoveries & Insights\n"
        "- [실측] k3s fact\n  continued without keyword\n- off topic item\n\n## Source Evidence\n"
        "- `12-shared/k3s.md` (line 3): unrelated quote\n- Related raw source:\n"
    )
    assert utils.off_topic_drawer_items(drawer, ["k3s"]) == [(11, "off topic item"), (14, "unrelated quote")]

    wp = load("wiki_promote")
    frozen = "- `12-shared/memory_decisions.md` (line 254): x\n- see 12-agent/memory_active.md:32\n"
    assert wp._drawer_contains_evidence(frozen, "12-shared/memory_decisions.md", 254)
    assert not wp._drawer_contains_evidence(frozen, "12-shared/memory_decisions.md", 25)
    assert wp._drawer_contains_evidence(frozen, "12-agent/memory_active.md", 32)
    assert not wp._drawer_contains_evidence(frozen, "12-agent/memory_active.md", 3)


if __name__ == "__main__":
    test_candidate_discovery_sources_and_all_agents()
    test_tiered_identifier_sanitization_and_secret_blocking()
    test_scope_both_drawer_zero_hop_index_log_and_zero_lint_findings()
    test_supersede_atomic_decision_sync_and_mark()
    test_index_minimal_gfm_separator_not_overwritten()
    test_custom_private_root_discovery_and_drawer_enforcement()
    test_concurrent_state_ledger_append_and_mark_lock()
    test_resolve_private_root_rejects_shared_and_cross_agent_env_hijack()
    test_one_topic_per_drawer_blocks_mixed_promotions()
    test_frontmatter_list_and_topic_matching_helpers()
    print("wiki_promote tests passed")
