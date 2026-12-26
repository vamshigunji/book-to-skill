---
name: "learn"
description: "Use this when the user invokes /learn or asks to create skills from a book (PDF, EPUB, Markdown, text, or notes) to run the full Map-Reduce extraction, SQLite primary-text 4-way merge, and QA pipeline."
---
# /learn — Book-to-Skills Extraction Workflow

Turn any book—from a 50-page guide to a 2,000-page reference (PDF, EPUB, Markdown, text, or notes)—into reusable, non-overlapping Grok Bot skills, merging overlapping books against exact primary text without overwriting prior knowledge.

## Trigger
Run this workflow whenever the user invokes `/learn <book>`, `/learn --resume <book-slug>`, or asks to "create skills from book", "extract skills from this PDF/EPUB", or "turn this book into skills".

## Inputs
- A file path or uploaded file (`.pdf`, `.epub`, `.md`, `.txt`)
- Book title + author (if no file is attached, ask for the file/notes)
- Optional: `--resume <book-slug>` to continue an interrupted large-book run

## End-to-End Pipeline

### Stage 0 — Ingest & Index Primary Text
1. Split the book into chapter chunks and a table of contents under `/workspace/book-to-skills/staging/<book-slug>/`:
   ```bash
   python3 /workspace/book-to-skills/scripts/ingest_book.py \
     --input "<path-to-book>" \
     --title "<Book Title>" \
     --author "<Author>" \
     --slug "<book-slug>"
   ```
2. Index the book's exact primary text into the local SQLite FTS5 database (`/workspace/book-to-skills/registry/books.db`) so multi-book merges and critic passes always compare original passages side-by-side:
   ```bash
   python3 /workspace/book-to-skills/scripts/book_index.py index \
     --slug "<book-slug>" --title "<Book Title>" --author "<Author>"
   ```

### Stage 1 & 2 — Chapter Triage & Capability Tree
Load and follow `book-triage-and-tree` (or coordinate `Book Triage & Tree Architect`):
1. Tag each chapter as `Core Method`, `Case Study / Story`, or `Philosophy / Context` (mark non-procedural chapters `skip` or `philosophy` in `manifest.json`).
2. For small books (<20,000 words), build `staging/<book-slug>/capability-tree.json` directly.
3. For large books (≥20,000 words, including 500–2,000-page books), use the **Map-Reduce + Rolling State Ledger** flow below so no worker ever suffers context rot.

### Stage 3 — Fresh-Context Map-Reduce Extraction (Large Books)
Never feed a whole book into a single prompt. Keep each worker to ~8,000 words max:
1. **Plan token-safe batches:**
   ```bash
   python3 /workspace/book-to-skills/scripts/batch_planner.py plan \
     --slug "<book-slug>" --max-words 8000
   ```
2. **Map loop (parallel fresh-context workers):**
   - Fetch the next pending batches plus the compact `<1,500`-token rolling `ledger_digest` (glossary + capabilities seen so far):
     ```bash
     python3 /workspace/book-to-skills/scripts/batch_planner.py next-batches \
       --slug "<book-slug>" --limit 4 --claim
     ```
   - Spawn one fresh worker per batch following `book-method-extractor`. Each worker reads ONLY its batch's chapter files + the compact `ledger_digest`, writes 5-field Procedural Card fragments (`cards/<batch-id>-<concept>.md`) with exact chapter/passage citations, and records completion atomically:
     ```bash
     python3 /workspace/book-to-skills/scripts/batch_planner.py complete-batch \
       --slug "<book-slug>" --batch-id "<batch-id>" \
       --glossary-file "<glossary.json>" --capabilities-file "<caps.json>"
     ```
   - If interrupted at any point, check progress with `batch_planner.py status --slug <book-slug>` and resume via `next-batches --claim` (use `--reclaim-stale` or `--retry-failed` if needed).
3. **Phase B Reduce (cluster without re-reading raw pages):**
   Once all batches are `done`, generate the clustering manifest from card headers and the ledger only:
   ```bash
   python3 /workspace/book-to-skills/scripts/batch_planner.py reduce-plan --slug "<book-slug>"
   ```

