---
name: apply-reasoning-prompt-techniques
description: Use when a task needs intermediate reasoning, such as math, multi-step classification, planning, or exploring alternatives, and a direct answer is unreliable. Produces a step-back, chain-of-thought, self-consistency, or tree-of-thoughts prompt plan. Do not use for simple extraction or for tool-calling loops.
---

# Apply Reasoning Prompt Techniques

Choose and apply step-back prompting, chain of thought, self-consistency, or tree of thoughts so the model reasons before it answers.

## When to Use
- Direct prompting returns a wrong, generic, or unstable answer on a reasoning task.
- You need visible intermediate steps, a majority vote across samples, or exploration of several paths.

## When Not to Use
- Simple formatting, extraction, or classification that examples already solve.
- Tasks that must call external tools; use the ReAct skill.

## Inputs
- The problem statement.
- Whether the failure is missing background principles, a single bad reasoning path, unstable answers, or a need to explore alternatives.
- Budget for extra tokens and repeated calls.

## Procedure
1. Diagnose the failure, then pick a technique.
2. Step-back, when the direct answer is generic or misses underlying principles:
   1. Ask a general question related to the task.
   2. Put that general answer back into the specific prompt as context.
   3. Compare with the direct attempt.
3. Chain of thought, when the task can be solved by talking through steps:
   1. Ask for intermediate reasoning steps, and put the final answer after the reasoning.
   2. Combine with one-shot or few-shot examples on harder reasoning tasks.
   3. Keep the final answer separable from the reasoning.
   4. Set temperature to 0 for a single CoT path.
4. Self-consistency, when one CoT path disagrees across runs:
   1. Send the same prompt multiple times.
   2. Use a high temperature so the reasoning paths differ.
   3. Extract the answer from each response.
   4. Choose the most common answer.
5. Tree of thoughts, when the task needs exploration rather than one linear chain: maintain a tree of intermediate thoughts and branch into different reasoning paths.
6. Account for cost: CoT uses more output tokens; self-consistency multiplies calls.

## Decision Branches (multi-book)
| Situation | Approach | Source |
|-----------|----------|--------|
| One reasoning path, one correct answer | CoT with temperature 0; answer after reasoning | Prompt Engineering, CoT and CoT Best practices |
| Diverse sampled paths should be voted | Self-consistency with high temperature, then majority vote | Prompt Engineering, Self-consistency |
| Need general principles before the specific task | Step-back, then reuse that answer as context | Prompt Engineering, Step-back prompting |
| Need to explore alternative paths | Tree of thoughts | Prompt Engineering, Tree of Thoughts |

## Output Format
```
Technique: step-back | CoT | self-consistency | ToT
Why this technique:
Temperature:
Prompt or prompt sequence:
How the final answer is extracted:
```

## Worked Example
**Situation:** An age riddle answered as 63 without reasoning.
**Application:** Ask the model to explain each step. A later variant adds a worked example (single-shot CoT).
**Result:** The reasoning steps lead to the correct age, and the steps can be inspected.

## Anti-Patterns
- Asking only for the final answer on a math-like task.
- Burying the final answer inside the reasoning.
- Using self-consistency without paying for multiple samples.
- Using tree of thoughts when one chain is enough.
- Applying the CoT temperature-0 rule to self-consistency, which needs diverse paths.

## Guardrails
- CoT improves interpretability, but the written steps are not a guarantee of correctness.
- Self-consistency gives only a pseudo-probability that the majority answer is correct.

## Source Provenance
- Prompt Engineering by Lee Boonstra (Google) (`google-prompt-engineering`): Step-back prompting (pp. 25–28); Chain of Thought (pp. 29–31); Self-consistency (pp. 32–35); Tree of Thoughts (pp. 36–37); CoT Best practices (p. 64). See `references/google-prompt-engineering.md`.

## Change Log
- 2026-12-25 — Created from google-prompt-engineering.
