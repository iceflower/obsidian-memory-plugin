---
description: INGEST files, PDFs, URLs, or pasted text into the Obsidian vault LLM Wiki
---

Target: $ARGUMENTS
(`inbox` or empty = all unprocessed files in `raw-sources/00 RAW INBOX/`)

1. `memory_read` path `wiki/AGENTS.md` and follow the INGEST procedure exactly (same as the INGEST section of `/obsidian-memory:wiki`).
2. Before starting, show the user a one-line summary of the `memory_raw_intake` results (new/known/conflict), then proceed. Skip and report conflict·zero-byte items.
3. Per source: `memory_raw_intake` apply=true → `raw-sources/converted/{slug}.md` → `wiki/summaries/summary-{slug}.md` → (entity/concept/domain) → `wiki/index.md` → `memory_raw_record` → `wiki/log.md`.
4. When done, run `memory_wiki_lint` (also refreshes the derived graph) and fix only issues related to the new pages; if anything was fixed, re-run `memory_wiki_lint`.
5. Report: per source, the list of created/modified pages (`[[wikilinks]]`) and skipped items with reasons. Write vault entries and respond to the user in the configured language (`Language:` line of the memory context).

Never modify RAW originals. Never use another agent's memory CLI such as the Claude Code plugin's memory.js (it records under that agent's id).
