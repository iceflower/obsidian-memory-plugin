# Setup Guide — First-Time Installation

Use this guide to deploy an Obsidian Memory system in a new vault.

---

## Step 1: Obsidian Plugins

Required:

- **Dataview** — query wiki pages by frontmatter.
- **Templater** — create pages from templates.

Recommended:

- **Obsidian Git** — sync markdown vault state through GitHub or another Git remote.
- **Tag Wrangler** — manage tags in bulk.

Configure Git sync only after `.gitignore` is in place, so RAW binaries are not accidentally committed.

---

## Step 2: Vault Folder Structure

Create:

```text
vault/
├── wiki/
│   ├── summaries/
│   ├── entities/
│   ├── concepts/
│   ├── synthesis/
│   ├── domains/
│   ├── wings/
│   └── drawers/
├── 12-shared/
│   ├── scripts/
│   └── graph/
├── 12-<agentId>/   (one per agent, e.g. 12-claude-<device>/)
├── raw-sources/
│   ├── converted/
│   ├── provenance/
│   ├── pdfs/
│   ├── 00 RAW INBOX/
│   └── quarantine/
└── templates/
```

If you use different agent names, create `12-{agent}/` folders instead.

---

## Step 3: Drop-In Files

Copy from `shared/vault/` (or run `CLI setup --apply` / `node install.mjs --setup-vault`):

| From | To | Purpose |
|------|----|---------|
| `shared/vault/wiki/AGENTS.md` | `wiki/AGENTS.md` | Vault schema and operator rules |
| `shared/vault/wiki/index.md` | `wiki/index.md` | Catalog |
| `shared/vault/wiki/log.md` | `wiki/log.md` | Operation log |
| `shared/vault/templates/wiki-summary.md` | `templates/wiki-summary.md` | Summary template |
| `shared/vault/templates/wiki-entity.md` | `templates/wiki-entity.md` | Entity template |
| `shared/vault/templates/wiki-concept.md` | `templates/wiki-concept.md` | Concept template |
| `shared/vault/templates/wiki-synthesis.md` | `templates/wiki-synthesis.md` | Synthesis template |
| `shared/vault/templates/wiki-domain.md` | `templates/wiki-domain.md` | Domain MOC template |
| `shared/vault/templates/drawer.md` | `templates/drawer.md` | Session/evidence drawer template |
| `shared/vault/templates/wing-project.md` | `templates/wing-project.md` | Project wing template |
| `shared/vault/templates/wing-person.md` | `templates/wing-person.md` | Person wing template |
| `shared/vault/scripts/*.py` | `12-shared/scripts/*.py` | Shared Python operator & release-gate tools |
| `shared/vault/graph/*.py` | `12-shared/graph/*.py` | Derived graph extraction & retrieval scripts |

---

## Step 4: Initial Memory Files

Create for each agent:

```text
12-{agent}/memory_active.md
12-{agent}/memory_corrections.md
12-{agent}/memory_improvements_backlog.md
12-{agent}/memory_heartbeat.md
12-{agent}/memory_metrics.md
```

Create shared files:

```text
12-shared/memory_decisions.md
12-shared/memory_routing.json
12-shared/memory_projects.md
12-shared/memory_tools.md
12-shared/memory_repos.md
```

See `references/memory-schema.md` for templates and routing guidance.

---

## Step 5: RAW/Git Policy

Recommended `.gitignore`:

```gitignore
# Local RAW cache (see shared/vault/gitignore)
raw-sources/pdfs/**
raw-sources/00 RAW INBOX/**/*.pdf
raw-sources/00 RAW INBOX/**/*.docx
raw-sources/00 RAW INBOX/**/*.odt
raw-sources/00 RAW INBOX/**/*.zip
raw-sources/00 RAW INBOX/**/*.{png,jpg,jpeg,gif,webp,mp3,wav,m4a,flac,ogg,aac}
raw-sources/quarantine/**

# Local operator & derived outputs
12-shared/graph/graphify-out/**
output/memory-operator/**
**/__pycache__/
**/*.pyc
**/*.tmp
**/*.lock

# Keep these tracked
!raw-sources/converted/**
!raw-sources/provenance/**
```

Git should usually track:

- `wiki/**`
- `raw-sources/converted/**`
- `raw-sources/provenance/**`
- `12-shared/**`
- `12-{agent}/**`
- docs, templates, routing, scripts

Git should usually not track:

- RAW PDF/DOCX/ZIP source binaries;
- temporary conversion output;
- quarantine conflicts unless intentionally documented as markdown.

---

## Step 6: Provenance Manifest

Create:

```text
raw-sources/provenance/raw-local-manifest.jsonl
raw-sources/provenance/README.md
```

Each RAW source should have a JSONL row with:

- `source_id`
- `source_filename`
- `source_type`
- `sha256`
- `size_bytes`
- `local_cache_path`
- `source_availability`
- `archive_status`
- `external_archive_uri`
- `converted_path`
- `wiki_summary_path`
- `import_batch_id`
- `updated_at`

Use this manifest even when RAW files are local-only. It gives Git-tracked markdown a verifiable source identity.

---

## Step 7: Optional Runtime Checks

Before configuring any external runtime, verify the plugin and repository scripts directly:

```bash
node --check install.mjs
node --check claude/scripts/guard.js
node --check claude/scripts/memory.js
node --check claude/scripts/autosave.js
PYTHONDONTWRITEBYTECODE=1 python3 -B shared/tests/run_all.py
python3 shared/vault/scripts/script_auditor.py --path shared/vault/scripts --path shared/vault/graph --json
```

The bundled graph and operator scripts run with Python 3 standard library only and require no external packages.

The bundled Control Tower scripts are optional, read-only by default, and tested with synthetic fixtures. Real private lessons and decision-review state belong under `12-{agent}/` in the user's vault, not in this public skill repository.

If your agent supports MCP or scoped filesystem access, configure narrow scopes:

- wiki scope: `wiki/`
- shared memory scope: `12-shared/`
- current agent private scope: `12-{agent}/`

Avoid giving a generic agent broad write access to every private memory folder.

---

## Step 8: Git Sync

Initialize after RAW policy:

```bash
cd {YOUR_VAULT_PATH}
git init
git remote add origin git@github.com:{YOUR_USERNAME}/{YOUR_VAULT_REPO}.git
git add .gitignore wiki 12-shared raw-sources/converted raw-sources/provenance templates
git commit -m "init: obsidian memory wiki system"
git push -u origin main
```

If using Obsidian Git on mobile:

- Pull on startup/open.
- Commit/push after editing.
- Keep attachments and RAW binaries out of Git unless intentionally small and safe.
- If mobile sync breaks, first inspect Obsidian Git auth/logs before changing vault files.

---

## Step 9: First Log Entry

Add to `wiki/log.md`:

```markdown
## YYYY-MM-DDTHH:MM — INIT | System initialization

- Created: wiki/, 12-shared/, 12-{agent}/, raw-sources/, templates/
- Created: schema, index, log, templates
- Policy: Git tracks wiki/converted/provenance/memory; RAW binaries stay local by default
- Notes: Obsidian Memory system initialized.
```

---

## Ready Check

Before the first real ingest:

- `wiki/index.md` exists.
- `wiki/log.md` exists.
- At least one private `12-{agent}/memory_active.md` exists.
- `12-shared/memory_decisions.md` exists.
- RAW binaries are ignored by Git.
- Provenance manifest path exists.

Next step: run a small INGEST or QUERY test before bulk importing a large folder.
