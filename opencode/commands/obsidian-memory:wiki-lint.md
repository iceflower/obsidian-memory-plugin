---
description: Obsidian vault wiki health check + graph link suggestions ([--fix])
---

Options: $ARGUMENTS

1. Run `memory_wiki_lint`, which checks the wiki without modifying canonical files and also refreshes `12-shared/graph/graphify-out/GRAPH_READY.md` (no separate `memory_graph` call needed; inspect `12-shared/graph/graphify-out/GRAPH_READY.md` for link suggestions).
2. Summarize results as counts per category + representative examples.
3. If `--fix` is in the options: fix only mechanically safe items (missing index rows, missing `updated:`/`status`, obvious typo links); for page merges, deletions, or new page creation, only list suggestions. Otherwise, do not modify anything.
   `--fix` is an instruction to you, not a tool option: `memory_wiki_lint` / `wiki_lint.py` has no fix mode and never edits canonical wiki files—it only refreshes derived `graphify-out/` (options: `json`, `staleDays`, `noGraph`). Make the fixes yourself with normal edits.
4. If you fixed anything, log `## YYYY-MM-DD — LINT | <summary>` at the top of `wiki/log.md` and re-run `memory_wiki_lint` to verify and refresh `GRAPH_READY.md` to match.
5. If cross-layer breaks are of interest, also show `memory_op` name=bridge_health args="--status".
6. For meaning-level quality, run `memory_op` name=wiki_review (read-only candidates: newer evidence, oversized pages, missing limits sections, weak links). Read the candidate pages and judge; only edit within the same `--fix` scope rules.

Follow `wiki/AGENTS.md` (via memory_read) for rules. Write vault entries and respond to the user in the configured language (`Language:` line of the memory context).
