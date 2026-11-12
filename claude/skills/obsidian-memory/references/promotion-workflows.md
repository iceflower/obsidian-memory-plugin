# Proposal-First Memory And Wiki Workflows

This repository ships six portable operator modules for evidence-bound promotion, Wiki reconciliation, memory consolidation and recall, shared activity, and multimodal ingest. They keep canonical memory as Markdown plus Git. No module requires a database, vector index, MCP server, or background job runtime.

## Safety Model

- `promotion.py` stores immutable proposals in a runtime-local `proposals/` directory. A proposal records source evidence, target hashes, exact old/new text, unified diffs, risk, rollback, expiry, and verification commands.
- Proposal creation does not change canonical files. Some commands call this their dry-run even though they create a runtime-local proposal JSON.
- `promotion approve` creates a separate approval manifest. `promotion apply` requires that manifest and `MEMORY_OPERATOR_APPROVED=1`.
- Apply verifies every target hash before writing any target. A stale target aborts the whole proposal. RAW paths and other agents' private roots are forbidden.
- Runtime state defaults to `~/.obsidian-memory/runtime/<vault-key>` where supported. `OBSIDIAN_MEMORY_RUNTIME_ROOT` overrides it. Keep proposals, approvals, reports, raw activity events, and claim state outside the vault.
- `CLI` below means the runtime's memory CLI. When a command needs approval, run the actual Node CLI with `MEMORY_OPERATOR_APPROVED=1` in its environment.

## Proposal Review And Apply

```bash
CLI op promotion show --runtime-root "$RUNTIME" --proposal-id prop_...
# After reading the exact patch and evidence, with MEMORY_OPERATOR_APPROVED=1:
CLI op promotion approve --runtime-root "$RUNTIME" --proposal-id prop_... --note "reviewed"
CLI op promotion apply --runtime-root "$RUNTIME" --vault-root "$VAULT" --proposal-id prop_...
```

Reject a pending proposal with `CLI op promotion reject --runtime-root "$RUNTIME" --proposal-id prop_... --reason "..."` and the approval environment. A rejected or applied proposal cannot be applied again.

## Wiki Reconcile

Discover pages whose linked summaries are newer:

```bash
CLI op wiki_reconcile candidates --vault "$VAULT"
```

The agent reads the source and target, classifies the result, and supplies an exact replacement for a real update. Every evidence argument is `<vault-relative-path>:<line>:<verbatim quote>`.

```bash
CLI op wiki_reconcile propose \
  --vault "$VAULT" --runtime-root "$RUNTIME" --agent-id "$AGENT" \
  --target wiki/entities/Example.md --replacement /path/to/replacement.md \
  --classification newer_evidence --summary wiki/summaries/summary-example-v2.md \
  --evidence 'raw-sources/converted/example-v2.md:42:new release changes the API'
```

Classifications:

- `support`: evidence agrees; return `unchanged`, create no proposal.
- `conflict`: evidence is ambiguous; return `human_review_required`, create no proposal.
- `newer_evidence`: propose the replacement plus `wiki/index.md` and `wiki/log.md` in one atomic change set.
- `supersede`: same as an update, but the replacement must include `## History` or supersession metadata.

The module does not invent replacement prose. The agent is responsible for semantic judgement; the module enforces evidence, freshness, and approval.

## Memory Consolidate

Use two explicit steps:

```bash
# session draft -> locked drawer; source draft becomes reviewed
CLI op memory_consolidate --vault "$VAULT" --runtime "$RUNTIME" \
  --agent-id "$AGENT" --source "12-$AGENT/session-drafts/draft-example.md" --json

# drawer -> one wing plus review candidates; drawer becomes compiled
CLI op memory_consolidate --vault "$VAULT" --runtime "$RUNTIME" \
  --agent-id "$AGENT" --source wiki/drawers/drawer-example.md --json
```

A drawer may set `wing_target: wiki/wings/example.md`. Without it, the target is derived from the drawer title. The structured `## What Was Done`, `## Discoveries & Insights`, `## Decisions Made`, and `## Lesson Candidates` sections drive deterministic conversion.

