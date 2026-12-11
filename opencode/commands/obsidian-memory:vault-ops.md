---
description: Obsidian memory vault operator tools — bridge / lessons / decisions / qualify / tower
---

Target: $ARGUMENTS (bridge | lessons | decisions | qualify | tower; if empty, show the table below and let the user choose)

All run via `memory_op` (the plugin passes this agent's id automatically). Default is **read-only/dry-run or runtime-local proposal** — canonical writes requiring `--apply`, `--mark`, or `MEMORY_OPERATOR_APPROVED=1` only after user approval.

| Purpose | Call |
|---|---|
| Cross-layer breaks (raw→converted→summary→domain→graph, correction→lesson, draft→active) | `memory_op` bridge_health `--status` |
| Lesson candidates from corrections | `memory_op` lesson_review_board · lesson_lint |
| Decision candidates → shared decision / synthesis / lesson routing | `memory_op` decision_review_board (`--mark ID --status accepted` with `approved=true` only after approval) |
| Retrieval quality (QUALIFY) | `memory_op` retrieval_eval `query --query "..."` · `export-baseline` / `replay` (with `approved=true` + `--apply` after approval) |
| Branch/work deadline hand-off | `memory_op` branch_close_pack `--md` |
| Pre-git-push check | `memory_op` release_status `--repo <path>` |
| Command/safety-level listing | `memory_op` operation_registry |
| RAW inbox triage / import / PDF backlog | `memory_op` inbox_triage · raw_inbox_import `plan` (`apply --apply` with `approved=true` after approval) · pdf_conversion_plan `--no-hash` |
| Provenance and pre-commit RAW guard | `memory_op` raw_provenance `--no-hash` · git_raw_guard |
| All release gates (check-all) and next checks | `memory_op` memory_gates `check-all --no-hash` · next_best_tests |
| Drawer→wing and graph link review | `memory_op` compile_drawers `list` · graph_review `list` (`mark`/`propose` with `approved=true` after approval) |
| Distill memory into Core Wiki + wings + locked drawers | `memory_wiki_promote` action=`candidates` / `propose` / `mark` (`approved=true` for `--apply`) |
| Session drafts, prerequisites, script hygiene | `memory_op` session_registry · operator_readiness · script_auditor |
| Cross-device handoff lease (sync-file) | `memory_op` vault_lock `list` · `verify --name handoff:<id>` |
| Opt-in auto-apply (config `autoApply`) | `memory_op` auto_apply `plan` · `audit` · `rollback --proposal-id P` with `approved=true` after approval |

Rules:
- Results are advisory. Do not auto-fix canonical memory as reports instruct. The only automatic canonical writes come from the user-enabled `autoApply` policy (`auto_apply.py`), which is audited and reversible.
- Introducing a new retrieval/context layer follows the QUALIFY order (golden set → baseline → gap report → minimal read-only trial): **no measured failure, no new layer.**
- Reports and review-state are private in nature — never push them to public repositories.
- Vault structure / shared script install & update (setup): `memory_setup` (dry-run first, then `apply=true`; `updateTools=true` replaces shared *.py tools and affects every agent, so only after user approval). This plugin works on its own; it never needs the Claude Code plugin.
- Write vault entries and respond to the user in the configured language (`Language:` line of the memory context).
