---
name: wiki-promote
description: Promote durable user decisions, process corrections/lessons, and work discoveries from agent memory into the LLM Wiki (Core Wiki + wiki/wings + locked wiki/drawers). Use for "/wiki-promote", "메모리를 위키로 승격", "결정사항 위키 반영", "실수 위키에 정리", "promote memory to wiki".
argument-hint: "[--all-agents] [--include-drafts]"
---

# Wiki PROMOTE (Memory → LLM Wiki)

Scope: `$ARGUMENTS` (default = `candidates --json` for the current agent + `12-shared/`)

1. Read `<vault>/wiki/AGENTS.md` (especially `PROMOTE`) and run `CLI promote candidates --json` (pass `$ARGUMENTS` flags directly such as `--all-agents` or `--include-drafts`, or run `CLI promote $ARGUMENTS --json` if `$ARGUMENTS` already starts with `candidates`, `propose`, or `mark`).
2. Triage each candidate into one of four scopes:
   - `core_wiki`: universal technical facts or tool pitfalls → `wiki/entities/`, `wiki/concepts/`, or `wiki/synthesis/`. **Generalize** internal IPs, `*.ts.net` hosts, and emails before writing here.
   - `project_wing`: project-, repo-, or environment-specific decisions & deployment context → `wiki/wings/<slug>.md`.
   - `both`: put generalized tech knowledge/pitfalls in Core Wiki AND project specifics in `wiki/wings/`, with a 1-line summary + `[[<wing-stem>]]` link in the Core Wiki page (`0-hop` bridge).
   - `memory_only`: agent workflow/style habits or trivial chores → do not write to the wiki; stage `CLI promote mark --candidate-id <id> --status skipped --scope memory_only --note "<reason>"`.
   - **One drawer = one topic.** Before proposing, group the triaged items by topic (`topic_wings` in the candidates output lists the wings whose `topic_keywords` match each item). Make one proposal per wing (at most one `wiki/wings/` target); in `both`, every Core Wiki target must carry the `0-hop` `[[<wing-stem>]]` link. Items about another wing or topic get their own proposal and drawer: never batch unrelated items into one drawer.
3. Tag promoted wiki content with `[실측]`, `[함정]`, or `[결정]`. Never include secrets. If any evidence path is under private `12-<agentId>/` (not `12-shared/`), freeze a sanitized snapshot in a locked `wiki/drawers/drawer-YYYY-MM-DD-<slug>.md` (`--drawer-slug ... --auto-drawer` or `--drawer-file ...`) and link `[[drawer-...]]` in the target page.
   The drawer belongs to that single wing: the wing must declare `topic_keywords` in its frontmatter (repo, service, ticket prefix, ...) and link the drawer, and every evidence quote and drawer item must mention one of those keywords (quote a line that names the topic). A drawer without a wing backs exactly one Core Wiki page and needs `--topic-keyword <kw>` (repeatable). `wiki_promote.py` rejects proposals that break these rules; `CLI lint` reports existing violations as `mixed_drawers`, `drawer_wing_bridge_missing`, `drawer_off_topic_items`, and `wing_topic_keywords_missing`.
4. Build the proposal with `CLI promote propose --candidate-id <id> --scope <core_wiki|project_wing|both> --mode <additive|new_page|supersede> --target <wiki/...> --replacement <tmpfile> --evidence '<path>:<line>:<verbatim quote>' --json`.
   - When replacing an active decision in `12-shared/memory_decisions.md`, use `--mode supersede --supersede-decision-line <N>` (plus `--new-decision "..."` if replacing) so `## History` and `Status: superseded` update atomically.
5. Inspect diffs via `CLI op promotion show --runtime-root "<runtime>" --proposal-id <prop_id>`. Only after explicit user approval (or opt-in `autoApply` for additive-only updates), run `promotion approve` & `promotion apply` (or `mark --apply`) with `MEMORY_OPERATOR_APPROVED=1`.
6. Run `CLI lint` to verify 0 broken links / index drift / orphan pages, then report created/updated `[[wikilink]]`s and skipped `memory_only` counts.
