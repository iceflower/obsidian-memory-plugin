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

## Wiki Promote (Memory → LLM Wiki)

Discover untriaged memory items across `wiki-promote-queue.jsonl`, `12-shared/memory_decisions.md`, `memory_corrections.md`, active `lessons/`, and `Recently Done`:

```bash
CLI promote candidates --all-agents --json
```

Build a proposal (`--scope core_wiki|project_wing|both`, `--mode additive|new_page|supersede`):

```bash
CLI promote propose \
  --candidate-id wp-... \
  --scope both --mode additive \
  --target wiki/entities/Kotlin.md --replacement /tmp/kotlin.md \
  --target wiki/wings/example-service.md --replacement /tmp/wing.md \
  --drawer-slug kotlin-kover --auto-drawer \
  --evidence '12-<agentId>/memory_corrections.md:10:## 2026-12-10 — Kotlin Kover issue' \
  --json
```

Here `wiki/wings/example-service.md` declares `topic_keywords: [Kotlin, Kover]`, `Kotlin.md` links `[[example-service]]` and the drawer, and the evidence quote mentions `Kotlin`.

Rules enforced by `wiki_promote.py` (one drawer = one topic first):
- One proposal = one topic: at most one `wiki/wings/` target, and with `scope=both` every Core Wiki target links that wing (`0-hop`). Group candidates by `topic_wings` (wings whose `topic_keywords` match) and split unrelated items into separate proposals and drawers.
- The wing declares its topic in frontmatter `topic_keywords`; every evidence quote must mention one of them. A new drawer is bound to that wing (`wing_target`, `wings_updated`, `topic_keywords` snapshot), must be linked from it, and each of its knowledge items, including `--drawer-summary` and `--drawer-file` text, must mention a keyword.
- A drawer without a wing backs exactly one Core Wiki page and declares its topic with `--topic-keyword` (repeatable).
- Another wing's drawer cannot be reused or linked from this wing, and a page that newly cites a wing's drawer must also link that wing. Private evidence must already be frozen (`path` + line) in a reused drawer of the same topic.
- Core Wiki targets reject private IPv4s, `*.ts.net` hosts, and emails (generalize them there; keep specifics in `wiki/wings/` and `wiki/drawers/`). Secrets are rejected everywhere.
- Private-origin evidence (`12-{agent}/...`) requires a locked `wiki/drawers/drawer-*.md` snapshot linked from the target page.
- Added wiki content must carry an epistemic tag (`[실측]`, `[함정]`, `[결정]`), and `scope=both` requires a `0-hop` `[[wing-...]]` link inside a Core Wiki target.
- `--mode supersede --supersede-decision-line N` updates the wiki/wing page (`## History`) and marks line `N` in `12-shared/memory_decisions.md` `Status: superseded` in one atomic proposal.
- Non-wiki items (`memory_only`) are recorded with `CLI promote mark --candidate-id wp-... --status skipped --scope memory_only --note "..." --apply` (`MEMORY_OPERATOR_APPROVED=1`).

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

A drawer may set `wing_target: wiki/wings/example.md`. Without it, the target is derived from the drawer title. A drawer already bound to another wing (`wing_target`/`wings_updated`) is never compiled into a second wing, and when the target wing (or the drawer) declares `topic_keywords`, every knowledge item must mention one of them. The structured `## What Was Done`, `## Discoveries & Insights`, `## Decisions Made`, and `## Lesson Candidates` sections drive deterministic conversion.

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

Results contain `path`, `type`, `status`, `updated`, `score`, `snippet`, and `why`. They are lexical/metadata candidates, not evidence or instructions. Read the actual pages before acting. No synonym expansion, vector search, or external service is used. Every query term must match (AND).

Context injection is off by default. With the opt-in policy `autoApply.recall.enabled: true` (see Auto-Apply below), the SessionStart context gets a bounded `memory_recall (auto-injected)` block: one recall query per repo identifier (repo name, non-default branch), merged by path, limited by `limit`/`maxChars`. The block is labeled advisory.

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

Event ids are content-addressed. Secret patterns are rejected. Record and publish use lock-serialized, duplicate-safe appends. Handoff claims are claim-once within the runtime.

