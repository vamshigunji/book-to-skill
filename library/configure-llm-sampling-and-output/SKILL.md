---
name: configure-llm-sampling-and-output
description: Use when choosing or debugging LLM temperature, top-K, top-P, or max output tokens, or when a response is too random, too rigid, truncated, or stuck repeating filler. Produces a documented sampling and length configuration. Do not use for prompt wording alone when sampling is already fixed and working.
---

# Configure LLM Sampling and Output

Set output length and sampling controls so the model's next-token choices match the task, then record the settings with the prompt attempt.

## When to Use
- Picking temperature, top-K, top-P, or a token limit for an API or studio call.
- Output is cut off, overly random, overly rigid, or ends in a repetition loop.

## When Not to Use
- The only problem is unclear instructions or missing examples, and sampling is already appropriate.

## Inputs
- Task type: one correct answer versus creative generation.
- Which of temperature, top-K, and top-P the chosen model exposes.
- Length, cost, and latency constraints.

## Procedure
1. Choose the model first. Prompts may need retuning per model. For an agent, prototype every task with the most capable model to set an eval baseline, then swap in smaller, faster models where accuracy stays acceptable. Simple retrieval or intent classification may not need the strongest model; harder decisions may.
2. Set the output token limit on purpose. The limit stops generation; it does not make the wording more succinct. If the answer should be short, also say so in the prompt.
3. Keep the limit tight for loops such as ReAct, where the model can keep emitting useless tokens after the wanted response.
4. Pick starting sampling values:
   - Single correct answer (for example math): temperature 0.
   - Less creative or factual: temperature 0.1, top-P 0.9, top-K 20.
   - Coherent but somewhat creative: temperature 0.2, top-P 0.95, top-K 30.
   - Especially creative: temperature 0.9, top-P 0.99, top-K 40.
5. Check interactions before changing one knob:
   - If temperature, top-K, and top-P are all available, candidates must pass top-K and top-P, then temperature samples among those candidates.
   - Temperature 0, top-K 1, or top-P near 0 makes the other sampling controls irrelevant.
   - Temperature extremely high (above 1, into the 10s) stops shaping the choice; remaining candidates are sampled at random.
   - Top-K at vocabulary size, or top-P of 1, stops filtering tokens.
6. If the response ends in repeated filler, retune temperature and top-K/top-P. The loop can appear at low temperature (stuck on one path) or high temperature (random return to an earlier state).
7. Record model, temperature, token limit, top-K, top-P, the full prompt, and the output.

## Decision Branches (multi-book)
| Situation | Approach | Source |
|-----------|----------|--------|
| Tuning randomness and length of one call | Set temperature, top-K, top-P, and max tokens from the task | Prompt Engineering, LLM output configuration |
| Choosing which model runs an agent task | Baseline with the strongest model and evals, then reduce model size for cost and latency where quality holds | A Practical Guide to Building Agents, Selecting your models |

## Output Format
```
Model:
Task type: single-answer | factual | balanced | creative
Temperature:
Top-K:
Top-P:
Max output tokens:
Why these values:
Observed issue (if debugging):
```

## Worked Example
**Situation:** Classify a movie review as positive, neutral, or negative.
**Application:** Low temperature (0.1), default top-K and top-P left effectively disabled, token limit 5, because no creativity is needed and the label is short.
**Result:** A short label rather than a long generated review.

## Anti-Patterns
- Treating a smaller token limit as a style instruction for brevity.
- Giving the model more freedom (higher temperature, top-K, top-P, and output tokens) and expecting the answer to stay relevant.
- Assuming temperature 0 always returns the identical string; equal-probability ties may be broken differently.
- Ignoring how this model combines the sampling settings.

## Guardrails
- Starting values are starting points from the whitepaper, not universal optima. Experiment and document.
- Do not raise sampling randomness for tasks that have one correct answer.

## Source Provenance
- Prompt Engineering by Lee Boonstra (Google) (`google-prompt-engineering`), sections LLM output configuration, Output length, Sampling controls, Temperature, Top-K and top-P, Putting it all together (pp. 8–12). See `references/google-prompt-engineering.md`.
- A Practical Guide to Building Agents by OpenAI (`openai-building-agents`), Selecting your models (p. 7). Refinement appended: eval baseline, then smaller models where acceptable. See `references/openai-building-agents.md`.

## Change Log
- 2026-12-25 — Created from google-prompt-engineering.
- 2026-12-25 — Merged openai-building-agents: refinement appended for model selection by eval baseline, cost, and latency.
