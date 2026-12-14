---
name: obsidian-memory-wiki-promote
description: Promote durable user decisions, process corrections/lessons, and work discoveries from agent memory into the LLM Wiki (Core Wiki + wiki/wings + locked wiki/drawers). Use for "메모리를 위키로 승격", "결정사항 위키 반영", "실수 위키에 정리", "promote memory to wiki".
---

# Wiki PROMOTE (Memory → LLM Wiki)

Scope: what the user asked for (pass `--all-agents` to scan all `12-*/` folders read-only, `--include-drafts` to include unreviewed session drafts).

1. Read `<vault>/wiki/AGENTS.md` (`PROMOTE`) and run `CLI promote candidates [--all-agents] [--include-drafts] --json`.
2. Triage each candidate into four buckets:
   - `core_wiki`: universal technical facts or tool pitfalls → `wiki/entities/`, `wiki/concepts/`, or `wiki/synthesis/`. **Generalize** internal IPs, `*.ts.net` hosts, and emails.
   - `project_wing`: project/repo/environment decisions & operational state → `wiki/wings/<slug>.md`.
   - `both`: update Core Wiki AND `wiki/wings/`, adding a 1-line summary + `[[<wing-stem>]]` link in the Core Wiki page (`0-hop` bridge).
   - `memory_only`: agent workflow/style habits or trivial chores → leave out of wiki; prepare `CLI promote mark --candidate-id <id> --status skipped --scope memory_only --note "<reason>"`.
   - **One drawer = one topic.** Before proposing, group the triaged items by topic (`topic_wings` in the candidates output lists the wings whose `topic_keywords` match each item). Make one proposal per wing (at most one `wiki/wings/` target); in `both`, every Core Wiki target must carry the `0-hop` `[[<wing-stem>]]` link. Items about another wing or topic get their own proposal and drawer: never batch unrelated items into one drawer.
3. Add epistemic tags (`[실측]`, `[함정]`, `[결정]`) to promoted wiki lines. Never include secrets. For private `12-<agentId>/` evidence, freeze a locked `wiki/drawers/drawer-YYYY-MM-DD-<slug>.md` (`--drawer-slug ... --auto-drawer` or `--drawer-file ...`) and link `[[drawer-...]]` in the target page.
   The drawer belongs to that single wing: the wing must declare `topic_keywords` in its frontmatter (repo, service, ticket prefix, ...) and link the drawer, and every evidence quote and drawer item must mention one of those keywords (quote a line that names the topic). A drawer without a wing backs exactly one Core Wiki page and needs `--topic-keyword <kw>` (repeatable). `wiki_promote.py` rejects proposals that break these rules; `CLI lint` reports existing violations as `mixed_drawers`, `drawer_wing_bridge_missing`, `drawer_off_topic_items`, and `wing_topic_keywords_missing`.
4. Build the proposal with `CLI promote propose --candidate-id <id> --scope ... --mode additive|new_page|supersede --target ... --replacement ... --evidence '<path>:<line>:<verbatim quote>' --json` (for decision replacement use `--mode supersede --supersede-decision-line <N>`).
5. Show `CLI op promotion show` to the user and apply (`promotion approve` + `promotion apply`, or `mark --apply`) only after approval with `MEMORY_OPERATOR_APPROVED=1` (unless `autoApply` covers additive-only additions).
6. Run `CLI lint` and briefly report promoted pages (`[[wikilink]]`) and marked `memory_only` items.
