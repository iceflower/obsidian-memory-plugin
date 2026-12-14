---
description: Review auto-saved session drafts and the current conversation, promoting them to canonical memory
---

Scope: `$ARGUMENTS` (current | drafts | all; empty = all = current conversation + unreviewed drafts)

1. Check the unreviewed draft count with `memory_list`, and read drafts with `status: draft` under `12-<agentId>/session-drafts/` (your private folder, shown in the memory context header) via `memory_read`. Do not read other agents' drafts (other `12-*/` private folders).
2. From each draft (and the current conversation if `current`/`all`), extract only:
   - **Completed meaningful work** → `memory_done` ("what/where/result location")
   - **Still in progress / next actions** → update Current Focus/Blockers in memory_active.md (`memory_focus` or edit tools)
   - **Durable decisions / user preferences** → `memory_decision` (attribution "user" if stated by the user)
   - **My process mistakes** → `memory_correction`
   - Improvement ideas → `memory_backlog`
   Skip anything already reflected in memory (verify with `memory_search`). Promote nothing from trivial sessions (a couple of Q&As).
3. Check pending wiki promotion candidates with `memory_wiki_promote` action=`candidates` and drain queued discoveries, field pitfalls, or project/architecture decisions into `wiki_promote` proposals (follow `/obsidian-memory:wiki-promote`: Core Wiki + `wiki/wings/` + locked `wiki/drawers/`, or mark trivial items `memory_only`) **before** pruning `Recently Done`. Make one proposal (and one drawer) per topic: group candidates by `topic_wings` and never batch several wings or unrelated items into one drawer.
4. Change the frontmatter of processed drafts to `status: reviewed` and add `reviewed: YYYY-MM-DD` using edit tools. For drafts reviewed over 30 days ago, suggest deletion to the user (do not delete yourself).
5. If Recently Done in memory_active.md exceeds 15 lines, prune older lines.
6. At the end, briefly report the promoted items per file. Write vault entries and respond to the user in the configured language (`Language:` line of the memory context).

Never use another agent's memory CLI such as the Claude Code plugin's memory.js (it records under that agent's id). Always use memory_* tools.
