---
description: Immediately store user-provided facts, preferences, and decisions in the Obsidian memory vault
---

To remember: $ARGUMENTS

(If empty, identify what the user wants remembered from the recent conversation; if unclear, ask in one sentence.)

1. Pick the destination:
   - User preference/rule/durable decision → `memory_decision` (attribution: "user")
   - Ongoing work status → `memory_focus` or `memory_done`
   - Correction of my mistake → `memory_correction`
   - Project/tool info → the matching section of `12-shared/memory_projects.md` / `memory_tools.md` (use edit tools)
2. Check for duplicates first with `memory_search`. If it already exists, update instead of adding. If an existing decision must change, get user confirmation and record the replacing fact as a new line (memory_decisions.md is append-only).
3. Write so it is understandable when read later without context: what/where/why (if the user stated a reason). Convert relative dates to absolute dates. Never store passwords or token values — record only their location.
4. Always record via memory_* tools (never run another agent's memory CLI such as the Claude Code plugin's memory.js; it records under that agent's id). After saving, briefly tell the user **which file and which line was stored**. Write vault entries and respond to the user in the configured language (`Language:` line of the memory context).