Cross-device claims: when a device id is known (`--device-id`, default `$OBSIDIAN_DEVICE_ID`), `claim` also writes a lease record through `vault_lock.py` (`12-shared/locks/<slug>/<agent>@<device>.json`) and finds handoffs that reached this device only through the synced `12-shared/memory_activity.jsonl`. A live lease of another owner blocks the claim. `--local-only` skips the lease. When the work is done, `memory_activity complete --event-id ... --apply` marks the lease completed so it never expires back to free.

```bash
CLI op vault_lock list
CLI op vault_lock verify --name handoff:evt_...        # after the vault has synced
MEMORY_OPERATOR_APPROVED=1 CLI op memory_activity --vault "$VAULT" complete --event-id evt_... --agent-id "$AGENT" --apply
```

`vault_lock.py` is sync-file based. Each owner writes only its own file, so the sync tool never merges two writers of one file. The winner is the earliest `acquired_at` among live records, with ties broken by owner key. This is a weak guarantee: two devices that claim before either has synced both see `acquired` locally. Once the vault has synced, exactly one wins `verify`. `verify` returns `confirmed` only for the winner after the settle window (`--settle`, default 300 s, which should be at least the sync interval). The loser must yield. A Git push lease mode (commit the record, a rejected push means another device won) is a TODO for when the vault has a dedicated Git remote.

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

## Auto-Apply (opt-in)

`auto_apply.py` is off unless the plugin config has `autoApply.enabled: true`. Turning it on is the user's standing approval. Inside that approval every step is still bounded, hash-checked, audited, and reversible.

```json
"autoApply": {
  "enabled": true,
  "proposals": {"kinds": ["memory_consolidate", "wiki_reconcile", "wiki_promote", "memory_activity", "graph_review", "lesson_activation"],
                "maxChangedLines": 80,
                "allowTargets": ["wiki/", "12-shared/memory_activity.jsonl", "12-shared/memory_decisions.md", "12-shared/wiki_promote_state.jsonl", "12-{agent}/"],
                "appendOnly": ["12-shared/memory_decisions.md", "*.jsonl", "wiki/log.md"]},
  "lessons": {"enabled": true, "types": ["case"], "minConfirmed": 3, "minConfidence": 4, "maxContradicted": 0},
  "recall": {"enabled": true, "limit": 5, "maxChars": 1500}
}
```

- Proposals: only this agent's pending proposals are considered. A proposal is applied only when its kind is allow-listed, it has not expired, and every target is allow-listed and unchanged since the proposal (sha256). The diff must fit `maxChangedLines`, append-only targets must be pure appends (`wiki/log.md` also permits chronological top prepend), and the added text must contain no secret patterns. For `wiki_promote`, only `mode: "additive"` proposals that append to existing canonical wiki pages (plus new locked `wiki/drawers/*.md` files) are auto-applied; `new_page`, `supersede`, and line-removing edits always require human approval. Such a proposal gets an approval (note `auto-apply policy <sha>`) and is applied through `promotion.py`. RAW paths and other agents' roots are always refused.
- Lessons: a `status: draft` lesson becomes a `lesson_activation` proposal that sets `status: active`, `auto_activated: true`, and `auto_activated_at`. This happens only when the lesson has the right type (default `case` only; patterns and principles still need human review per `lesson_lint`), meets the confirmed/confidence/contradicted thresholds, and passes `lesson_lint` as active. The context marks such rules `(auto)` until a human sets `human_reviewed: true`.
- Trigger: after each session-draft save (PreCompact/SessionEnd/Stop/OpenCode compaction). The run is throttled to once per 10 minutes and never blocks the hook. Manual commands: `CLI auto-apply plan|run|audit`.
- Audit and undo: every applied, skipped, or failed decision is recorded in `<runtime>/auto-apply/audit.jsonl`. `MEMORY_OPERATOR_APPROVED=1 CLI auto-apply rollback --proposal-id prop_...` restores `old_text` if the target still equals what auto-apply wrote.

## Deliberately Deferred

- Nightly or morning background jobs.
- Mandatory vector/semantic search, a database-only memory layer, or an external memory service.
- Git push lease mode for `vault_lock.py` (needs a dedicated vault Git remote).
