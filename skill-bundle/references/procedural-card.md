# Procedural Card: <capability job title>

> Stage 4 extraction card. Fill one card per capability (job-to-be-done) found in a core-method chapter.
> Keep it operational: write what to *do*, not what the chapter *says*.

| Field | Value |
|-------|-------|
| Capability ID | `<domain>-<job-slug>` |
| Domain | <domain> |
| Proposed skill ID | `<skill-slug>` |
| Merge decision | new / duplicate / refinement / contradiction (from `registry_manager.py search`) |
| Matched existing capability | `<id or none>` |

## 1. Trigger
When should this skill be loaded? Describe the user's situation and the task, plus when NOT to use it.

- Use when: <situation / task>
- Do not use when: <exclusions>

## 2. Inputs
What information is needed before starting?

- <input 1>
- <input 2>

## 3. Procedure / Decision Rules
Numbered, executable steps. Include decision rules and branches.

1. <step>
2. <step>
   - If <condition>: <action>
   - If <other condition>: <action>
3. <step>
4. Check the output against: <quality bar>

## 4. Anti-Patterns
Traps the book warns against, and failure modes.

- <anti-pattern> — <why it fails / what to do instead>
- <anti-pattern>

## 5. Source Provenance
- Book: <title> by <author> (`<book-slug>`)
- Chapter(s): <chapter numbers and titles>
- Pages: <optional>
- Reference file: `references/<book-slug>.md`
