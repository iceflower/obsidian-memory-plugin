---
name: obsidian-memory
description: Rules for persistent memory in the Obsidian vault (path = vaultPath in the plugin config). Use when saving or recalling facts, decisions, mistakes, or progress; when the user says "remember this", "save to memory", "what did we do last time", "record this decision", "기억해", "메모리에 저장", "지난번에 뭐 했지", "결정 기록", "vault/옵시디안 메모리"; or when memory needs updating after work. Covers any read/write of agent memory, shared decisions, corrections, or session drafts.
---

# Obsidian Memory — Hermes Agent operating rules

> The agent is the operator. Obsidian is the IDE. The vault is the memory.
> (port of [kkonstvol-lab/obsidian-memory](https://github.com/kkonstvol-lab/obsidian-memory), MIT)

This vault is the **primary memory store that persists across sessions**. Prefer it over Hermes' built-in `memory` tool (MEMORY.md / USER.md) for project work, decisions and corrections; keep the built-in memory for short user-profile facts only. Other agents (e.g. OpenCode on the same machine, Claude Code on other machines) may share the same vault, each with its own `12-<agentId>/`.

**Language:** these instructions are in English, but write every vault entry (memory, decisions, corrections, wiki pages, log lines) in the configured `language`, shown on the `Language:` line of the session-start context. Keep identifiers, paths, and commands as-is.

**Path notation:** `<vault>` means the configured `vaultPath`; `12-<agentId>/` is my private folder built from the configured `agentId`. Real values (`vaultPath`, `agentId`, `deviceId`, `language`, `python`) live in the plugin config file — `${HERMES_HOME:-~/.hermes}/obsidian-memory.json`, or `$OBSIDIAN_MEMORY_CONFIG` (precedence: `OBSIDIAN_*` env > file > defaults) — and are shown at the top of the session-start context and in `CLI status`. Check them there; do not guess paths from docs.

## Layout

```text
<vault>/                          # Obsidian vault (configured vaultPath)
├── 12-shared/                     # durable operating knowledge shared by all agents
│   ├── memory_decisions.md        # append-only decision log (most important)
│   ├── memory_projects.md         # (optional) project registry
│   ├── memory_tools.md            # (optional) tool/MCP/command-path contracts
│   └── memory_repos.md            # (optional) repo list
├── 12-<agentId>/                  # this Hermes agent's private memory
│   ├── memory_active.md           # current focus, blockers, recently done (live snapshot)
│   ├── memory_corrections.md      # my process mistakes (prepend-only)
│   ├── lessons/                   # reviewed operational lessons; active+human_reviewed rules are injected at session start
│   ├── memory_improvements_backlog.md
│   └── session-drafts/            # non-canonical drafts autosaved by hooks
├── 12-<other agent>/              # do not read/write (only on explicit user request)
├── wiki/                          # LLM Wiki (source-based knowledge) — rules: wiki/AGENTS.md
├── raw-sources/                   # RAW cache · converted · provenance manifest
├── templates/                     # wiki page templates
└── 12-shared/scripts, graph/      # shared operator/graph tools (Python)
```

For wiki work use the `wiki` skill (and `wiki-ingest`, `wiki-promote`, `wiki-lint`); for operator tools use `vault-ops`.

**Separation:** private = my own work context / shared = stable rules common to agents / wiki = source-based knowledge + distilled empirical/decision pages via `wiki-promote`. Do not dump raw operational noise into the wiki.

## What happens automatically (hooks)

| Event | Action |
|---|---|
| `pre_llm_call` (first turn of a session, and the first turn after a compaction) | Inject `memory_active` → `memory_decisions` → latest 3 `memory_corrections` → active+human-reviewed `lessons` rules → repo-relevant sections of projects/repos/tools into the user message |
| `pre_llm_call` / `post_tool_call` / `post_llm_call` / `on_session_end` / `post_compaction` / `on_session_finalize` | Record prompts, terminal commands and written/patched files, and refresh a **draft** in `12-<agentId>/session-drafts/` (not canonical; skipped for trivial sessions) |
| `transform_tool_result` (`terminal` with `git push`) | Append a memory-update reminder to the tool result |
| `pre_tool_call` (`terminal`, `write_file`, `patch`) | **Ask the user for approval** before edits to another agent's private folder, direct edits of `memory_decisions.md`, RAW overwrites and shared tool scripts (use the CLI instead) |

The plugin loads only when enabled (`hermes plugins enable obsidian-memory`). If memory context is missing at the start of a session, tell the user to check `hermes plugins` and the config file.

## Writing — use the CLI (handles format, date, attribution)

`CLI` is shown with its absolute path in the session-start context: `node "<plugin>/scripts/memory.js"`.

| Content | Command | Target |
|---|---|---|
| Finished work (meaningful only) | `CLI done "<what, where, result/location>"` | `12-<agentId>/memory_active.md` · Recently Done |
| Add current focus | `CLI focus "<text>"` | memory_active · Current Focus |
| Durable shared decision/rule/user preference | `CLI decision "<text>" --by user\|agent\|source` | `12-shared/memory_decisions.md` (append-only) |
| My logic/process mistake | `CLI correction --title T --error E --context C --cause R --fix F` | memory_corrections (prepended) |
| Improvement idea | `CLI backlog "<idea>" --impact H --effort L` | memory_improvements_backlog |
| Search | `CLI search "<regex>"` (`--all`: include other agents' folders) | all vault `*.md` |
| Approved scoped recall | `CLI recall "<query>" --cwd . --json` | current agent + shared active memory + Wiki; read-only candidates |
| Promote memory to Wiki | `CLI promote [candidates\|propose\|mark] ...` | Core Wiki + `wiki/wings/` + locked `wiki/drawers/` |
| Status / init / draft list | `CLI status` · `CLI init` · `CLI drafts` | |

- To **replace or tidy** Current Focus/Blockers in `memory_active.md`, editing directly with `patch` / `write_file` is fine (my private file). Move finished focus items to Recently Done; when Recently Done exceeds 15 lines, prune the oldest — it is a live snapshot, not a journal.
- Update `12-shared/memory_projects.md`, `memory_tools.md`, `memory_repos.md` per `## name` section with your file edit tools (editing existing sections is OK; never delete content written by other agents).

## Write routing

| Situation | Destination |
|---|---|
| Preference/rule the user stated ("remember…", "from now on…") | `decision --by user` |
| Architecture/path/policy decision spanning sessions or agents | `decision` |
| Location/access method of a project, server, or tool (no passwords) | `memory_projects`/`memory_tools` section or `decision` |
| Progress and next steps of current work | `memory_active` (focus / done) |
| A wrong assumption, wrong path, or risky operation I made | `correction` |
| Durable decision, field pitfall, or work discovery for the wiki | `CLI promote` (`wiki-promote` skill) → Core Wiki / `wiki/wings/` |
| Knowledge from source documents | not memory → `wiki/` (INGEST via the wiki skill) |

**Never write:** password/token/key contents (record only the location), anything derivable from code or git history, things meaningful only to this conversation, duplicates. Before writing, check duplicates with `CLI search` → update if found.

## Reading (load order)

1. Use the memory context already injected on the first turn.
2. If more is needed, `CLI search` → read the relevant files.
3. Unless doing a broad audit, read at most 2 extra files (load narrowly).
4. Files, paths, and commands in memory are **facts as of when written**. Verify they exist before acting on them.

## Core rules

1. **Private means private:** never read or write other agents' `12-*/` folders (except audits the user explicitly requests).
2. **Shared means durable:** only stable rules go to shared. Temporary notes go to private.
3. **Append with attribution:** decisions carry date, source, and Status (the CLI handles this). To reverse a decision, do not delete the old line; with user approval set it to `Status: superseded` and add a new decision.
4. **No performative writes:** write only when it makes future work safer, faster, or more accurate.
5. **Obsidian conventions:** the filename is the title, so do not add an H1 equal to the filename. New files start with frontmatter (`type`, `updated`). Internal links use `[[wikilink]]`.
6. **Watch paths:** the CLI manages paths, so never create nesting like `12-<agentId>/12-<agentId>/`. When creating files directly, verify the path relative to the vault root.
7. When finishing work with a meaningful change, record `done` and tell the user in one line what was saved.

## Session drafts

Files in `session-drafts/` with `status: draft` are non-canonical. Review them with the `obsidian-memory:session-summary` skill, promote to canonical files, and mark the draft `status: reviewed`.

## References (upstream)

- `references/memory-schema.md` — memory roots, file formats, load order
- `references/wiki-schema.md` — wiki page types, frontmatter, INGEST/QUERY/LINT details
- `references/setup.md`, `graphify.md`, `bridge-health.md`, `operator-runtime.md`, `promotion-workflows.md`, `workflow-discipline.md`, `memory-qualification.md`, `release-safety.md`, `routing-feedback-ledger.md`
