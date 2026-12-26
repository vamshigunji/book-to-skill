# Reference: Prompt Engineering

- **Author:** Lee Boonstra (Google)
- **Slug:** `google-prompt-engineering`
- **Processed:** 2026-12-25
- **Skills fed by this book:** `design-few-shot-and-structured-prompts`

## Chapter Map
| # | Section | Triage | Capabilities extracted |
|---|---------|--------|------------------------|
| 1 | Introduction / prompt engineering | philosophy | none |
| 2 | Zero-shot, one-shot, few-shot | core-method | `prompting-few-shot-and-examples` |
| 3 | System, role, contextual | core-method | `prompting-system-role-contextual` |
| 4 | Automatic Prompt Engineering and code prompting | core-method | `prompting-automatic-and-code` |
| 5 | Best Practices | core-method | `prompting-best-practices-and-documentation` |

## Frameworks
### Example prompting
- Zero-shot: task description, no examples.
- One-shot: one demonstration.
- Few-shot: multiple demonstrations of the pattern. At least 3–5 examples as a rule of thumb.

### System, contextual, and role
- System prompt: big-picture purpose and output requirements, including JSON and a respectfulness line for safety.
- Contextual prompt: immediate task background.
- Role prompt: character, voice, and expertise.

### Structured output
- JSON benefits: same style, focus on requested data, fewer hallucinations, relationships, data types, sorting.
- JSON drawbacks: more tokens; truncation can break braces. json-repair can fix incomplete JSON.
- JSON Schema on the input gives the model a blueprint of fields and types.

## Decision Rules and Heuristics
- Provide examples: called the most important best practice.
- Simplicity, specificity, instructions over constraints.
- Mix classes in classification few-shots; start around 6 examples.
- Document attempts in a table: name, goal, model, temperature, token limit, top-K, top-P, prompt, output.

## Worked Examples / Case Studies
- Table 2: pizza order parsed to JSON with one example.
- Table 4: system prompt asking for JSON classification.
- APE: generate customer phrasings for a band-merchandise t-shirt shop, score with BLEU or ROUGE, keep the best.

## Anti-Patterns Noted by the Author
- One small mistake in an example can confuse the model.
- Constraints can clash with each other.
- Generated code must be read and tested.

## Citations
- pp. 13–24, 40–65, used in `design-few-shot-and-structured-prompts`.
