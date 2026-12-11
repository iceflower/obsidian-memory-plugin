---
description: Promote durable decisions, corrections, lessons, and work discoveries from agent memory into the LLM Wiki
---

Target: $ARGUMENTS
(Optional: pass `--all-agents` to scan other `12-*/` folders read-only, `--include-drafts` to include unreviewed session drafts.)

1. First `memory_read` path `wiki/AGENTS.md` (especially `PROMOTE`), then call `memory_wiki_promote` action=`candidates` (pass `allAgents=true` / `includeDrafts=true` as requested).
2. Triage each candidate into four buckets:
   - `core_wiki`: universal technical facts or tool pitfalls → `wiki/entities/`, `wiki/concepts/`, or `wiki/synthesis/`. **Generalize** internal IPs, `*.ts.net` hosts, and emails before writing here.
   - `project_wing`: project-, repo-, or environment-specific decisions & deployment context → `wiki/wings/<slug>.md`.
   - `both`: update Core Wiki AND `wiki/wings/`, adding a 1-line summary + `[[<wing-stem>]]` link inside the Core Wiki page (`0-hop` bridge).
   - `memory_only`: agent workflow/style habits or trivial chores → prepare `memory_wiki_promote` action=`mark` args=`"--candidate-id <id> --status skipped --scope memory_only --note \"...\""`.
3. Add epistemic tags (`[실측]`, `[함정]`, `[결정]`) to promoted wiki lines. Never include secrets. If any evidence path is under private `12-<agentId>/` (not `12-shared/`), freeze a locked `wiki/drawers/drawer-YYYY-MM-DD-<slug>.md` (`--drawer-slug ... --auto-drawer` or `--drawer-file ...`) and link `[[drawer-...]]` from the target page.
4. Build the proposal with `memory_wiki_promote` action=`propose` (using `--mode supersede --supersede-decision-line <N>` when replacing an existing decision in `12-shared/memory_decisions.md`).
5. Inspect with `memory_op` name=`promotion` args=`"show --runtime-root <runtime> --proposal-id <prop_id>"`. Only after user approval, run `memory_op` (`promotion approve`/`apply`) or `memory_wiki_promote` (`action=mark` with `--apply` and `approved=true`) — unless `autoApply` handles additive-only additions.
6. Run `memory_wiki_lint` and report promoted `[[wikilink]]` pages and skipped `memory_only` items in the configured language (`Language:` line of the memory context).

Never use another agent's memory CLI such as the Claude Code plugin's memory.js (it records under that agent's id). Always use `memory_*` tools.
