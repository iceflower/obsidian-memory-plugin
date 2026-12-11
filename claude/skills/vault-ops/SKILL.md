---
name: vault-ops
description: Operator tools for the Obsidian memory vault — bridge health (gaps between layers), lesson/decision review (mistakes→lessons, promoting decision candidates), retrieval quality (QUALIFY), release/branch close checks (TOWER), vault setup and tool updates. Use for "memory health", "review lessons/decisions", "vault setup", "update tools", "메모리 건강 상태", "교훈 정리", "결정 리뷰", "검색 품질", "vault setup", "도구 업데이트".
argument-hint: "[bridge|lessons|decisions|qualify|tower|setup]"
---

# Vault Operator Tools

Run everything as `CLI op <name> [args]` (the CLI sets `OBSIDIAN_AGENT_ID` to the configured agentId). Default is a **read-only/dry-run or runtime-local proposal** — canonical writes that need `--apply`, `--mark`, or `MEMORY_OPERATOR_APPROVED=1` only after user approval.

| Purpose | Command | Reference |
|---|---|---|
| Gaps between layers (raw→converted→summary→domain→graph, correction→lesson, draft→active) | `CLI op bridge_health --status` | references/bridge-health.md |
| Lesson candidates from corrections | `CLI op lesson_review_board` · `CLI op lesson_lint` | workflow-discipline.md |
| Route decision candidates → shared decision / synthesis / lesson | `CLI op decision_review_board` (`--mark ID --status accepted` after approval) | workflow-discipline.md |
| Retrieval quality (QUALIFY) | `CLI op retrieval_eval query --query "..."` · `export-baseline`/`replay` | memory-qualification.md |
| Branch/work close handoff | `CLI op branch_close_pack --md` | workflow-discipline.md |
| Pre-`git push` check | `CLI op release_status --repo <path>` | release-safety.md |
| Command and safety-level registry | `CLI op operation_registry` | operator-runtime.md |
| Proposal review/approve/apply | `CLI op promotion show/approve/apply/reject` | promotion-workflows.md |
| Wiki reconcile and memory consolidation | `CLI op wiki_reconcile candidates` · `CLI op memory_consolidate ... --source <draft-or-drawer>` | promotion-workflows.md |
| Distill memory into Core Wiki + wings + locked drawers | `CLI promote candidates [--all-agents]` · `CLI promote propose ...` · `CLI promote mark ...` | promotion-workflows.md |
| Scoped approved-memory recall | `CLI recall "<query>" --cwd . --json` | promotion-workflows.md |
| Shared activity and multimodal ingest | `CLI op memory_activity ...` · `CLI op multimodal_ingest ... --allow <root>` | promotion-workflows.md |
| RAW inbox triage / import / PDF backlog | `CLI op inbox_triage` · `CLI op raw_inbox_import plan` (`apply --apply` after approval) · `CLI op pdf_conversion_plan --no-hash` | operator-runtime.md |
| Provenance and pre-commit RAW guard | `CLI op raw_provenance [--no-hash]` · `CLI op git_raw_guard` | release-safety.md |
| All release gates at once (check-all) and next checks | `CLI gates [--no-hash]` · `CLI op next_best_tests` | release-safety.md |
| Drawer→wing and graph link review | `CLI op compile_drawers list` · `CLI op graph_review list` (`mark`/`propose` after approval) | promotion-workflows.md |
| Session drafts, prerequisites, script hygiene | `CLI op session_registry` · `CLI op operator_readiness` · `CLI op script_auditor` | operator-runtime.md |
| Cross-device handoff lease (sync-file) | `CLI op vault_lock list` · `CLI op vault_lock verify --name handoff:<id>` | promotion-workflows.md |
| Opt-in auto-apply (config `autoApply`) | `CLI auto-apply plan` · `CLI auto-apply audit` · `rollback --proposal-id P` after approval | promotion-workflows.md |
| Install/update vault structure and tools (also registers this agent in `12-shared/memory_routing.json`) | `CLI setup` → `CLI setup --apply [--update-tools]` | setup.md |

Rules:
- Output is advisory. Never auto-edit canonical files because a report says so. The only automatic canonical writes come from the user-enabled `autoApply` policy (`auto_apply.py`), which is audited and reversible.
- Adding a new retrieval/context layer follows QUALIFY (golden set → baseline → gap report → minimal read-only trial): **no measured failure, no new layer.**
- Reports and review-state are private — never push them to public repos.
- If a plugin update changes scripts, `CLI setup` shows `differs` → tell the user and run `--update-tools`.

references: `../obsidian-memory/references/`
