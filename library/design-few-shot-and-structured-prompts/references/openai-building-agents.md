# Reference: A Practical Guide to Building Agents

- **Author:** OpenAI
- **Slug:** `openai-building-agents`
- **Processed:** 2026-12-25
- **Skills fed by this book:** `design-few-shot-and-structured-prompts`

## Frameworks
### Configuring instructions (pp. 10–12)
High-quality instructions are especially critical for agents. Clear instructions reduce ambiguity and improve decision-making.

- Use existing documents: operating procedures, support scripts, or policy documents become LLM-friendly routines.
- Break down tasks: smaller, clearer steps from dense resources.
- Define clear actions: every step corresponds to a specific action or output, sometimes including the wording of a user-facing message.
- Capture edge cases: conditional steps when information is missing or the user asks something unexpected.
- Advanced models can convert a help-center document into numbered agent directions.

### Prompt templates (p. 14)
Use one flexible base prompt with policy variables instead of many individual prompts, until templates become hard to scale.

## Points of Disagreement with Other Sources
| Topic | This book says | Other source says | Resolution in skill |
|-------|----------------|-------------------|---------------------|
| Safety in the prompt | Guardrails are layered runtime checks, not only instruction text | Google: add a line such as "You should be respectful in your answer." | Prompt-level safety wording is one layer; use `design-layered-agent-guardrails` for runtime controls |

## Citations
- pp. 10–12, "Configuring instructions", used in `design-few-shot-and-structured-prompts`.
- p. 14, prompt templates, used in `design-few-shot-and-structured-prompts`.
