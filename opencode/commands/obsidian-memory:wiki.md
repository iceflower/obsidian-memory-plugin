---
description: Operate the Obsidian vault LLM Wiki — INGEST / PROMOTE / QUERY / LINT / GRAPH review
---

Request: $ARGUMENTS
(If empty, ask in one sentence what to do — ingest / promote / query / lint / graph review.)

> The agent is the operator. Obsidian is the IDE. The wiki is the codebase.

**First `memory_read` path `wiki/AGENTS.md`** — the canonical source of page types, frontmatter, and rules (shared by every agent using this vault). This command only covers how to run it in OpenCode.
Check the vault path and other settings via `memory_configure`. Create/edit files directly at the vault absolute path with OpenCode edit tools.
Never use another agent's memory CLI such as the Claude Code plugin's memory.js (it records under that agent's id).

## INGEST — add a source
1. Copy the original into `raw-sources/00 RAW INBOX/` (for web articles, treat a markdown file of the body as the RAW). If web search returns nothing or a page is blocked, follow AGENTS.md → INGEST → *Web sources* (public routes only; no paywall/bot-challenge bypass).
2. `memory_raw_intake` → apply=true only for `new`. **Never ingest conflict / blocked_zero_byte — report them.**
3. Convert: `raw-sources/converted/{slug}.md` (use the intake result's converted_path as the slug). For PDFs, extract text with `pdftotext` etc. and add frontmatter (`title`, `source_type`, `source_sha256`, `source_local_cache`). Never modify RAW originals.
4. Read the converted file **to the end**, then write `wiki/summaries/summary-{slug}.md` following `templates/wiki-summary.md` — `source_file: "[[raw-sources/converted/{slug}]]"` and `source_sha256` are required.
5. Create/update entity (2+ sources or strategic importance), concept, and domain MOCs. If a page exists, update it instead of creating a new one and refresh `updated:`.
6. Add a row to the matching table in `wiki/index.md` → `memory_raw_record` (sha, converted, summary).
7. At the top of `wiki/log.md` (above INIT): `## YYYY-MM-DD — INGEST | <source title>` + list of created/modified files.
8. Run `memory_wiki_lint` to check the newly created pages for broken links or missing index entries and to refresh derived `12-shared/graph/graphify-out/`.

When ingesting multiple sources at once, finish one completely first to lock the format, then proceed with the rest.

## QUERY — answer with the wiki
1. Run `memory_retrieve "<question>"` (seed match + 1-hop backlink/outlink/source expansion over the graph; auto-builds `graph.json` if missing) and `memory_search "<keyword>"` as needed (use `memory_read` `wiki/index.md` or domain MOCs when browsing by topic).
2. Read the key candidate pages (and `raw-sources/converted/` when primary detail is needed). Candidates are not evidence — read the actual source pages before answering.
3. End the answer with an **Evidence** section: list the pages used as `[[wikilinks]]`.
4. If 3+ sources were woven together or the question recurs, **propose** creating `wiki/synthesis/synthesis-{topic}.md` (create + index + log only after approval).
5. If the wiki lacks the content, say so. When filling in with general knowledge, clearly distinguish it from wiki evidence.
6. Write vault entries and respond to the user in the configured language (`Language:` line of the memory context).
7. If search missed a page that turned out to answer the question, propose recording it: `memory_op` name=retrieval_eval args="record-miss --query … --expected-path <page> --reason …" (dry-run; `--apply` and `approved=true` after user approval).

## LINT — check
`memory_wiki_lint` (canonical-read-only; json, staleDays, noGraph; also refreshes derived `12-shared/graph/graphify-out/`) for structure, `memory_op` name=wiki_review for semantic-review candidates. Summarize and report the results; agree on the scope with the user before fixing anything directly. Record meaningful LINT runs and fixes in `wiki/log.md` as a `LINT` entry.

## RECONCILE — review newer evidence
1. `memory_op` name=wiki_reconcile args="candidates --vault <vault>" and read the source and target pages.
2. For `support` or `conflict`, create no edit. For `newer_evidence` or `supersede`, author an exact replacement and use `wiki_reconcile propose` with path+line+verbatim evidence.
3. Review with `memory_op` name=promotion args="show ...". Only after user approval run `memory_op` `promotion approve` and `promotion apply` with `approved=true`.
4. Target, index, and log move together. Supersession preserves History or supersession metadata.

## PROMOTE — distill agent memory into the wiki
Use `/obsidian-memory:wiki-promote` or `memory_wiki_promote` action=`candidates` to distill durable decisions, field pitfalls, and work discoveries into Core Wiki (`entities`/`concepts`/`synthesis`, generalized identifiers) + `wiki/wings/` + locked `wiki/drawers/` snapshots via `promotion.py` proposals.

## GRAPH — review link suggestions
1. `memory_graph` → `memory_read` `12-shared/graph/graphify-out/GRAPH_READY.md`.
2. Review each item with the user: accepted → edit the wiki directly to add the link. Rejected → append to `12-shared/graph/review-state.jsonl`:
   `{"id":"gq-…","status":"skipped","reason":"…","source":"<agentId>","date":"YYYY-MM-DD"}` (use `accepted` for accepted).
3. graphify-out is derived output. Never cite it as canonical.

## Safety rules
- Never overwrite RAW files (`raw-sources/pdfs`, `00 RAW INBOX`) — permission policy requires confirmation.
- Synthesis and bulk changes require user approval.
- Do not create a wiki in any other vault or notes folder. Use only the configured vault.
