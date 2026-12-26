# Book-to-Skills Factory

Turn books (PDF, EPUB, Markdown, plain text) into reusable, job-oriented skills.
Trigger it with `/learn <book>` or by saying "create skills from book <book>".

The factory organizes skills around **jobs-to-be-done**, not chapters. One chapter can
yield several skills, and several chapters (or books) can feed one skill. When a new book
overlaps an existing skill, the skill is **updated or refined, never overwritten**.

## The 5-stage pipeline (`/learn <book>`)

| Stage | Name | What happens | Output |
|-------|------|--------------|--------|
| 1 | **Ingest** | `scripts/ingest_book.py` extracts text from PDF/EPUB/MD/TXT and splits it by chapter headings, or into overlapping ~3,500–5,000-word chunks when no chapter markers exist. | `staging/<book-slug>/manifest.json`, `chapters/*.md`, `toc.md` |
| 2 | **Triage** | Label every section in `toc.md` as `core-method`, `case-study`, or `philosophy`. Only core-method sections produce skills; case studies become short worked examples; philosophy becomes guardrails or context. | `manifest.json` chapters with `triage_label` set |
| 3 | **Capability tree** | Build a 3-level tree: **Domain** (skill family / specialist agent) → **Capability / Job** (one `SKILL.md`) → **Atomic artifacts** (checklists, scripts, decision rules, anti-patterns). Split a chapter into two capabilities only when the trigger and the output both differ. Validate against `templates/capability-tree.schema.json`. | `staging/<book-slug>/capability-tree.json` |
| 4 | **Extract** | Fill one `templates/procedural-card.md` per capability: Trigger, Inputs, Procedure / Decision Rules, Anti-Patterns, Source Provenance. Before writing, run `registry_manager.py search` to find overlap. | `staging/<book-slug>/cards/*.md` |
| 5 | **Merge, write, register** | Apply the 4-way merge rules, write or update `skills/<skill-id>/SKILL.md` from `templates/skill-template.md`, store book-specific depth in `skills/<skill-id>/references/<book-slug>.md`, run `validate_skills.py`, then update the registry with `upsert-capability` and `record-book`. | skills + updated registry |

### Stage commands

```bash
cd /workspace/book-to-skills

# Stage 1
python3 scripts/ingest_book.py --input /path/to/book.pdf --title "Book Title" --author "Author Name"

# Stage 4/5: check for overlap before writing any skill
python3 scripts/registry_manager.py search --query "anchor a price in negotiation"

# Stage 5: validate
python3 scripts/validate_skills.py skills/
python3 scripts/validate_skills.py skills/anchor-price/SKILL.md --json

# Stage 5: register
python3 scripts/registry_manager.py upsert-capability \
  --id negotiation-anchor-price --domain negotiation --job "Anchor a price" \
  --skill-id anchor-price --trigger "Use when opening a price negotiation" \
  --book never-split-the-difference
python3 scripts/registry_manager.py record-book \
  --slug never-split-the-difference --title "Never Split the Difference" --author "Chris Voss" \
  --input /path/to/book.pdf --chapters-total 10 --chapters-core 7 \
  --created anchor-price,label-emotions --updated prepare-negotiation
python3 scripts/registry_manager.py stats
```

## Large-Book Map-Reduce & Rolling State Ledger

A 1,000–2,000+ page book can hold hundreds of chapters. Putting all of them, or all of
their extracted cards, into one context window causes context rot, timeouts, and lost
detail. `scripts/batch_planner.py` splits the work into small batches and keeps every
piece of progress on disk, so the book is processed by **many fresh-context agent runs**.
Each run reads only its own batch plus a compact digest of what earlier runs learned.
If a run stops, the next one resumes from the ledger instead of starting over.

State lives in `staging/<book-slug>/state/`:

