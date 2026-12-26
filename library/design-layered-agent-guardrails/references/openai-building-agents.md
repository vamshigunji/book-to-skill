# Reference: A Practical Guide to Building Agents

- **Author:** OpenAI
- **Slug:** `openai-building-agents`
- **Processed:** 2026-12-25
- **Skills fed by this book:** `design-layered-agent-guardrails`

## Frameworks
### Layered defense (pp. 24–27)
Guardrails manage privacy risks such as system-prompt leaks and reputational risks. Layer multiple specialized guardrails.

Types: relevance classifier, safety classifier, PII filter, moderation, tool safeguards, rules-based protections, output validation.

Heuristic:
1. Focus on data privacy and content safety.
2. Add guardrails from real-world edge cases and failures.
3. Optimize for security and user experience.

### Human intervention (p. 30)
Escalate after failure thresholds, and require oversight for sensitive, irreversible, or high-stakes actions such as canceling orders, large refunds, or payments.

## Citations
- pp. 24–30, used in `design-layered-agent-guardrails`.
