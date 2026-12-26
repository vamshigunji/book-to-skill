# Reference: A Practical Guide to Building Agents

- **Author:** OpenAI
- **Slug:** `openai-building-agents`
- **Processed:** 2026-12-25
- **Skills fed by this book:** `react-and-tool-use-reasoning`

## Frameworks
### Tools (pp. 8–9)
- Data tools retrieve context.
- Action tools change systems or send messages.
- Orchestration tools are agents exposed as tools.
- Standard definitions support reuse across agents.
- Computer-use models can operate UIs when no API exists.

### Run loop (pp. 13–14)
A run is a loop until an exit condition: tool calls, a structured output, errors, or a maximum number of turns. In the Agents SDK, the loop ends when a final-output tool is invoked or the model returns a response without tool calls.

### Tool overload (p. 15)
Similarity or overlap matters more than count. Some systems manage more than 15 distinct tools; others struggle with fewer than 10 overlapping tools.

## Citations
- pp. 8–9 and 13–15, used in `react-and-tool-use-reasoning`.
