---
name: obsidian-memory-wiki-ingest
description: Ingest a file, PDF, URL, or pasted text into the Obsidian vault LLM Wiki — RAW intake, provenance manifest, conversion, summary/entity/concept/index/log updates. Use for "add this to the wiki", "이거 위키에 넣어줘".
---

# Wiki INGEST

Target: the file path / URL / text the user gave
(`inbox` or nothing given = all unprocessed files in `raw-sources/00 RAW INBOX/`)

1. Read the `obsidian-memory-wiki` skill and `<vault>/wiki/AGENTS.md` and follow the INGEST procedure exactly.
2. Before starting, show the user the `CLI intake` result (new/known/conflict) in one line, then proceed. Skip and report conflict/zero-byte.
3. Per source: intake --apply → converted → summary → (entity/concept/domain) → index → record → log. Write pages in the configured language (`Language:` line of the injected session context).
4. When done, run `CLI lint` (also refreshes the derived graph) and fix only issues related to the new pages; if anything was fixed, re-run `CLI lint`.
5. Report: pages created/edited per source (`[[wikilink]]`) and skipped items with reasons.
