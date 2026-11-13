---
name: wiki-lint
description: Obsidian vault wiki health check — broken links, orphan pages, missing frontmatter, stale pages, converted files without summaries, missing index rows, duplicate entities, provenance gaps, plus graph link suggestions. Use for "/wiki-lint", "check the wiki", "위키 점검", "vault 정리".
argument-hint: "[--fix]"
---

# Wiki LINT

1. Run `CLI lint` (read-only). Also refresh the GRAPH_READY review queue with `CLI graph`.
2. Summarize results as counts per category plus representative cases.
3. If `$ARGUMENTS` has `--fix`: fix only mechanically safe things (add missing index rows, fill missing `updated:`/`status`, obvious link typos); only propose page merges, deletions, or new pages as a list. Without `--fix`, change nothing.
   `--fix` is an instruction to you, not a script option: `wiki_lint.py` (`CLI lint`) has no `--fix` flag and stays read-only (options: `--json`, `--stale-days N`, `--strict`). Make the fixes yourself with normal edits; never pass `--fix` to the CLI.
4. If anything was fixed, add `## YYYY-MM-DD — LINT | <summary>` at the top of `wiki/log.md` (in the configured language (`Language:` line of the SessionStart context)), then re-check with `CLI lint`.
5. If gaps between layers matter, also show `CLI op bridge_health --status`.
6. For meaning-level quality, run `CLI op wiki_review` (read-only candidates: newer evidence, oversized pages, missing limits sections, weak links). Read the candidate pages and judge; report counts plus the most important cases, and only edit with the same `--fix` scope rules.
