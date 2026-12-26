---
name: react-and-tool-use-reasoning
description: Use when a model or agent must solve a task by alternating reasoning with external actions such as search, a code interpreter, or an API, including defining tools and loop exit conditions. Produces a thought-action loop with observations fed back and a stop condition. Do not use when the answer is already fully in the prompt.
---

# ReAct and Tool-Use Reasoning

Run a reason-and-act loop: the model plans an action, a tool returns an observation, and the model updates its reasoning until it can answer.

## When to Use
- The task needs facts or actions outside the prompt, such as search or an API.
- You are designing the prompt-and-tool loop that sits under an agent.

## When Not to Use
- Closed-book tasks that need only instructions, examples, or chain-of-thought.
- Choosing an overall single-agent versus multi-agent architecture, unless the question is specifically the reasoning loop.

## Inputs
- User task.
- Tools available and the observation each tool returns.
- Instructions or examples for the action format.
- Output token limit and a stop condition.

## Procedure
1. State the task and the tools the model may use.
2. Let the model reason about the problem and propose the next action.
3. Execute that action and return the observation.
4. Feed prior thoughts, actions, and observations back in, trimming extra generated text.
5. Repeat until the model can give a final answer.
6. Cap output length so the model does not keep emitting useless tokens after the action or answer.
7. Stop when the accumulated observations support the final answer, and check the arithmetic or aggregation yourself.
8. Define tools before relying on the loop. Classify them as data tools (retrieve context), action tools (change a system or send a message), or orchestration tools (another agent exposed as a tool). Give each tool a standardized, documented, tested, reusable definition.
9. If a legacy system has no API, a computer-use model can operate the UI.
10. Set explicit exit conditions for the run loop: a final-output tool, a response with no tool calls, a required structured output, an error, or a maximum number of turns.
11. If the agent keeps choosing the wrong tool, improve tool names, parameters, and descriptions before splitting the work across agents. The problem is often overlapping tools, not the raw count.

## Decision Branches (multi-book)
| Situation | Approach | Source |
|-----------|----------|--------|
| Prompt-level reason-and-act trace | Thought, action, observation loop; resend prior turns and trim extra text; cap output tokens | Prompt Engineering, ReAct |
| Agent run that calls tools until the workflow ends | Same loop, plus typed tool definitions and explicit exit conditions, including max turns and structured final output | A Practical Guide to Building Agents, Defining tools and Single-agent systems |
| Wrong tool selection as tools accumulate | Clarify tool definitions first; consider multiple agents only if overlap remains | A Practical Guide to Building Agents, Tool overload |

## Output Format
```
Task:
Tools:
Loop:
  Thought:
  Action:
  Observation:
Final answer:
Stop reason:
```

## Worked Example
**Situation:** How many children do the members of Metallica have?
**Application:** A ReAct agent searches, observes that Metallica has 4 members, then searches each member's children and keeps a running total.
**Result:** After four member searches, the final answer is 10.

## Anti-Patterns
- Not sending tool observations back, so later thoughts cannot update.
- Dropping earlier turns instead of resending the prior prompt and responses.
- Leaving the output limit open so the model continues after the useful action.
- Treating a ReAct prompt as a complete agent design, including handoffs and guardrails.

## Guardrails
- ReAct is described as a first step toward agent modeling, not the whole agent.
- Verify tool results; a bad observation becomes the next thought.

## Source Provenance
- Prompt Engineering by Lee Boonstra (Google) (`google-prompt-engineering`): ReAct (reason & act), pp. 37–39; output-length note on ReAct, p. 8. See `references/google-prompt-engineering.md`.
- A Practical Guide to Building Agents by OpenAI (`openai-building-agents`): Defining tools (pp. 8–9); single-agent run loop and exit conditions (pp. 13–14); tool overload (p. 15). Refinement appended. See `references/openai-building-agents.md`.

## Change Log
- 2026-12-25 — Created from google-prompt-engineering.
- 2026-12-25 — Merged openai-building-agents: refinement appended for tool types, standardized tool definitions, and loop exit conditions.