| File | Purpose |
|------|---------|
| `batches.json` | The batch plan: consecutive chapters grouped so each batch stays at or under `--max-words` (default 8,000). |
| `book-ledger.json` | The rolling state ledger: `phase`, `glossary`, `discovered_capabilities`, and `batch_status` for every batch. |
| `reduce-plan.json` | Phase B output: card fragments clustered by tentative capability and domain, plus one synthesis worker per skill. |
| `ledger.lock` | Advisory lock. Every ledger update is a locked read-modify-write that is saved to a temp file and swapped in with `os.replace`, so parallel workers never corrupt or overwrite each other's JSON. |

The file formats are documented in `templates/mapreduce-state.schema.json`.

### Phase A: Map (parallel fresh-context workers)

1. `batch_planner.py plan --slug <slug> [--max-words 8000]` reads `manifest.json`. If triage
   is done, chapters marked `skip` or `philosophy` are left out. If every chapter is still
   `pending`, all chapters are included. A chapter that is larger than `--max-words` on its
   own becomes its own batch and is flagged `oversized` with a warning.
2. The orchestrator calls `batch_planner.py next-batches --slug <slug> --limit 4 --claim`.
   The command returns the next pending batches, with chapter file paths and word counts,
   and marks them `in_progress`. It also returns a `ledger_digest`: the glossary terms plus
   the IDs, job titles, and domains of the capabilities discovered so far. The digest is
   trimmed to stay under 1,500 tokens (`--digest-tokens`).
3. **Each batch goes to its own fresh worker.** The worker reads only that batch's chapter
   files and the digest. It writes procedural cards to `staging/<slug>/cards/`, naming them
   `<batch-id>-<capability>.md`, and writes a small glossary JSON and a capabilities JSON.
4. The worker (or the orchestrator) reports back with
   `complete-batch --slug <slug> --batch-id batch-01 --cards ... --glossary-file ... --capabilities-file ...`.
   New glossary terms are merged, and the first definition of a term is kept so terminology
   stays stable. Capabilities that already exist get their `chapters` and `card_files`
   combined rather than replaced. When every batch is `done`, `phase` moves to `reduce`
   automatically.
5. Repeat step 2 until no pending batches remain. Batches that are still `in_progress`
   belong to workers that are running. If a worker died, `next-batches --reclaim-stale`
   offers `in_progress` batches older than `--stale-minutes` (default 60) again. A batch
   marked with `fail-batch` can be retried with `next-batches --retry-failed`.

### Phase B: Reduce (cluster across the whole book)

`batch_planner.py reduce-plan --slug <slug>` reads `book-ledger.json` and only the
frontmatter, headings, and metadata table at the top of each `cards/*.md` file (at most the
first 80 lines). It never reads raw book text. It writes `state/reduce-plan.json`, which
groups every card fragment by tentative capability within its domain and flags capabilities
whose fragments came from more than one batch (`cross_batch`). It also lists cards it could
not assign and card files the ledger names that are missing. The reduce step can merge
near-duplicate capabilities, settle domains, and check each capability against the registry
with `registry_manager.py search`, all from compact headers instead of the book.

### Phase C: Synthesis (one fresh worker per skill)

`reduce-plan.json` → `synthesis_workers` lists one worker per capability (`synth-01`,
`synth-02`, …) with the card files that worker needs. Each fresh worker reads only its own
cards, applies the 4-way merge rules against the registry, and writes or updates that one
`SKILL.md` plus `references/<book-slug>.md`. Record phase changes with
`set-phase --phase synthesize` and `set-phase --phase done`.

### Resuming and checkpoints

All progress is checkpointed in `book-ledger.json` after every claim and completion.

```bash
python3 scripts/batch_planner.py status --slug <slug>          # human-readable
python3 scripts/batch_planner.py status --slug <slug> --json   # machine-readable
```

`status` shows the phase, how many batches are done, in progress, pending, or failed, the
percent complete, the glossary size, the number of cards extracted, stale `in_progress`
batches, and the exact next step (`resume:`), for example
`continue Phase A (map): run next-batches --claim; next pending batch-04`.
To resume, run `status`, then `next-batches --claim`, and hand out only the batches it
returns. `plan` refuses to overwrite a ledger that already has progress unless you pass
`--force`.

