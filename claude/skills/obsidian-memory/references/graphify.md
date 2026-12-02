# Graphify-Inspired Knowledge Graph

This skill ships a local, dependency-light graph layer inspired by Graphify and paired with a Beads-inspired review queue. It does not require the external `graphify` package, does not install Beads, and does not run an MCP server.

Obsidian Markdown remains the source of truth. Generated graph outputs are derived reports that can be deleted and rebuilt.

## What This Skill Ships

Copy `assets/graph/` into the graph folder in your vault:

- Single-agent vault: `memory/graph/`
- Multi-agent vault: `12-shared/graph/`

Bundled files:

- `_graph_utils.py` - small dependency-free graph helper used by the scripts.
- `extract_vault.py` - builds `graphify-out/graph.json`, `GRAPH_REPORT.md`, and missing target suggestions.
- `suggest_wikilinks.py` - builds `graphify-out/missing-links.md` and `GRAPH_READY.md`.
- `hybrid_retrieval.py` - ranks lexical seeds plus hub-damped 1-hop graph neighbors (backlinks, outlinks, `derived_from`, `shares_tag`, supersession) into `graphify-out/retrieval_candidates.jsonl` and prints top candidates.
- `review-state.jsonl` - append-only review state.
- `requirements.txt` - optional packages for external graph inspection; not required for the bundled fixture test.
- `tests/test_graphify_beads.py` - fixture test for stable IDs, review-state behavior, and raw-source safety.

## Review Queue

The graph layer borrows operational patterns from Beads without adding a `.beads/` runtime.

Generated actions use stable IDs like `gq-a1b2c3d4e5` and can include:

- `create_missing_page`
- `add_wikilink`
- `review_inferred_edge`
- `attach_orphan`
- `create_moc_candidate`
- `add_source_evidence`
- `review_temporal_conflict`

Graph suggestions are review candidates. They do not become canonical wiki edits until a human/operator accepts them and edits the wiki intentionally.

### Extraction scope

- `raw-sources/` text is quoted material, not vault markup. Its `[[…]]` (numeric arrays, wikitext, serialized payloads) and `#…` (HTML ids, C directives, CSS) are ignored, except that a RAW wikilink resolving to an existing page is still kept as an edge. RAW never creates missing-page nodes or `shares_tag` edges.
- Wiki hashtags are read from the page body only. Frontmatter values such as `title: "Slack #channel — …"` are not tags; frontmatter wikilinks such as `source_file: "[[raw-sources/converted/…]]"` remain provenance edges.
- A body tag shared by more than 25 wiki pages is a classification, not a pairwise relationship, so it creates no `shares_tag` clique. Set `GRAPHIFY_MAX_TAG_NODES` to change the limit.

## Review State

`review-state.jsonl` is append-only. One JSON object per line. The newest record for an ID wins.

`GRAPH_READY.md` is a bounded view of that log: accepted actions stay visible for `graph_review.py propose`, while skipped/obsolete history shows the newest 50 actions by default. Set `GRAPHIFY_HISTORY_LIMIT` to change that display limit. The open queue and total counts are unaffected, and no review records are removed. Older decided IDs remain valid input to `graph_review.py mark` even when they are not shown in the report.

```json
{"id":"gq-a1b2c3d4e5","status":"skipped","reason":"not a useful link","source":"manual","date":"YYYY-MM-DD"}
```

Allowed statuses:

- `open`
- `accepted`
- `skipped`
- `obsolete`

## Regenerate

```bash
cd {VAULT}/memory/graph
python3 extract_vault.py
python3 suggest_wikilinks.py
python3 hybrid_retrieval.py "current project priorities"
```

For multi-agent vaults:

```bash
cd {VAULT}/12-shared/graph
python3 extract_vault.py
python3 suggest_wikilinks.py
```

Generated outputs:

- `graphify-out/graph.json`
- `graphify-out/GRAPH_REPORT.md`
- `graphify-out/GRAPH_READY.md`
- `graphify-out/missing-links.md`
- `graphify-out/wikilink-suggestions.md`
- `graphify-out/retrieval_candidates.jsonl`

## Human Review Rules

- Scripts never edit `wiki/` or `raw-sources/`.
- Treat `GRAPH_READY.md` as a review queue, not as source of truth.
- Add wikilinks only after human review.
- Mark rejected suggestions in `review-state.jsonl`; do not delete them from generated reports by hand.
- Cycles in a knowledge graph are not automatically errors.
- RAW cache files should be routed through converted markdown, summaries, or provenance before becoming wiki links.

## Validate

```bash
cd {VAULT}/memory/graph
python3 -m py_compile *.py tests/test_graphify_beads.py
python3 tests/test_graphify_beads.py
```

The fixture test checks:

- stable node, edge, and action IDs between runs;
- `GRAPH_READY.md` sections;
- `review-state.jsonl` filtering;
- provenance and temporal review actions;
- hybrid retrieval candidate ranking;
- no writes to `raw-sources/`.

## Optional External Consumers

The public skill does not ship an MCP runtime. If another local tool wants to consume the derived graph, point that tool at the generated JSON:

```text
{VAULT}/memory/graph/graphify-out/graph.json
```

For multi-agent vaults, use:

```text
{VAULT}/12-shared/graph/graphify-out/graph.json
```