- Wing and drawer updates are in the same proposal.
- Decision candidates are appended with `Status: review`; they are not active decisions.
- Lesson candidates are private `status: draft` files with `human_reviewed: false`.
- Source drafts and drawers are never deleted.
- Duplicate and stale proposals are rejected.

## Memory Recall

```bash
CLI recall "deployment rollback" --cwd . --json
CLI recall "RAW provenance" --type wiki --limit 5 --json
```

Recall searches the current agent's active memory and corrections, shared active decisions, active human-reviewed lessons, and active Wiki pages. Other agents' private roots, session drafts, RAW, review/draft/pending entries, superseded entries, and archived entries are excluded by default.

Results contain `path`, `type`, `status`, `updated`, `score`, `snippet`, and `why`. They are lexical/metadata candidates, not evidence or instructions. Read the actual pages before acting. No automatic context injection, synonym expansion, vector search, or external service is used.

OpenCode exposes the same backend as `memory_recall` and always supplies its own configured agent id.

## Shared Activity And Handoff

Record a compact event in runtime-local private state:

```bash
CLI op memory_activity --vault "$VAULT" --runtime "$RUNTIME" record \
  --agent-id "$AGENT" --device-id "$DEVICE" --session-id "$SESSION" --task-id "$TASK" \
  --kind decision --summary "Use proposal-first reconciliation" \
  --ref 'wiki/summaries/summary-example.md#L12' --visibility shared --apply --json
```

Activity `--apply` requires `MEMORY_OPERATOR_APPROVED=1`. It records only runtime-local state. `publish --apply` creates a promotion proposal; it still does not write `12-shared/memory_activity.jsonl`. Canonical publication happens only through `promotion approve` plus `promotion apply`.

```bash
CLI op memory_activity --vault "$VAULT" --runtime "$RUNTIME" publish --event-id evt_... --apply --json
CLI op memory_activity --vault "$VAULT" --runtime "$RUNTIME" list --visibility shared --json
CLI op memory_activity --vault "$VAULT" --runtime "$RUNTIME" claim --event-id evt_... --agent-id "$AGENT" --apply --json
```

Event ids are content-addressed. Secret patterns are rejected. Record and publish use lock-serialized, duplicate-safe appends. Handoff claims are claim-once within the runtime. Claim state is runtime-local, so it is not a cross-device distributed lock.

Do not put transcripts, tool output, passwords, tokens, private keys, or other secrets in summaries or refs.

## Multimodal Ingest

```bash
CLI op multimodal_ingest /path/to/document.docx \
  --vault "$VAULT" --allow /path/to --json

# With MEMORY_OPERATOR_APPROVED=1, after reviewing the plan:
CLI op multimodal_ingest /path/to/document.docx \
  --vault "$VAULT" --allow /path/to --apply --json
```

Supported inputs:

- Markdown and text: direct UTF-8 conversion.
- PDF: `pdftotext`, or `--pdftotext`.
- DOCX/ODT: bundled ZIP/XML readers, no external package.
- Images: `tesseract`, or `--tesseract`.
- Audio: explicit `--audio-converter` command; the source path is appended and stdout is the transcript.

Every source must remain inside an `--allow` root after symlink resolution. `--block` roots win. Dry-run writes nothing. Apply requires approval, copies RAW with exclusive creation, writes converted provenance Markdown, and appends the normal RAW manifest. Existing RAW is never overwritten. Duplicate content is `known`; a same-name/different-hash conflict aborts the batch.

This step creates no summary or Wiki page. Continue with the normal INGEST procedure: read the converted file, write the summary and knowledge pages, update index/log, and record provenance.

## Deliberately Deferred

- Nightly or morning background jobs.
- Automatic canonical edits, automatic lesson activation, or automatic dynamic context injection.
- Mandatory vector/semantic search, a database-only memory layer, or an external memory service.
- Cross-device distributed handoff locking.
