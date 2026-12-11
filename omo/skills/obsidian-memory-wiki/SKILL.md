---
name: obsidian-memory-wiki
description: Operate the Obsidian vault LLM Wiki (wiki/) — source ingest (INGEST), wiki-grounded Q&A (QUERY), checks (LINT), graph review. Use when the user says "add to the wiki", "search the wiki", "위키에 정리해", "이 문서/PDF/글을 vault에 넣어", "위키에서 찾아줘", "지식베이스", "요약 페이지", "synthesis", "wiki lint", "그래프/링크 제안". Not for everyday coding.
---

# LLM Wiki — INGEST / PROMOTE / QUERY / LINT / GRAPH

> The agent is the operator. Obsidian is the IDE. The wiki is the codebase.

**Read `<vault>/wiki/AGENTS.md` first** — it is the canonical source for page types, frontmatter, and rules, and every agent using this vault follows the same file. This skill covers how to run things from OMO native. Write wiki pages and log entries in the configured language (`Language:` line of the injected session context).

`CLI` = `node "<plugin>/scripts/memory.js"` (absolute path shown in the injected session context). Vault tools are installed in `12-shared/scripts/` and `12-shared/graph/` (if missing: `CLI setup` → after user confirmation, `CLI setup --apply`).

## INGEST — add a source

1. Copy the original into `raw-sources/00 RAW INBOX/` (from the path/URL the user gave; for web articles, save the body as markdown and treat that file as RAW). If web search returns nothing or a page is blocked, follow AGENTS.md → INGEST → *Web sources* (public routes only; no paywall/bot-challenge bypass).
2. `CLI intake` → only `new` items go through `CLI intake --apply`. **Do not ingest conflict / blocked_zero_byte; report them.**
3. Convert: `raw-sources/converted/{slug}.md` (slug = converted_path from the intake table). Turn PDFs into text with `pdftotext`/Read etc., add frontmatter (`title`, `source_type`, `source_sha256`, `source_local_cache`). Never modify the RAW original.
4. **Read the converted file to the end**, then write `wiki/summaries/summary-{slug}.md` in the `templates/wiki-summary.md` format — `source_file: "[[raw-sources/converted/{slug}]]"` and `source_sha256` are required.
5. Create/update entities (appears in 2+ sources or strategically important), concepts, and domain MOCs. If a page exists, update it instead of creating a new one, and bump `updated:`.
6. Add a row to the matching table in `wiki/index.md` → `CLI record --sha <sha256> --converted <path> --summary <path>`.
7. At the top of `wiki/log.md` (above INIT): `## YYYY-MM-DD — INGEST | <source title>` + list of created/edited files.
8. Run `CLI lint` to confirm the new pages have no broken links or missing index rows and to refresh derived `12-shared/graph/graphify-out/`.

When ingesting several sources, finish one completely first to settle the format, then do the rest.

## QUERY — answer from the wiki

1. Run `CLI retrieve "<question>"` (seed match + 1-hop backlink/outlink/source expansion over the graph; auto-builds `graph.json` if missing) and `CLI search "<keywords>"` as needed (use `wiki/index.md` or domain MOCs when browsing by topic).
2. Read the key candidate pages (and `raw-sources/converted/` when primary detail is needed). Candidates are not evidence — read the actual pages before answering.
3. End the answer with an **evidence** section listing the pages used as `[[wikilink]]`.
4. If the answer combines 3+ sources or the question will recur, **propose** `wiki/synthesis/synthesis-{topic}.md` (create after approval + index + log).
5. Say so when the wiki lacks the content. When filling in with general knowledge, keep it separate from wiki evidence.
6. If search missed a page that turned out to answer the question, propose recording it: `CLI op retrieval_eval record-miss --query "…" --expected-path <page> --reason "…"` (dry-run; `--apply` with `MEMORY_OPERATOR_APPROVED=1` after approval).

## LINT — checks

`CLI lint` (canonical-read-only; `--json`, `--stale-days N`, `--no-graph`; also refreshes derived `12-shared/graph/graphify-out/`) for structure, `CLI op wiki_review` for semantic-review candidates. Summarize and report; agree on scope with the user before editing by hand. Record meaningful LINT runs/fixes in `wiki/log.md` as `LINT` entries.

## RECONCILE — review newer evidence

1. Run `CLI op wiki_reconcile candidates --vault "<vault>"` and read the source plus target pages.
2. Use `support` or `conflict` when no canonical edit is justified. For an update, write an exact replacement and call `wiki_reconcile propose` with path+line+verbatim evidence.
3. Review the generated proposal with `CLI op promotion show`; only after user approval run `promotion approve` and `promotion apply` with `MEMORY_OPERATOR_APPROVED=1`.
4. Reconcile target, index, and log move together. Supersession must preserve History or supersession metadata. Details: `../obsidian-memory/references/promotion-workflows.md`.

## PROMOTE — distill agent memory into the wiki

Use the `obsidian-memory-wiki-promote` skill (`$obsidian-memory-wiki-promote`) or `CLI promote candidates [--all-agents] --json` to turn durable decisions, field pitfalls, and work discoveries into Core Wiki (`entities`/`concepts`/`synthesis`, generalized identifiers) + `wiki/wings/` + locked `wiki/drawers/` snapshots via `promotion.py` proposals.

## GRAPH — review link suggestions

1. `CLI graph` → read `12-shared/graph/graphify-out/GRAPH_READY.md`.
2. Review each item with the user: accept → edit the wiki to add the link. Reject → append to `12-shared/graph/review-state.jsonl`:
   `{"id":"gq-…","status":"skipped","reason":"…","source":"<agentId>","date":"YYYY-MM-DD"}` (accept = `accepted`).
3. graphify-out is derived output. Never cite it as canonical.

## Safety rules

- Never overwrite RAW files (`raw-sources/pdfs`, `00 RAW INBOX`) — the guard hook asks for confirmation (or blocks in headless mode).
- Synthesis pages and bulk changes only after user approval.
- Do not create a wiki in any other vault or notes folder. Use only the configured vault.
- Details: `../obsidian-memory/references/wiki-schema.md`, `graphify.md`, `setup.md`.
