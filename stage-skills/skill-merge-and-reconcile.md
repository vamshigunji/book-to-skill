---
name: "Skill Merge and Reconcile"
description: "Use this in Stage 4 of book extraction to synthesize and merge Procedural Cards into SKILL.md and reference files across overlapping books using primary-text SQLite FTS5 comparison without overwriting."
---
# Skill Merge & Reconcile (Multi-Book Knowledge Base)

Use this workflow in Stage 4 of the Book-to-Skills pipeline to turn Procedural Cards into `SKILL.md` files and companion `references/<book-slug>.md` files—merging cleanly across overlapping books against exact primary text without ever silently overwriting prior knowledge.

## Inputs
- Procedural Cards in `staging/<book-slug>/cards/`
- Capability Tree / Reduce Plan in `staging/<book-slug>/state/reduce-plan.json` or `capability-tree.json`
- Existing Capability Index at `/workspace/book-to-skills/registry/capability-index.json`
- Local SQLite FTS5 Primary-Text Index at `/workspace/book-to-skills/registry/books.db`
- Templates: `skill-template.md` and `book-reference-template.md`

## Primary-Text Grounding Before Any Merge
Whenever a capability overlaps an existing skill from prior books, **never merge summaries of summaries**. First pull the exact original passages from all relevant books side-by-side:
```bash
python3 /workspace/book-to-skills/scripts/book_index.py query \
  --q "<concept and method terms>" --limit 8 --json
```
Compare the authors' exact words, conditions, and caveats before choosing a merge rule.

## The 4-Way Merge Rules
1. **Reinforces an existing step (Overlap / Agreement):**
   - Do NOT duplicate paragraphs or bloat `SKILL.md`.
   - Keep the sharper, more concrete wording in `SKILL.md`.
   - Record the new book's supporting framework, chapter/passage citation, and terminology in `references/<book-slug>.md`.
2. **Adds a missing edge case or refinement:**
   - Append the new condition directly to the matching step or an **Edge Cases** section, citing the source book and chapter.
3. **Contradicts an existing book (Competing Method):**
   - **Never silently overwrite** the earlier book's method.
   - Convert the disagreement into an explicit **Decision Branch** grounded in the side-by-side primary passages:
     - *"Use [Method A] (`Book 1`, Ch. X) when [Context A]."*
     - *"Use [Method B] (`Book 2`, Ch. Y) when [Context B]."*
   - State the trade-off in one sentence.
4. **Net-New Capability:**
   - Draft a new skill using `/workspace/book-to-skills/templates/skill-template.md` and keep `SKILL.md` lean (~60–150 lines) while putting deep tables/examples in `references/<book-slug>.md`.

## Validation & Registry Update
1. Write staged drafts under `staging/<book-slug>/skills/<skill-slug>/SKILL.md` and `references/<book-slug>.md`.
2. Validate:
   ```bash
   python3 /workspace/book-to-skills/scripts/validate_skills.py --path /workspace/book-to-skills/staging/<book-slug>/skills
   ```
3. Once stress-tested, publish with `UpdateSkill` (`scope: "user"`) and update `registry/capability-index.json` via `registry_manager.py upsert-capability`.

## Guardrails
- Never delete an earlier book's `references/<prior-book>.md` when updating a skill.
- Always compare primary passages via `book_index.py query` when reconciling overlaps or contradictions.


## Anti-Bloat Consolidation
Merge into an existing skill unless the new capability has BOTH a genuinely distinct trigger AND a distinct executable workflow. Prefer refining an existing skill over adding a thin overlapping one.

## Query Expansion Before Any Cross-Book Merge
Generate 3–5 synonym or concept queries, then retrieve exact passages with OR matching:
```bash
python3 /workspace/book-to-skills/scripts/book_index.py query \
  --queries "<concept>" "<synonym>" "<other author's term>" --mode any --limit 12 --json
```
Default mode is `any`. `--mode all` remains available when every term must match. Passages are deduplicated by `(book_id, passage_id)` and sorted by best BM25.

## Semantic Overlap Judgment
Always review the top 5 candidates from `registry_manager.py search --query "<job>" --top 5`. Candidates with score >= 0.15 have `needs_semantic_review: true`. Never skip a merge based solely on a low keyword score. The agent, not the raw score, decides whether two capabilities overlap.
