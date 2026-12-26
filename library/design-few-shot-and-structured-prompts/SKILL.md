---
name: design-few-shot-and-structured-prompts
description: Use when writing or revising a prompt or agent instructions for classification, extraction, formatting, code help, or a workflow routine, especially where examples, role, context, edge cases, or JSON structure matter. Produces a prompt or numbered routine plus a documented attempt. Do not use for sampling-only tuning or for choosing multi-agent orchestration.
---

# Design Few-Shot and Structured Prompts

Build a clear prompt from zero-shot instructions, examples, system/role/context layers, and output-structure rules, then document the attempt.

## When to Use
- A first prompt, or a prompt whose output format, tone, or pattern is wrong.
- Extraction or classification that should return JSON or a fixed label.
- Generating, explaining, translating, or debugging code with a prompt.

## When Not to Use
- The job is choosing temperature and token limits only.
- The job is a reasoning chain or a tool-using ReAct loop.

## Inputs
- Task goal and audience.
- Desired output format.
- Example input/output pairs, including edge cases when robustness matters.
- Optional role, style, and background context.

## Procedure
1. Start zero-shot: describe the task and give the input, with no examples. For classification, keep temperature low.
2. If zero-shot misses the pattern, add examples. One-shot gives one example to imitate. Few-shot gives several. Use at least 3–5 examples as a rule of thumb; use more for complex tasks, fewer if the input limit is tight.
3. Make examples relevant, diverse, high quality, and well written. Include edge cases when the prompt must handle unusual inputs. For classification few-shots, mix the classes rather than grouping them, and start testing from about 6 examples.
4. Split guidance into layers when useful:
   - System: overarching purpose, and how to return the output.
   - Context: background specific to this request.
   - Role: identity, tone, and expertise. Optional styles include formal, humorous, direct, persuasive, and similar.
5. Be specific about the output. Prefer simple wording and an action verb (classify, extract, summarize, parse). If the prompt confuses you, simplify it.
6. Prefer instructions about what to do over constraints about what not to do. Keep constraints for safety, harmful content, or a strict format.
7. For extraction, selection, parsing, ordering, ranking, or categorization, ask for JSON or XML. JSON keeps a stable shape and can limit hallucinations, but it uses more tokens and can be truncated into invalid JSON. Leave enough output tokens, and repair broken JSON if needed.
8. For structured input, give a JSON Schema plus the data instead of an unstructured document when field meaning, relationships, or dates matter.
9. Use variables for values that change between calls.
10. For code: name the language and the behavior; read and test generated code; include the error text when asking for a debug or review.
11. To search for better wording automatically, generate candidate prompts, score them (for example BLEU or ROUGE), keep the best, and optionally revise and rescore.
12. When the prompt is an agent routine, apply the OpenAI refinements: start from existing operating procedures or policy documents; break dense material into smaller steps; make each step a specific action or output; and add branches for incomplete information or unexpected questions. A stronger model may draft those numbered instructions, but review them for ambiguity.
13. Document name and version, goal, model, temperature, token limit, top-K, top-P, full prompt, and output. Track OK / NOT OK / SOMETIMES OK. Store prompts separately from application code. Retest when the model changes.

## Decision Branches (multi-book)
| Situation | Approach | Source |
|-----------|----------|--------|
| One-shot or few-shot prompt whose pattern or format is wrong | Add relevant, diverse examples; be specific about the output; prefer positive instructions over constraints | Prompt Engineering, few-shot and Best Practices |
| Agent routine derived from a policy, support script, or help-center article | Convert the existing document into smaller numbered steps; make each step a specific action or output; add conditional branches for missing information or unexpected questions | A Practical Guide to Building Agents, Configuring instructions |
| Many similar prompts that differ only by user or policy details | Keep one base template and fill variables, rather than maintaining separate prompts. If the template grows many if-then branches, that is a signal to consider splitting agents, not to keep adding branches here | Both: Google "Use variables in prompts"; OpenAI prompt templates |
| Safety wording inside the prompt | A prompt line can request respectful output, but it is not a substitute for layered runtime guardrails | Google system prompting; OpenAI Guardrails |

## Output Format
```
Name and version:
Goal:
Model / temperature / token limit / top-K / top-P:
Technique: zero-shot | one-shot | few-shot | system | role | contextual
Prompt:
Expected output format:
Result: OK | NOT OK | SOMETIMES OK
```

## Worked Example
**Situation:** Parse a pizza order into JSON.
**Application:** Few-shot prompt with an example order and the matching JSON, low temperature 0.1.
**Result:** A JSON object with size, type, and ingredients rather than free prose.

## Anti-Patterns
- Vague output requests such as "generate a blog post" with no length, scope, or style.
- A long list of prohibitions instead of a positive instruction.
- Weak, mistaken, or single-class-ordered examples.
- Shipping generated code without reading and testing it.
- Leaving prompt iterations undocumented.

## Guardrails
- Examples can steer format, but one bad example can confuse the model.
- Do not assume structured JSON survived the token limit.

## Source Provenance
- Prompt Engineering by Lee Boonstra (Google) (`google-prompt-engineering`): zero-shot and few-shot (pp. 13–17); system, role, and contextual prompting (pp. 18–24); Automatic Prompt Engineering (pp. 40–41); code prompting (pp. 42–54); Best Practices (pp. 54–65). See `references/google-prompt-engineering.md`.
- A Practical Guide to Building Agents by OpenAI (`openai-building-agents`): Configuring instructions (pp. 10–12) and prompt templates (p. 14). Refinement appended: routines from existing documents, smaller steps, explicit actions, edge-case branches, and variable templates. See `references/openai-building-agents.md`.

## Change Log
- 2026-12-25 — Created from google-prompt-engineering.
- 2026-12-25 — Merged openai-building-agents: refinement appended for agent instructions and variable prompt templates; safety wording branched from runtime guardrails.
