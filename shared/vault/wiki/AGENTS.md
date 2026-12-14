---
title: "Vault Operator Schema"
type: domain
created: {{date}}
updated: {{date}}
status: active
confidence: high
tags:
  - wiki
  - system
---

Vault operating rules to read before wiki work (INGEST / QUERY / LINT / graph / operator). Every agent using this vault (Claude Code, OpenCode, etc., each with its own `12-<agentId>/`) follows them.
(upstream: kkonstvol-lab/obsidian-memory `assets/vault-CLAUDE.md`, MIT · pattern: Andrej Karpathy's LLM Wiki — X post 2026-04-02, gist `llm-wiki.md` 2026-04-04)

## Layers

| Layer | Path | Content |
|---|---|---|
| Wiki | `wiki/` | Source-based & distilled operational knowledge (summaries / entities / concepts / synthesis / domains / wings / drawers) |
| Converted & provenance | `raw-sources/converted/`, `raw-sources/provenance/` | Markdown converted from sources, manifest — tracked in Git |
| RAW cache | `raw-sources/pdfs/`, `raw-sources/00 RAW INBOX/`, `raw-sources/quarantine/` | Original binaries — local only |
| Memory | `12-shared/`, `12-{agent}/` | Agent operating context (transient focus, active queue, private corrections) |
| Tools | `12-shared/scripts/`, `12-shared/graph/` | Shared operator / graph scripts (Python 3, no external packages) |

Do not copy raw operational noise into the wiki. Keep runtime habits/preferences in memory, and promote durable technical facts, field pitfalls, and architectural/project decisions via `wiki_promote.py` (`0-hop` bridge + `[실측]`/`[함정]`/`[결정]` epistemic tags + locked `[[drawer-...]]` or `12-shared/memory_decisions.md` evidence).

## Page types

| type | Folder | Filename | Purpose |
|---|---|---|---|
| summary | `wiki/summaries/` | `summary-{slug}.md` | Summary of one source |
| entity | `wiki/entities/` | `{name}.md` | Person, company, tool, product (only if in 2+ sources or strategically important) |
| concept | `wiki/concepts/` | `{name}.md` | Method, framework, idea |
| synthesis | `wiki/synthesis/` | `synthesis-{topic}.md` | Answer/analysis combining sources (create after user approval) |
| domain | `wiki/domains/` | `domain-{name}.md` | Map of Content |
| wing | `wiki/wings/` | `{slug}.md` | Project, environment, or person context + decisions; declares its topic in `topic_keywords` (`index.md` & `wiki_lint` tracked) |
| drawer | `wiki/drawers/` | `drawer-{date}-{slug}.md` | Locked snapshot of 1st-party evidence about ONE topic, bound to one wing (`wing_target`) |

Templates: `templates/wiki-*.md`, `drawer.md`, `wing-project.md`, `wing-person.md`.

## Required frontmatter

```yaml
---
title: "Page title"
type: summary | entity | concept | synthesis | domain | wing | drawer
created: YYYY-MM-DD
updated: YYYY-MM-DDTHH:MM
domain: []
status: active | draft | stale | locked
confidence: high | medium | low
tags: [wiki, wiki/summary]
---
```

Summaries also fill provenance fields such as `source_file: "[[raw-sources/converted/{slug}]]"`, `source_type`, `source_sha256`, `source_size_bytes`, `source_local_cache`.

## INGEST

1. Put the RAW file in `raw-sources/00 RAW INBOX/` (or `pdfs/`).
2. `python3 12-shared/scripts/raw_intake.py scan` → check status (new / known / conflict / blocked_zero_byte).
3. Record only `new` into the manifest (`raw-sources/provenance/raw-local-manifest.jsonl`) with `scan --apply`. **Do not ingest conflict or zero-byte; report them to the user.**
4. Convert the source to `raw-sources/converted/{slug}.md` and add source frontmatter.
5. **Actually read** the converted file, then write `wiki/summaries/summary-{slug}.md`.
6. Create/update entities / concepts only when needed; update the related domain MOC.
7. Update `wiki/index.md` → `raw_intake.py record --sha <hash> --converted ... --summary ...`.
8. Add `## YYYY-MM-DD — INGEST | <source>` at the top of `wiki/log.md`.

### Web sources (when the built-in web search returns nothing or a page is blocked)

Use public routes only, and record the route in the RAW frontmatter (`access_routes`):
- Discovery: Google News RSS `https://news.google.com/rss/search?q=<terms>&hl=en-US&gl=US&ceid=US:en` (resolve `news.google.com/rss/articles/<id>` redirects to the publisher URL) · HN Algolia `https://hn.algolia.com/api/v1/search?query=<terms>&tags=story`.
- 404 on a guessed URL: do not report "not collectable" yet. Read the site's `robots.txt` and `sitemap.xml` (and the home page nav links) to find the real path. If the page body is rendered by JavaScript (empty sections in curl/HTML), render it in a browser and, where the site's own frontend calls a public JSON API (check `performance.getEntriesByType('resource')`), fetch that same endpoint and keep it in `access_routes` — only when `robots.txt` allows it and no login/token is required.
- Blocked publisher page (403): Internet Archive `https://archive.org/wayback/available?url=<url>` → fetch `http://web.archive.org/web/<timestamp>id_/<url>` with `curl --compressed`; or a syndicated copy of the same wire story.
- `available` empty or only 403 captures: list every capture with the CDX API `https://web.archive.org/cdx/search/cdx?url=<url-without-scheme>&matchType=prefix&output=json&fl=timestamp,original,statuscode` — keep `statuscode` 200 rows, including variant URLs (`?p=1`, tracking params like `fbclid`, pagination like `?cp=N`), and fetch each with `id_`. Merge multi-capture pages (e.g. comment threads) by stable item id, and check the timezone of shown timestamps across routes before merging.
- X/Twitter posts: public mirror API `https://api.fxtwitter.com/<user>/status/<id>` (full text and counts).
- Primary sources first (company blog, author's own post) to confirm press claims.
- Do **not** bypass bot challenges, logins, or paywalls (no paywall-removal services). If only a headline is reachable, say "headline only" in the summary and keep the claim unverified.

## QUERY

1. Run `python3 12-shared/graph/hybrid_retrieval.py "<question>"` (graph-expanded seeds, backlinks, `derived_from` sources, and supersession ranking) and/or search the wiki (consult `wiki/index.md` or domain MOCs when browsing by category).
2. Read the strongest evidence pages (and `raw-sources/converted/` when primary detail is needed) — retrieval candidates are pointers, not evidence.
3. Answer + **evidence section** (pages used, as `[[wikilink]]`)
   If search/retrieve missed a page that turned out to answer the question, record the miss so search upgrades are decided from data: `retrieval_eval.py record-miss --query ... --expected-path ... --reason ...` (dry-run; `--apply` with `MEMORY_OPERATOR_APPROVED=1` after user approval).
4. If combining 3+ sources or the question will recur, only **propose** a synthesis page (create after approval).

## LINT

`python3 12-shared/scripts/wiki_lint.py` (canonical-read-only): checks broken links, nonstandard annotation delimiters (`]] — `, `]]: `), orphan pages, missing frontmatter, stale pages, converted files without summaries, missing index rows, duplicate entities, provenance gaps, and drawer topic integrity (`mixed_drawers`, `drawer_wing_bridge_missing`, `drawer_off_topic_items`, `wing_topic_keywords_missing`) without modifying canonical files, and also refreshes the derived graph in `12-shared/graph/graphify-out/` (pass `--no-graph` to skip).
Make fixes deliberately by hand, and record meaningful LINT runs in `wiki/log.md`.

`python3 12-shared/scripts/wiki_review.py` (read-only) lists **semantic-review candidates** for the LLM to judge: pages older than a summary that links to them (newer evidence may contradict them), oversized pages, concept/synthesis pages without a limits/counter-view section, new entity/concept/synthesis pages with fewer than 2 content links. Candidates, not findings — read the pages, then edit (bump `updated:`) or, if the newer sources change nothing, add `reviewed: YYYY-MM-DD` instead of bumping `updated:`.

## RECONCILE

Use `wiki_reconcile.py candidates` to focus on newer evidence. The agent reads the evidence and authors any semantic replacement; the script does not invent prose. `support` and `conflict` return a review result without a proposal. `newer_evidence` and `supersede` create an immutable runtime proposal containing the target, `wiki/index.md`, and `wiki/log.md` together. Every change needs path+line+verbatim evidence. Review with `promotion.py show`; canonical apply requires a separate approval manifest and `MEMORY_OPERATOR_APPROVED=1`. Stale targets abort the entire proposal. Supersession preserves History or supersession metadata.

## PROMOTE (Memory -> LLM Wiki)

Use `wiki_promote.py candidates [--all-agents] [--include-drafts] --json` to inspect unpromoted decisions, corrections, active lessons, recently done items, and queued writes (`12-{agent}/wiki-promote-queue.jsonl`). Triage each item into `core_wiki` (universal facts/pitfalls in `entities`/`concepts`/`synthesis`, internal IPs/hosts/emails generalized), `project_wing` (project/env decisions & context in `wiki/wings/`), `both` (Core Wiki summary + `[[wing-...]]` `0-hop` link), or `memory_only` (`mark --status skipped --apply` with `MEMORY_OPERATOR_APPROVED=1`). Private-origin evidence (`12-{agent}/`) must be frozen in a locked `wiki/drawers/drawer-*.md` snapshot linked from the target page, and added wiki lines must carry `[실측]`, `[함정]`, or `[결정]`. Use `wiki_promote.py propose` (`--mode additive|new_page|supersede`, `--supersede-decision-line N` for atomic `12-shared/memory_decisions.md` supersession) and apply via `promotion.py`. State is deduplicated in `12-shared/wiki_promote_state.jsonl`.

**One drawer = one topic.** Never batch unrelated memory items into one proposal or drawer; group candidates by topic first (`topic_wings` in the candidates output). A proposal updates at most one `wiki/wings/` page, and with `both` every Core Wiki target links that wing (`0-hop`). A wing declares its topic with frontmatter `topic_keywords` (repo, service, ticket prefix, ...): every evidence quote of a proposal that updates the wing, and every knowledge item of a drawer bound to it, must mention one of them. A drawer is bound to exactly one wing (`wing_target`, `wings_updated`, `topic_keywords` snapshot) and is linked from that wing; a page that cites a wing's drawer also links the wing. A drawer without a wing backs exactly one Core Wiki page and declares `--topic-keyword`. Private evidence must be frozen in a drawer of the same topic. `wiki_promote.py` rejects violations, `memory_consolidate.py` never compiles a drawer into a second wing, and `wiki_lint.py` reports existing ones. A locked drawer is never rewritten: to split or replace a mixed one, create successor drawers with `supersedes: ["[[old-drawer]]"]`; the old drawer stays as history, exempt from these checks and not reusable or newly linkable.

## Graph (Graphify style, derived output)

```bash
cd 12-shared/graph && python3 extract_vault.py && python3 suggest_wikilinks.py
```
Output goes to `12-shared/graph/graphify-out/` (safe to delete and regenerate). `GRAPH_READY.md` is a **review queue**, not canonical. Add links only after review; append rejected suggestions to `review-state.jsonl` as `skipped`. The scripts never modify `wiki/` or `raw-sources/`.

## Operator tools (read-only / proposal-first)

`12-shared/scripts/` — `bridge_health.py --status` (gaps between layers), `lesson_lint.py`·`lesson_review_board.py` (corrections→lessons), `decision_review_board.py` (decision candidates), `retrieval_eval.py query --query ...` (retrieval quality), `promotion.py`·`wiki_reconcile.py`·`wiki_promote.py`·`memory_consolidate.py` (proposal-first canonical changes), `memory_recall.py` (approved scoped recall), `memory_activity.py` (private activity and approved shared publication), `multimodal_ingest.py` (allow-listed RAW conversion), `branch_close_pack.py`·`release_status.py` (close/release checks), `operation_registry.py` (command registry), `inbox_triage.py`·`raw_inbox_import.py`·`pdf_conversion_plan.py` (RAW inbox and conversion backlog), `raw_provenance.py`·`git_raw_guard.py` (provenance and pre-commit RAW guard), `memory_gates.py check-all`·`next_best_tests.py` (release gates), `compile_drawers.py`·`graph_review.py` (drawer and graph review), `session_registry.py`·`operator_readiness.py`·`script_auditor.py` (diagnostics), `vault_lock.py` (cross-device lease, sync-file mode), `auto_apply.py` (opt-in policy auto-apply, off by default).
Run agent-specific scripts with `OBSIDIAN_AGENT_ID=<your agentId>`. Writes that need `--apply` or `MEMORY_OPERATOR_APPROVED=1` only after user approval.

## Rules

1. Write all wiki content in {{language}} (this vault's primary language; set at setup from each agent's `language` config). These instructions are in English only to save tokens.
2. The filename is the title, so do not add an H1 equal to the filename.
3. Internal wiki links use `[[wikilink]]`. External URLs go in provenance fields.
4. Every canonical page must be reachable from the index, a domain MOC, or a related page.
5. Bump `updated:` on pages you edit.
6. Never edit or overwrite RAW binaries. Same name with a different hash → quarantine/report.
7. Do not mix in other agents' private memory.
8. Do not write just because you read — write only when it improves findability, traceability, or safety.
9. Governance: concept and synthesis pages carry a limits / counter-view section (what argues against this, where it fails). A new entity/concept/synthesis page links to at least 2 existing content pages (domain MOCs and index don't count). When a newer source contradicts a page, record both claims with dates and sources instead of silently overwriting.
10. Page size: keep entity/concept pages as digests. Past ~12,000 characters or ~25 bullets in one section, move dated detail into summaries or sub-pages and link them.
