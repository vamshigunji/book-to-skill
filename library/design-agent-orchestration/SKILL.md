---
name: design-agent-orchestration
description: Use when deciding whether a workflow should be an agent, and whether one agent or multiple coordinated agents should run it, including manager versus decentralized handoffs. Produces an orchestration choice with exit conditions. Do not use for prompt wording alone or for sampling settings.
---

# Design Agent Orchestration

Decide if a workflow needs an agent, start with one agent, and split into a manager or decentralized multi-agent design only when a single agent cannot follow the logic or choose tools reliably.

## When to Use
- Evaluating whether a workflow should be automated with an agent.
- An existing agent fails on complicated instructions or keeps selecting the wrong tool.
- Choosing between a manager agent and peer handoffs.

## When Not to Use
- Writing the instruction text itself.
- Designing the thought-action trace of one tool loop, except to place that loop inside an orchestration choice.

## Inputs
- The workflow goal and whether it needs judgment, survives brittle rules, or depends on unstructured data.
- Current instructions, conditional branches, and tool set.
- Whether one agent must remain in control of the user conversation.

## Procedure
1. Confirm the system is actually an agent: an LLM manages workflow execution, can recognize completion, can correct or halt and return control, and uses tools within guardrails. A chatbot, single-turn call, or sentiment classifier is not an agent.
2. Build an agent only when the workflow has complex decision-making, hard-to-maintain rules, or heavy reliance on unstructured data. Otherwise use a deterministic solution.
3. Start incrementally with one agent. Add tools to that agent before introducing multiple agents.
4. Run it as a loop until an exit condition: a final output, no further tool call, an error, or a maximum number of turns.
5. If complexity grows, try one prompt template with variables before splitting agents.
6. Split only when needed:
   - Complex logic: many if-then-else branches, and templates no longer scale.
   - Tool overload: overlapping tools cause wrong selections even after names, parameters, and descriptions are improved.
7. Choose the multi-agent pattern:
   - Manager (agents as tools): a central agent calls specialists and synthesizes the result. Use when one agent should control execution and the user interaction.
   - Decentralized (handoffs): peers transfer execution and conversation state. Use for triage, when a specialist should take over and the original agent need not stay involved. A specialist may optionally hand back.
8. Keep components flexible, composable, and driven by clear prompts.

## Decision Branches (multi-book)
| Situation | Approach | Source |
|-----------|----------|--------|
| One model should reason and call tools until done | Single-agent loop | A Practical Guide to Building Agents, Single-agent systems |
| One agent must delegate but keep control and synthesize | Manager pattern | A Practical Guide to Building Agents, Manager pattern |
| A specialist should take over the conversation | Decentralized handoff | A Practical Guide to Building Agents, Decentralized pattern |

## Output Format
```
Use an agent? yes/no, and why
Pattern: single-agent | manager | decentralized
Why this pattern:
Exit conditions:
Tools owned by each agent:
When to revisit the split:
```

## Worked Example
**Situation:** A customer asks about a delivery timeline.
**Application:** Start from a triage agent. Because the request is about an order, hand off to the order-management agent, which takes over execution.
**Result:** Decentralized triage, not a manager that must synthesize every specialist reply.

## Anti-Patterns
- Building a fully autonomous multi-agent system before a single agent has been tried.
- Splitting agents only because the tool count is high, without checking overlap.
- Using handoffs when one agent must keep the user relationship and combine specialist results.

## Guardrails
- More agents can separate concepts, but they add complexity and overhead.
- Orchestration does not replace guardrails or human escalation.

## Source Provenance
- A Practical Guide to Building Agents by OpenAI (`openai-building-agents`): What is an agent? (p. 4); When should you build an agent? (p. 5); Orchestration, single-agent, manager, and decentralized patterns (pp. 12–22); Conclusion (p. 32). See `references/openai-building-agents.md`.

## Change Log
- 2026-12-25 — Created from openai-building-agents.