### Map-Reduce commands

```bash
cd /workspace/book-to-skills
python3 scripts/batch_planner.py plan --slug <slug> --max-words 8000
python3 scripts/batch_planner.py next-batches --slug <slug> --limit 4 --claim
python3 scripts/batch_planner.py complete-batch --slug <slug> --batch-id batch-01 \
  --cards batch-01-anchor.md,batch-01-label.md \
  --glossary-file /tmp/batch-01-glossary.json \
  --capabilities-file /tmp/batch-01-capabilities.json --notes "ok"
python3 scripts/batch_planner.py status --slug <slug>
python3 scripts/batch_planner.py reduce-plan --slug <slug>
python3 scripts/batch_planner.py set-phase --slug <slug> --phase synthesize
```

Worker input files for `complete-batch`:

```json
// glossary: {"term": "short definition"}   (or {"glossary": {...}})
{"BATNA": "Best alternative to a negotiated agreement."}

// capabilities: a list (or {"capabilities": [...]})
[{"id": "negotiation-anchor-price", "tentative_domain": "negotiation",
  "job_title": "Anchor a price", "chapters": [3, 4],
  "card_files": ["batch-01-anchor-price.md"]}]
```

## 4-way merge rules for overlapping books

Search the Capability Index by **job**, not by book title. Then classify each extracted capability:

| Case | Rule |
|------|------|
| **Duplicate / reinforces** an existing rule | Do not bloat `SKILL.md`. Keep the sharper phrasing and add the new book as a supporting citation in `references/<book-slug>.md` and in Source Provenance. Still append the book to `source_books`. |
| **Refines** or adds an edge case | Append the new condition to the relevant step, e.g. "If this is a multi-party negotiation, also …", and cite the source inline. |
| **Contradicts** an existing book | Never silently overwrite. Turn the disagreement into a **decision branch**: "Use Author A's approach when X; use Author B's approach when Y", recorded in *Decision Branches (multi-book)*. |
| **Net-new** capability | Create a new skill from `templates/skill-template.md` and add it to the index under its domain. |

`upsert-capability` appends to `source_books` and never drops earlier books. Record the merge in the skill's Change Log.

## Primary-Text Index for Multi-Book Merges (SQLite FTS5)

When several books cover the same job, merging from summaries of summaries causes
**telephone-game drift**: each rewrite loses conditions, wording, and the author's actual
claim. `scripts/book_index.py` keeps the **exact original text** of every processed book in a
local SQLite FTS5 database, `registry/books.db`. Merge and critic agents can then pull the
original passages from all relevant books side-by-side and ground every merge decision in
what the authors actually wrote.

**How it works**

- After Stage 1 ingestion (and ideally after triage), run `book_index.py index --slug <book-slug>`.
  It reads `staging/<slug>/manifest.json` and the chapter files, and splits each chapter into
  paragraph/section passages of about 250–450 words. Each passage is stored exactly as written,
  with `book_slug`, `book_title`, `author`, `chapter_num`, `chapter_title`, and `passage_idx`.
- Passages go into a `passages` table plus an FTS5 index (`passages_fts`, porter stemming) that
  triggers keep in sync. A `books` table holds per-book metadata and counts.
- Re-indexing a book deletes and rewrites only that book's passages, in one transaction, so
  other books are untouched and nothing is duplicated.
- `query` ranks matches with BM25 across all indexed books, or only the books listed in
  `--books`. Plain words are matched as "all terms", and if nothing matches, as "any term".
  Quoted phrases and explicit `AND`/`OR`/`NOT` syntax are passed through. Results include the
  full exact passage text, a highlighted snippet, and chapter provenance. JSON output also
  groups results `by_book` for side-by-side comparison.

**Grounded multi-book merge (Stage 5)**

1. Find candidate overlaps with `registry_manager.py search` as usual.
2. For each overlapping capability, search the primary text of the new book **and** the books
   already cited by the existing skill:
   `book_index.py query --q "<capability keywords>" --books <new-book>,<earlier-book> --json`