### Stage 4 — Primary-Text Grounded 4-Way Merge & Draft Skills (1 Skill per Fresh Worker)
Load and follow `skill-merge-and-reconcile` (or coordinate `Skill Extractor & Merger`):
1. Check every capability against `registry/capability-index.json` via `registry_manager.py search --query "<job>" --top 5`.
2. Whenever a capability overlaps an existing skill from prior books, generate 3–5 synonym/concept queries and pull the exact original passages side-by-side before merging:
   ```bash
   python3 /workspace/book-to-skills/scripts/book_index.py query \
     --queries "<concept>" "<synonym>" "<other author's term>" --mode any --limit 12 --json
   ```
3. Apply the 4-way merge rules (**Reinforce**, **Append Edge Case**, **Contradiction Decision Branch**, or **Net-New**) — never silently overwrite prior books and never merge summaries of summaries.
4. Validate all staged drafts:
   ```bash
   python3 /workspace/book-to-skills/scripts/validate_skills.py \
     --path /workspace/book-to-skills/staging/<book-slug>/skills
   ```

### Stage 5 — Source-Grounded Stress-Test, Publish & Update Registry
Load and follow `skill-stress-tester` (or coordinate `Skill Stress-Tester`):
1. Run 2–3 realistic prompts (standard, anti-pattern trap, and contradiction branch for merged skills) and verify key rules against primary passages via `book_index.py query` so generic LLM advice doesn't sneak in.
2. Publish every passing skill to the shared library via `UpdateSkill` (`action: "write"`, `scope: "user"`, passing its skill folder so `references/<book-slug>.md` is bundled).
3. Update the registry:
   ```bash
   python3 /workspace/book-to-skills/scripts/registry_manager.py upsert-capability ...
   python3 /workspace/book-to-skills/scripts/registry_manager.py record-book ...
   ```
4. Report all **net-new skills created**, **existing skills refined/merged** (highlighting new decision branches), and **chapters skipped**.

## Guardrails
- Never feed an entire long book into one context window.
- Never overwrite or delete an earlier book's `references/<prior-book>.md` when merging.
- Always resolve multi-book overlaps/contradictions against exact primary passages from `registry/books.db`.

## Pipeline Rules Added After the Two-Book Test

### PDF ingest: bookmarks first, table of contents only as a fallback
`ingest_book.py` reads top-level PDF bookmarks first. When at least 2 usable bookmarks exist, each section keeps its real bookmark title and exact `start_page` / `end_page`. When a PDF has no bookmarks, it falls back to heading detection. If that finds 2 or fewer sections, it writes size chunks and sets `"needs_toc_fallback": true` with `"toc_preview_pages": [1, 2, ..., 10]`. If the manifest has `needs_toc_fallback: true`, read those preview pages for a printed table of contents and re-split by those titles and pages. Do not treat the size chunks as chapters.

`total_words` is the extracted book text. Section `word_count` values are unique words, so they sum to `total_words`. Overlap copied into the next size chunk is reported separately as `overlap_words_included`.

### Anti-bloat consolidation
Merge a new capability into an existing skill unless the new capability has BOTH a genuinely distinct trigger AND a distinct executable workflow. A different chapter title, author vocabulary, or example is not enough to create a new skill.

### Query expansion before any cross-book merge
Before comparing books, generate 3–5 synonym or concept queries for the capability (for example `ReAct`, `tool loop`, `run loop`, `function calling`). Run them with OR matching:
```bash
python3 /workspace/book-to-skills/scripts/book_index.py query \
  --queries "ReAct" "tool loop" "run loop" --mode any --limit 12 --json
```
The default query mode is `any` (OR). Use `--mode all` only when every term must appear. Results are deduplicated by `(book_id, passage_id)` and sorted by best BM25.

