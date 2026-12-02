---
name: wiki-lint
description: Obsidian vault wiki health check — broken links, orphan pages, missing frontmatter, stale pages, converted files without summaries, missing index rows, duplicate entities, provenance gaps, plus graph link suggestions. Use for "/wiki-lint", "check the wiki", "위키 점검", "vault 정리".
argument-hint: "[--fix]"
---

# Wiki LINT

1. Run `CLI lint`, which checks the wiki without modifying canonical files and also refreshes `12-shared/graph/graphify-out/GRAPH_READY.md` (no separate `CLI graph` call needed; inspect `12-shared/graph/graphify-out/GRAPH_READY.md` for link suggestions).
2. Summarize results as counts per category plus representative cases.
3. If `$ARGUMENTS` has `--fix`: fix only mechanically safe things (add missing index rows, fill missing `updated:`/`status`, obvious link typos); only propose page merges, deletions, or new pages as a list. Without `--fix`, change nothing.
   `--fix` is an instruction to you, not a script option: `wiki_lint.py` (`CLI lint`) has no `--fix` flag and never edits canonical wiki files—it only refreshes derived `graphify-out/` (options: `--json`, `--stale-days N`, `--strict`, `--no-graph`). Make the fixes yourself with normal edits; never pass `--fix` to the CLI.
4. If anything was fixed, add `## YYYY-MM-DD — LINT | <summary>` at the top of `wiki/log.md` (in the configured language (`Language:` line of the SessionStart context)), then re-check with `CLI lint` to verify the fixes and refresh `GRAPH_READY.md` to match.
5. If gaps between layers matter, also show `CLI op bridge_health --status`.
6. For meaning-level quality, run `CLI op wiki_review` (read-only candidates: newer evidence, oversized pages, missing limits sections, weak links). Read the candidate pages and judge; report counts plus the most important cases, and only edit with the same `--fix` scope rules.