3. Compare the exact passages side-by-side before choosing a merge case:
   - **Duplicate:** the passages make the same claim. Keep the sharper wording and cite both.
   - **Refinement:** one passage adds a condition or edge case the other lacks. Append it, quoting or closely paraphrasing the source.
   - **Contradiction:** the passages genuinely disagree. Write a decision branch that cites each author's own words and chapter.
4. Record provenance as `<book-slug>` chapter `<chapter_num>`, passage `<passage_idx>` in the skill's
   Source Provenance and in `references/<book-slug>.md`.

**Critic / verification pass**

Before publishing, a critic re-queries the index for each rule, threshold, or quote in the
generated `SKILL.md` and checks it against the exact passage. `book_index.py passage --slug S
--chapter N --passage I` fetches one exact passage by its provenance. Any rule that no
primary passage supports is flagged as drift and rewritten from the source text.

```bash
cd /workspace/book-to-skills
python3 scripts/book_index.py index --slug never-split-the-difference
python3 scripts/book_index.py query --q "anchor first offer" --limit 8
python3 scripts/book_index.py query --q "concession" --books never-split-the-difference,getting-to-yes --json
python3 scripts/book_index.py passage --slug getting-to-yes --chapter 3 --passage 2
python3 scripts/book_index.py list-books
python3 scripts/book_index.py stats
```

## /map-agents: Agent-to-Skill Mapping

`/map-agents` connects book-extracted skills (and user-created skills) to the agents that
should use them. It records the mapping in a registry and prepares an **idempotent** prompt
section for each agent, without ever overwriting the agent's core persona.

**Registry**

- `registry/agent-skill-map.json`: `version`, `updated_at`, `mappings[]` of
  `{ agent_id, agent_name, domains[], skills: [{ skill_id, trigger, reason, source_books[] }], last_synced_at }`,
  plus `unmapped_domains[]`.
- `registry/agent-skill-map.md`: a readable table, regenerated on every change.

**Workflow (`scripts/agent_mapper.py`)**

1. `scan-agents` lists every agent from `/home/box/agent-data/agents/*/profile.json` (folder name =
   `agent_id`, plus `name`, `title`, `description`).
2. `propose` scores each skill in `capability-index.json`, plus user skills in
   `/home/box/agent-data/workflows/*/SKILL.md`, against each agent's name and description. It
   returns `proposed_mappings` (best agents per skill, with score and matched keywords) and
   `unmapped_skills` (no strong match, so candidates for a new domain specialist agent).
   Proposals are suggestions only; confirm them before saving.
3. `set-mapping` upserts an agent's skills. By default it merges with the agent's existing
   skills; `--replace` replaces them. Triggers and source books are filled from the capability
   index. It then regenerates the Markdown table.
4. `render-prompt` reads the agent's current description and adds or replaces **only** this
   delimited block:

   ```
   <!-- BOOK-SKILLS:START -->
   ## Assigned Book Skills
   Load these skills from the shared library when their trigger applies:
   - `<skill_id>`: <trigger> (sources: <books>)
   <!-- BOOK-SKILLS:END -->
   ```

   It prints `new_description` and a diff summary (action, block counts, persona preserved,
   idempotent on rerun). Running it repeatedly gives the same text: an existing block is
   replaced in place, accidental duplicate blocks are collapsed, and the rest of the persona
   is kept verbatim. The script never writes agent profiles. Applying `new_description` to an
   agent is a separate step that needs approval; afterwards record it with
   `mark-synced --agent-id <id>`.
5. `status` shows agents mapped, skills mapped, and capability-index skills not yet mapped to
   any agent.

```bash
cd /workspace/book-to-skills
python3 scripts/agent_mapper.py scan-agents
python3 scripts/agent_mapper.py propose --json
python3 scripts/agent_mapper.py set-mapping --agent-id <id> --agent-name "<name>" \
  --skills accessibility-audit --domains accessibility --reason "Owns accessibility reviews"
python3 scripts/agent_mapper.py render-prompt --agent-id <id> --json
python3 scripts/agent_mapper.py mark-synced --agent-id <id>
python3 scripts/agent_mapper.py status
```