### Semantic overlap judgment
Always review the top 5 candidates from:
```bash
python3 /workspace/book-to-skills/scripts/registry_manager.py search \
  --query "<job title and key terms>" --top 5
```
Any candidate with score >= 0.15 is marked `needs_semantic_review: true`. Never skip a merge based solely on a low keyword score or on `likely_overlap: false`. The agent decides whether two capabilities truly overlap, by reading the candidate jobs, triggers, and primary passages.

### Semantic agent-role matching
Do not auto-map skills to agents from raw keyword overlap. `agent_mapper.py propose` excludes pipeline meta-skills by default (`learn`, `map-agents`, `book-triage-and-tree`, `book-method-extractor`, `skill-merge-and-reconcile`, `skill-stress-tester`) and does not recommend keyword matches below 0.40. Treat its output as loose candidates or `unmatched_needs_semantic_review`, judge role fit semantically, and ask for user approval before changing any agent.


## Input Formats, Security Gates & Portable Export (pipeline 2.1.0)

### Supported inputs and scanned-PDF detection
`ingest_book.py` accepts `.pdf`, `.epub`, `.docx`, `.html`, `.htm`, `.rtf`, `.md`, and `.txt`. DOCX heading styles (Heading 1, Heading 2, ...), HTML `<h1>`/`<h2>` headings, and RTF outline levels become Markdown headings so section splitting works the same way as for Markdown. DOCX, HTML, and RTF parsing uses only the Python standard library.

Before staging a PDF, the ingester checks extractable text per page. A PDF with at least 3 pages fails fast with exit code 3 and a JSON error on stderr when the average is under 25 words per page, when more than 80% of pages have under 10 words, or when the extracted text looks like garbled OCR. The error says the file looks like a scanned/image-only PDF and gives the OCR hint `ocrmypdf input.pdf output.pdf`. Tell the user to OCR the file and re-run; pass `--allow-low-text` only if the user explicitly wants to ingest it anyway. Successful PDF ingests record `scanned_pdf_check` (including `passed`, `avg_words_per_page`, and `empty_pages`) in `manifest.json`.

### Prompt-injection gate and provenance
`validate_skills.py` scans `SKILL.md` and every file in `references/` for hidden override attempts: zero-width and bidi-override characters, Unicode tag characters, HTML comments that carry directives, line-start imperative overrides ("ignore previous instructions", "you are now ...", "disregard your system prompt"), `curl ... | bash`, and credential/environment exfiltration to an external URL. Quoted examples, fenced code, blockquotes, and anti-pattern, guardrail, example, and attack sections are treated as teaching context, so a guardrail skill that describes prompt injection as something to block still passes. Any finding is an error; fix or remove it before publishing.

Write provenance for every skill before publishing:
```bash
python3 /workspace/book-to-skills/scripts/validate_skills.py \
  /workspace/book-to-skills/staging/<book-slug>/skills --write-provenance
```
Each skill folder gets `provenance.json` with `skill_id`, `generated_at` (UTC), `pipeline_version`, `sources` (book slug, title, author, SHA-256 of the source book), SHA-256 checksums of `SKILL.md` and `references/*.md`, and the `format_check`, `injection_scan`, and `portability_check` gate results.

### Portability and export
The portability check requires open Agent Skills frontmatter (`name` in lowercase kebab-case and identical to the folder name, `description` at most 1024 characters) and flags hardcoded box paths (`/workspace/...`, `/home/box/...`, `/cursor/...`) in a domain skill's `SKILL.md` or `references/`. Use relative paths such as `references/<book-slug>.md` instead.

To export portable copies for Claude Code, Codex, Copilot CLI, Gemini CLI, OpenCode, or Grok Bot:
```bash
python3 /workspace/book-to-skills/scripts/export_skill.py --all --out-dir <export-dir> --zip
python3 /workspace/book-to-skills/scripts/export_skill.py <skill-folder> --out-dir <export-dir> --zip
```
The exporter re-runs all three gates, refreshes `provenance.json`, refuses to export a skill that fails any gate, writes a standalone folder and/or zip per skill, and prints one-line install instructions for Claude Code, Codex, Copilot CLI, and Grok Bot. Export only when the user asks for a portable copy; publishing to the shared library still goes through `UpdateSkill`.
