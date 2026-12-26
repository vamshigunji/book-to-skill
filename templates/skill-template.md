---
name: <skill-name>
description: Use when <situation or task that should trigger this skill>. Produces <output>. Do not use for <exclusion>.
---

# <Skill Title>

<One or two sentences: the job this skill does and the outcome it produces.>

## When to Use
- <trigger 1>
- <trigger 2>

## When Not to Use
- <exclusion>

## Inputs
- <required input>
- <optional input>

## Procedure
1. <First concrete step.>
2. <Second concrete step.>
3. Decide using these rules:
   - If <condition A>: <action A>.
   - If <condition B>: <action B>.
4. <Produce the output in the format below.>
5. Review the result against the quality bar before delivering it.

## Decision Branches (multi-book)
Use this section when source books disagree. Never silently overwrite one author's rule with another's.

| Situation | Approach | Source |
|-----------|----------|--------|
| When <condition X> | <Author A approach> | <Book A>, ch. <n> |
| When <condition Y> | <Author B approach> | <Book B>, ch. <n> |

## Output Format
```
<exact structure of the deliverable: headings, fields, or table>
```

## Worked Example
**Situation:** <short scenario>
**Application:** <how the steps were applied>
**Result:** <what good output looks like>

## Anti-Patterns
- <trap the sources warn against> — <what to do instead>
- <common failure mode>

## Guardrails
- <constraint that must always hold>
- Cite which source a recommendation comes from when sources differ.

## Source Provenance
- <Book A> by <Author A> (`<book-a-slug>`), ch. <n>: <what was taken>. See `references/<book-a-slug>.md`.
- <Book B> by <Author B> (`<book-b-slug>`), ch. <n>: <refinement or branch added>. See `references/<book-b-slug>.md`.

## Change Log
- <YYYY-MM-DD> — Created from <book-a-slug>.
- <YYYY-MM-DD> — Merged <book-b-slug>: <duplicate reinforced | refinement appended | contradiction branched>.
