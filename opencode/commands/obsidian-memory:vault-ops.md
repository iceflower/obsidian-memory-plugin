---
description: Obsidian memory vault operator tools — bridge / lessons / decisions / qualify / tower
---

Target: $ARGUMENTS (bridge | lessons | decisions | qualify | tower; if empty, show the table below and let the user choose)

All run via `memory_op` (the plugin passes this agent's id automatically). Default is **read-only/dry-run or runtime-local proposal** — canonical writes requiring `--apply`, `--mark`, or `MEMORY_OPERATOR_APPROVED=1` only after user approval.

| Purpose | Call |
|---|---|
| Cross-layer breaks (raw→converted→summary→domain→graph, correction→lesson, draft→active) | `memory_op` bridge_health `--status` |
| Lesson candidates from corrections | `memory_op` lesson_review_board · lesson_lint |
| Decision candidates → shared decision / synthesis / lesson routing | `memory_op` decision_review_board (`--mark ID --status accepted` only after approval) |
| Retrieval quality (QUALIFY) | `memory_op` retrieval_eval `query --query "..."` · `export` / `replay` |
| Branch/work deadline hand-off | `memory_op` branch_close_pack `--md` |
| Pre-git-push check | `memory_op` release_status `--repo <path>` |
| Command/safety-level listing | `memory_op` operation_registry |

Rules:
- Results are advisory. Do not auto-fix canonical memory as reports instruct.
- Introducing a new retrieval/context layer follows the QUALIFY order (golden set → baseline → gap report → minimal read-only trial): **no measured failure, no new layer.**
- Reports and review-state are private in nature — never push them to public repositories.
- Vault structure / shared script install & update (setup): `memory_setup` (dry-run first, then `apply=true`; `updateTools=true` replaces shared *.py tools and affects every agent, so only after user approval). This plugin works on its own; it never needs the Claude Code plugin.
- Write vault entries and respond to the user in the configured language (`Language:` line of the memory context).
