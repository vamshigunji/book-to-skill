---
name: "Skill Stress Tester"
description: "Use this in Stage 5 of book extraction to validate, source-ground against the SQLite primary-text index, and stress-test generated or merged skills before publishing."
---
# Skill Stress-Tester (Source-Grounded QA Gate)

Use this workflow in Stage 5 of the Book-to-Skills pipeline to verify that every newly created or merged skill is faithfully grounded in the book's primary text and produces measurably better results before publishing.

## Inputs
- Staged skill drafts in `/workspace/book-to-skills/staging/<book-slug>/skills/<skill-slug>/`
- Primary-text SQLite index at `/workspace/book-to-skills/registry/books.db`

## Steps

### 1. Automated Structural Check
```bash
python3 /workspace/book-to-skills/scripts/validate_skills.py --path /workspace/book-to-skills/staging/<book-slug>/skills
```
Confirm zero hard errors and resolve any overlap warnings.

### 2. Primary-Text Grounding Audit (Critic Pass)
Spot-check each skill's core rules, decision branches, and anti-patterns against the original book passages:
```bash
python3 /workspace/book-to-skills/scripts/book_index.py query \
  --q "<rule or framework keywords>" --limit 6 --json
```
Flag and remove any generic LLM advice that was not supported by the source books, and flag any major caveat from the original passage that was dropped.

### 3. Trigger Precision Audit
Read only `name` and `description`:
- Can an agent tell in 2 seconds *when* to load it and *when not* to?
- Is it framed around a real user job/problem rather than a book title?

### 4. Scenario Stress-Test (2–3 Prompts)
Dry-run:
1. **Standard Scenario:** Confirm output follows the skill's exact procedure and terminology.
2. **Anti-Pattern Trap:** Confirm the skill's guardrails catch the mistake the book warns against.
3. **Contradiction Branch (for merged multi-book skills):** Confirm the decision branch picks the right author's method for the given context.

### 5. Verdict
Return `PASS` or `REVISE` per skill with exact line-level fixes if anything is ungrounded, vague, bloated, or missing guardrails.


## Security, Provenance & Portability Gates (pipeline 2.1.0)
Run the full gate set, not just the structural check, before returning PASS:
```bash
python3 /workspace/book-to-skills/scripts/validate_skills.py \
  /workspace/book-to-skills/staging/<book-slug>/skills --write-provenance
```
1. **Prompt-injection scan:** `SKILL.md` and `references/` are scanned for hidden Unicode (zero-width, bidi overrides, tag characters), HTML comment directives, line-start imperative overrides, `curl ... | bash`, and credential exfiltration to external URLs. Quoted examples and anti-pattern/guardrail sections that describe attacks are teaching context and must not be treated as failures. Any real finding means `REVISE`.
2. **Portability check:** `name` must be lowercase kebab-case and match the folder name, `description` must be at most 1024 characters, and domain skills must not contain hardcoded `/workspace/`, `/home/box/`, or `/cursor/` paths.
3. **Provenance:** confirm each skill folder has a fresh `provenance.json` whose file checksums match `SKILL.md` and `references/*.md`, and whose `gates` all say `pass`.
4. **Portable export (only if requested):**
   ```bash
   python3 /workspace/book-to-skills/scripts/export_skill.py --all --out-dir <export-dir> --zip
   ```
   The exporter blocks any skill that fails a gate and prints install lines for Claude Code, Codex, Copilot CLI, and Grok Bot.

Ingest note: `ingest_book.py` now also accepts `.docx`, `.html`/`.htm`, and `.rtf`, and aborts scanned/image-only PDFs with exit code 3 and an OCR hint (`ocrmypdf input.pdf output.pdf`) unless `--allow-low-text` is passed.
