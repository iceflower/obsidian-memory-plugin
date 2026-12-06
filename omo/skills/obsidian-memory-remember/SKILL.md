---
name: obsidian-memory-remember
description: Immediately save a fact, preference, or decision the user gave into the Obsidian memory vault. Use for "remember this", "save this to memory", "이거 기억해", "메모리에 저장해", "앞으로는 ~하도록 기억해".
---

# Remember

To remember: what the user asked to remember.

(If unclear, infer from the recent conversation what the user wants remembered; if unclear, ask in one sentence.)

1. Pick the destination per the write routing table in the `obsidian-memory` skill:
   - User preference, rule, or durable decision → `decision --by user`
   - State of ongoing work → `focus` or `done`
   - Correction of my mistake → `correction`
   - Project/tool info → the matching section of `12-shared/memory_projects.md` / `memory_tools.md` (file edit tools)
2. First check for duplicates with `node "<plugin>/scripts/memory.js" search "<key terms>"`. If it exists, update instead of adding (for a decision: with user confirmation, mark superseded + add a new line).
3. Write it so it is understandable later without context: what / where / why (if the user gave a reason). Convert relative dates to absolute. Never store password or token values, only their location. Write the entry in the configured language (`Language:` line of the injected session context).
4. After recording via the CLI, briefly tell the user **which file and which line** was saved.
