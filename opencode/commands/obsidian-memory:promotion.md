---
description: Proposal-first promotion, memory consolidation/recall, activity, and multimodal ingest
---

Request: $ARGUMENTS
(If empty, ask whether to review a proposal, consolidate memory, recall, record activity, or ingest a local document.)

Check settings with `memory_configure`. Use only OpenCode `memory_*` tools, never another agent's memory CLI. Canonical writes require the user's explicit approval. Proposal creation and dry-run previews do not change canonical memory.

## Proposal review
1. `memory_op` name=promotion args="show --runtime-root <runtime> --proposal-id prop_..." and read every exact diff and source quote.
2. Only after explicit user approval, pass `approved=true` (`MEMORY_OPERATOR_APPROVED=1` in subprocess) to `memory_op` `promotion approve --runtime-root <runtime> --proposal-id prop_... --note "..."`, then `promotion apply --vault-root <vault> ...`.
3. A stale target, expired proposal, missing approval, RAW target, or another agent's private target must abort. Never edit around this guard.

## Memory consolidate and recall
- `memory_op` name=memory_consolidate args="--vault <vault> --runtime <runtime> --agent-id <configured-agent> --source <session-draft-or-drawer> --json" creates a proposal. Run once for session draft→drawer and again for drawer→wing. Decisions remain `Status: review`; lessons remain unapproved drafts.
- `memory_recall` with query and optional cwd/type/limit returns read-only JSON candidates from this agent's approved memory and Wiki. Other private roots, drafts, RAW, review, superseded, and archived entries are excluded. Read the actual pages before durable claims.

## Wiki promote
- `memory_wiki_promote` action=`candidates` scans untriaged decisions, corrections, active lessons, and queued work items; `action=propose` distills them into Core Wiki (`entities`/`concepts`/`synthesis`, generalized identifiers), `wiki/wings/`, and locked `wiki/drawers/` snapshots (or `/obsidian-memory:wiki-promote`). Non-wiki items are marked via `action=mark` with `approved=true` after user confirmation.

## Activity and handoff
- `memory_op` name=memory_activity args="--vault <vault> --runtime <runtime> record ... --apply --json" with `approved=true` writes runtime-local private activity only.
- `publish --apply` with `approved=true` creates a proposal; shared `12-shared/memory_activity.jsonl` changes only through promotion approve/apply.
- `claim --apply` with `approved=true` is claim-once within the runtime, not a cross-device distributed lock.
- Never include transcripts, tool output, passwords, tokens, private keys, or secrets in summaries/refs.

## Multimodal ingest
- `memory_op` name=multimodal_ingest args="/path/to/source.docx --vault <vault> --allow /path/to --json" previews conversion without writes.
- After explicit user approval, repeat with `--apply` and `approved=true`. This creates RAW, converted provenance Markdown, and manifest rows only. Continue with `/obsidian-memory:wiki-ingest` for the summary and Wiki pages.
- Sources outside allow roots, block roots, symlink escapes, same-name/different-hash conflicts, and converter failures must stop the operation. Never overwrite RAW.

See `wiki/AGENTS.md` and the plugin's `promotion-workflows.md` reference for the complete contract.