## Skill Packs & Bottom-Up Persona Synthesis

A **Skill Pack** is a curated bundle of related skills (recommended 4–8, hard warning above 10)
for one job. Each pack records an explicit **Job + Audience/Voice** (`job_and_voice`), so books
are grouped by the job and voice they serve, not just by a broad topic. That keeps conflicting
philosophies from being mixed blindly. Packs also carry shared `mental_model_principles` and
`tradeoff_rules` for resolving tensions between books.

**Registry:** `registry/skill-packs.json` holds `version`, `updated_at`, and `packs[]`. Each pack has
`pack_id`, `name`, `domain`, `job_and_voice`, `skills[]`, `mental_model_principles[]`,
`tradeoff_rules[]`, `assigned_agent_id`, `assigned_agent_name` (null until attached), `created_at`,
and `updated_at`.

**Default path (tried and tested): attach the pack to an existing agent.**
`assign-pack` records the agent on the pack, merges the pack's skills into
`agent-skill-map.json` (keeping skills already mapped), warns if the agent goes above the
10-skill anti-bloat cap, and regenerates `agent-skill-map.md`. Then `render-prompt` produces the
agent's description with the idempotent `BOOK-SKILLS` block. Apply it only after approval.

**Experimental path: Bottom-Up Persona Synthesis (approval-gated).**
`synthesize-persona` drafts a new specialist agent from a pack, using
`templates/persona-synthesis-template.md`. It checks:

1. The pack has at least 4 cohesive skills (skills in the pack's domain). Otherwise `eligible: false`.
2. No existing agent already strongly matches the pack's domain or skills, and the pack is not
   already assigned. If one does, it recommends `assign-pack` to that agent and returns
   `eligible: false`.
3. If several source books are represented and `tradeoff_rules` is empty, it adds a Mode-Switch reminder.

`--force` drafts anyway and lists the checks it skipped under `warnings`. The output is
`suggested_agent_name`, `draft_description`, `warnings[]`, and `eligible`. The draft has three lean parts:

- **Part 1: Mental Model & Taste**: how the agent thinks, judges quality, and talks. No step-by-step skill duplication.
- **Part 2: Default Trade-Off & Mode-Switch Rules**: how competing philosophies and contexts across books are resolved.
- **Part 3: Assigned Skill Pack**: the curated routing list inside `<!-- BOOK-SKILLS:START -->` … `<!-- BOOK-SKILLS:END -->`.

The draft is marked **Experimental — requires user approval before CreateAgent**. The script
never creates or updates agents.

```bash
cd /workspace/book-to-skills
python3 scripts/agent_mapper.py create-pack --id negotiation-pack --name "Negotiation" \
  --domain negotiation --job-voice "Job: ... Audience/Voice: ..." \
  --skills prepare-batna,anchor-price,label-emotions,calibrated-questions \
  --principles "Separate people from the problem|Know your walk-away point" \
  --tradeoffs "Interest-based bargaining for ongoing relationships|Tactical empathy when adversarial"
python3 scripts/agent_mapper.py list-packs
python3 scripts/agent_mapper.py assign-pack --pack negotiation-pack --agent-id <id> --agent-name "<name>"
python3 scripts/agent_mapper.py synthesize-persona --pack negotiation-pack --json
```

## Directory structure

```
book-to-skills/
├── README.md
├── registry/
│   ├── capability-index.json     canonical index (version, updated_at, domains[], capabilities[])
│   ├── capability-index.md       readable table, regenerated on every upsert
│   ├── books-processed.json      processing log (version, books[])
│   ├── books.db                  SQLite FTS5 primary-text index (created by book_index.py)
│   ├── agent-skill-map.json      Agent-to-Skill Mapping Registry
│   ├── agent-skill-map.md        readable mapping table
│   └── skill-packs.json          Skill Packs registry
├── scripts/
│   ├── ingest_book.py            Stage 1 ingestion and chapter splitting
│   ├── registry_manager.py       search / upsert-capability / record-book / stats / render-md
│   ├── validate_skills.py        SKILL.md quality + overlap checks
│   ├── batch_planner.py          large-book Map-Reduce batches + rolling state ledger
│   ├── book_index.py             SQLite FTS5 primary-text passage index
│   └── agent_mapper.py           /map-agents: map skills to agents, render prompt blocks
├── templates/
│   ├── capability-tree.schema.json
│   ├── procedural-card.md
│   ├── skill-template.md
│   ├── book-reference-template.md
│   ├── mapreduce-state.schema.json
│   └── persona-synthesis-template.md
├── staging/                      one folder per ingested book (working area)
│   └── <book-slug>/
│       ├── manifest.json
│       ├── toc.md
│       ├── chapters/01-<slug>.md ...
│       ├── cards/                procedural cards written by Phase A map workers
│       └── state/                batches.json, book-ledger.json, reduce-plan.json
├── skills/                       generated skills (created as books are processed)
│   └── <skill-id>/
│       ├── SKILL.md
│       └── references/<book-slug>.md
├── skill-bundle/                 portable copy for installing the pipeline as a skill
    ├── scripts/                  ingest_book.py, registry_manager.py, validate_skills.py, batch_planner.py, book_index.py, agent_mapper.py
    └── references/               the four templates + mapreduce-state.schema.json + persona-synthesis-template.md
└── map-agents-bundle/            portable copy for installing /map-agents as a skill
    ├── scripts/                  agent_mapper.py
    └── references/               persona-synthesis-template.md
```

## CLI reference

### `scripts/ingest_book.py`

```
--input, -i PATH     .pdf, .epub, .md or .txt (required)
--title TITLE        default: file metadata, first H1, or filename
--author AUTHOR      default: file metadata or "Unknown"
--slug SLUG          default: slugified title
--chunk-words N      target chunk size when no chapters are detected (default 4500)
--overlap-words N    overlap between chunks (default ~8% of --chunk-words)
--staging-dir DIR    default: <project>/staging
--force              replace an existing staging folder for the slug
--json               print manifest.json
```

PDF text comes from `pdftotext` (poppler-utils), with `pypdf` or PyMuPDF as fallbacks if installed.
EPUB parsing uses only the Python standard library (`zipfile`, `xml.etree`, `html.parser`) and
follows the spine order, using the EPUB navigation / NCX titles when present.
Scanned PDFs with no text layer must be OCR'd first.

Each manifest chapter has `index`, `title`, `kind` (`chapter`, `front-matter`, or `chunk`),
`word_count`, `char_count`, `file`, `triage_status: "pending"`.

### `scripts/registry_manager.py`

```
search --query TEXT [--limit N] [--threshold F] [--overlap-score F]   JSON matches, ranked
upsert-capability --id ID --domain D --job JOB --skill-id SLUG --trigger T --book BOOK [--status S]
record-book --slug S --title T --author A --input PATH --chapters-total N --chapters-core N
            [--created a,b] [--updated c,d]
stats [--json]
render-md
--registry-dir DIR   global option, default <project>/registry
```

### `scripts/validate_skills.py`

```
validate_skills.py PATH [PATH ...] [--json] [--strict] [--index FILE]
                   [--no-overlap-check] [--overlap-score F]
```

Checks YAML frontmatter (`name`, `description` that says when to use the skill), an actionable
procedure, anti-patterns / guardrails, and source provenance. It warns when the skill looks like
an existing capability in the index, unless that capability is the same skill being updated.
Exit code 0 = no errors (warnings allowed), 1 = errors (or warnings with `--strict`), 2 = bad usage.


### `scripts/batch_planner.py`

Global option: `--staging-dir DIR` (before the subcommand), default `<project>/staging`.

```
plan           --slug S [--max-words 8000] [--force] [--json]
next-batches   --slug S [--limit 4] [--claim] [--reclaim-stale] [--stale-minutes 60]
               [--retry-failed] [--digest-tokens 1500]            prints JSON
complete-batch --slug S --batch-id batch-01 [--cards a.md,b.md] [--glossary-file G.json]
               [--capabilities-file C.json] [--notes "..."]      prints JSON
fail-batch     --slug S --batch-id batch-01 [--notes "..."]
reduce-plan    --slug S [--force]                                 writes state/reduce-plan.json
status         --slug S [--json] [--stale-minutes 60]
set-phase      --slug S --phase map|reduce|synthesize|done
```


### `scripts/book_index.py`

Global option: `--db PATH` (before the subcommand), default `<project>/registry/books.db`.

```
index      --slug S [--title T] [--author A] [--staging-dir DIR]
           [--target-words 350] [--min-words 250] [--max-words 450] [--json]
query      --q "terms" [--books slug1,slug2] [--limit 8] [--json] [--full]
           [--mode auto|any|all|phrase] [--snippet-tokens 48]
passage    --slug S --chapter N --passage I [--json]
list-books [--json]
stats      [--json]
remove     --slug S
```


### `scripts/agent_mapper.py`

Global option: `--registry-dir DIR` (before the subcommand), default `<project>/registry`.

```
scan-agents   [--agents-dir DIR] [--json]
propose       [--agents-dir DIR] [--registry capability-index.json] [--workflows-dir DIR]
              [--map-file FILE] [--threshold 0.2] [--max-agents 3] [--json]
set-mapping   --agent-id ID --agent-name NAME --skills s1,s2 [--domains d1,d2] [--reason "..."]
              [--triggers FILE.json] [--remove s3] [--replace] [--mark-synced] [--map-file FILE] [--registry FILE]
render-prompt --agent-id ID [--agents-dir DIR] [--description-file FILE] [--map-file FILE] [--json]
mark-synced   --agent-id ID [--map-file FILE]
status        [--json] [--map-file FILE] [--registry FILE]
create-pack        --id ID --name NAME --domain D --job-voice "..." --skills s1,s2,...
                   [--principles "p1|p2"] [--tradeoffs "t1|t2"] [--packs-file FILE] [--registry FILE]
list-packs         [--packs-file FILE] [--registry FILE] [--json]
assign-pack        --pack ID --agent-id ID --agent-name NAME [--packs-file FILE] [--map-file FILE] [--registry FILE]
synthesize-persona --pack ID [--packs-file FILE] [--registry FILE] [--agents-dir DIR] [--force] [--json]
```

## Registry schemas

`capability-index.json`

```json
{
  "version": 1,
  "updated_at": "ISO-8601 or null",
  "domains": [{"id": "negotiation", "name": "Negotiation", "capability_ids": ["..."], "capability_count": 1}],
  "capabilities": [{
    "id": "negotiation-anchor-price",
    "domain": "negotiation",
    "job_title": "Anchor a price",
    "skill_id": "anchor-price",
    "trigger": "Use when opening a price negotiation",
    "source_books": ["book-slug"],
    "last_updated": "ISO-8601",
    "status": "active"
  }]
}
```

`books-processed.json`

```json
{
  "version": 1,
  "books": [{
    "slug": "book-slug",
    "title": "Book Title",
    "author": "Author",
    "input_path": "/path/to/book.pdf",
    "processed_at": "ISO-8601",
    "chapters_total": 10,
    "chapters_core": 7,
    "skills_created": ["skill-a"],
    "skills_updated": ["skill-b"]
  }]
}
```

## What makes a good generated SKILL.md

- A description that says **when** to load the skill and when not to.
- Actionable steps, decision rules, and branches instead of a chapter summary.
- An output format and a short worked example.
- Anti-patterns and guardrails.
- Source provenance (book + chapter) and pointers to `references/<book-slug>.md`.
- Lean core: dense tables, formulas, and long case studies stay in the reference files.
```
