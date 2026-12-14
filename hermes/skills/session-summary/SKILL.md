---
name: session-summary
description: Review autosaved session drafts (12-<agentId>/session-drafts/, status draft) and the current conversation, and promote them into canonical memory (memory_active, memory_decisions, memory_corrections). Use for "세션 정리", "메모리 정리", "session summary", "초안 정리", or when wrapping up long work.
---

# Session Summary — promote drafts to canonical memory

Scope: what the user asked for — `current` (this conversation), `drafts`, or `all` (default = current conversation + unreviewed drafts)

1. Get the unreviewed drafts with `node "<plugin>/scripts/memory.js" status` and `drafts`.
   For a proposal-first structured promotion, use `CLI op memory_consolidate --vault "<vault>" --runtime "<runtime>" --agent-id "<agentId>" --source <draft> --json`, review with `promotion show`, and apply only after user approval. Run it again on the resulting drawer to propose wing updates. The manual steps below remain available for ad hoc cleanup.
2. Read each draft (and the current conversation if `current`) and extract only:
   - **Meaningful finished work** → `done "<what/where/output location>"`
   - **Ongoing work, next actions** → edit Current Focus/Blockers in memory_active
   - **Durable decisions, user preferences** → `decision` (`--by user` if the user said it)
   - **My process mistakes** → `correction`
   - Improvement ideas → `backlog`
   Skip anything already in memory (check with `search`). Trivial sessions (one or two questions) promote nothing. Write entries in the configured language (`Language:` line of the session-start context).
3. Hermes drafts normally leave `transcript:` empty; if non-empty read parts of it only when needed, otherwise use the draft sections and current conversation directly.
4. Check pending wiki promotion candidates (`CLI promote candidates --json`) and drain queued discoveries, field pitfalls, or project/architecture decisions into `wiki_promote` proposals (using `wiki-promote` rules: Core Wiki + `wiki/wings/` + locked `wiki/drawers/`, or mark trivial items `memory_only`) **before** pruning `Recently Done`. Make one proposal (and one drawer) per topic: group candidates by `topic_wings` and never batch several wings or unrelated items into one drawer.
5. Set processed drafts' frontmatter to `status: reviewed` and add `reviewed: YYYY-MM-DD`. Suggest deleting reviewed drafts older than 30 days to the user (do not delete them yourself).
6. If Recently Done in memory_active.md exceeds 15 lines, prune old lines.
7. Finally, report the promoted items briefly, grouped by file.
