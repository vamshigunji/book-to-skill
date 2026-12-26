---
name: "Book Triage and Tree"
description: "Use this in Stage 1–2 of book extraction to triage chapters and decompose a book into a 3-level Capability Tree checked against the Capability Index."
---
# Book Triage & Capability Tree Decomposition

Use this workflow after a book has been ingested into `/workspace/book-to-skills/staging/<book-slug>/`.

## Inputs
- `staging/<book-slug>/manifest.json` and `toc.md`
- Staged chapter files under `staging/<book-slug>/chapters/`
- Existing registry at `/workspace/book-to-skills/registry/capability-index.json`

## Steps

### 1. Chapter Triage (Filter Signal from Fluff)
Read `toc.md` and scan each chapter's opening, headings, and summary. Tag every chapter with exactly one primary label:
- **Core Method:** Contains repeatable procedures, frameworks, heuristics, diagnostic questions, or decision rules. → Extract into Capability Tree.
- **Case Study / Story:** Illustrates a method from another chapter. → Do not create a skill; link as a short worked example under the parent capability's reference file.
- **Philosophy / Context:** Motivation, history, or author bio without actionable steps. → Skip unless it defines a critical guardrail or mental model.

### 2. Build the 3-Level Capability Tree
Organize all `Core Method` chapters by **Job-to-be-Done** (not by chapter order):
- **Level 1 — Domain:** Broad discipline (e.g., `negotiation`, `product-discovery`, `system-design`).
- **Level 2 — Capability / Job (1 Skill = 1 Job):** A distinct, repeatable task an agent can be asked to perform.
  - *Split rule:* Split a chapter into multiple capabilities only when each has a **different trigger situation** and a **different output artifact**.
  - *Combine rule:* Merge multiple chapters into one capability when they are sequential phases of the same job.
- **Level 3 — Atomic Artifacts:** Specific checklists, scripts, formulas, scoring rubrics, edge cases, and anti-patterns extracted from the book for that capability.

### 3. Cross-Check Against the Capability Index
For every Level 2 capability node, run:
```bash
python3 /workspace/book-to-skills/scripts/registry_manager.py search --query "<job title and key terms>"
```
Label each node:
- `net-new` — No existing skill covers this job.
- `merge-candidate` — An existing `skill_id` covers this job or closely overlaps it (record the matched `skill_id` and overlap reason).

### 4. Output
Write `staging/<book-slug>/capability-tree.json` matching `/workspace/book-to-skills/templates/capability-tree.schema.json`, and summarize:
- Chapters triaged (`Core Method` vs `Case Study` vs `Philosophy`)
- Proposed `net-new` skills vs `merge-candidate` skills.

## Guardrails
- Never create 1 skill per chapter mechanically.
- Never create a skill whose trigger is "when the user asks about [Book Title]"—triggers must describe the real-world job or problem.


## Anti-Bloat Consolidation
Merge a new capability into an existing skill unless the new capability has BOTH a genuinely distinct trigger AND a distinct executable workflow. Do not create a new skill because a later book uses different wording for the same job.

## Semantic Overlap Judgment
`registry_manager.py search` returns the top 5 loose candidates by default (`--top 5`). Review all of them. A candidate with score >= 0.15 is marked `needs_semantic_review: true`. Never label a capability `net-new` solely because the keyword score is low or `likely_overlap` is false. The agent decides overlap from the job, trigger, workflow, and primary text.

If `manifest.json` has `"needs_toc_fallback": true`, read `toc_preview_pages` (the first pages) for a printed table of contents before triaging size chunks as if they were chapters.

## Query Expansion Before Cross-Book Comparison
Before deciding that a capability is net-new or a merge candidate, generate 3–5 synonym or concept queries and run `book_index.py query --mode any` or `--queries`. Different books often name the same method differently (Google's "ReAct" vs OpenAI's "tools" and "run loop").
