# Reference: A Practical Guide to Building Agents

- **Author:** OpenAI
- **Slug:** `openai-building-agents`
- **Processed:** 2026-12-25
- **Skills fed by this book:** `design-agent-orchestration`

## Frameworks
### What counts as an agent (p. 4)
Agents independently accomplish tasks. They use an LLM to manage workflow execution and tools to gather context and act, within guardrails. Simple chatbots, single-turn LLMs, and sentiment classifiers are not agents.

### When to build an agent (p. 5)
Prioritize complex decision-making, difficult-to-maintain rules, and unstructured data. Otherwise a deterministic solution may suffice.

### Orchestration (pp. 12–22)
- Single-agent: one model, tools, and instructions in a loop.
- Manager: central agent calls specialized agents as tools and synthesizes results.
- Decentralized: handoffs transfer execution and conversation state to a peer.
- Declarative graphs predefine branches; a code-first approach can express dynamic logic without predefining the whole graph.

## Worked Examples / Case Studies
- Manager: translate "hello" into Spanish, French, and Italian by calling specialist agents as tools.
- Decentralized: triage hands an order-status question to the order-management agent.

## Citations
- pp. 4–5 and 12–22, used in `design-agent-orchestration`.
