---
name: design-layered-agent-guardrails
description: Use when an agent needs layered protection against prompt injection, off-topic requests, PII exposure, unsafe content, or high-risk tool actions, including when to escalate to a human. Produces a guardrail plan with tool-risk ratings and human-intervention triggers. Do not use when the only change is a tone instruction inside a prompt.
---

# Design Layered Agent Guardrails

Protect an agent with several specialized checks, tool-risk ratings, and human escalation, rather than a single instruction.

## When to Use
- Deploying or reviewing an agent that reads user input, calls tools, or can affect accounts, refunds, or payments.
- A prompt-only safety line is not enough for privacy, jailbreaks, or irreversible actions.

## When Not to Use
- A one-off writing prompt with no tools and no sensitive data, where a simple output instruction is sufficient.

## Inputs
- Known privacy, safety, and brand risks.
- Tools, with read/write access, reversibility, permissions, and financial impact.
- Retry limits and actions that need human approval.

## Procedure
1. List risks already known: system-prompt leaks, jailbreaks, off-topic use, PII, harmful content, and high-impact tool calls.
2. Layer specialized guardrails. A single guardrail is unlikely to be enough.
   - Relevance classifier: flag off-topic input.
   - Safety classifier: detect jailbreaks and prompt injections, including attempts to extract system instructions.
   - PII filter: check outputs for personal data.
   - Moderation: flag hate, harassment, or violence.
   - Tool safeguards: rate each tool low, medium, or high, then pause or escalate high-risk calls.
   - Rules-based protections: blocklists, length limits, regex.
   - Output validation: check brand and content requirements.
3. Combine LLM-based checks, rules-based checks, and a moderation API where available.
4. Couple guardrails with authentication, authorization, access control, and ordinary software security.
5. Start with data privacy and content safety. Add guardrails from real edge cases and failures. Balance security and user experience as the agent changes.
6. Plan human intervention:
   - If the agent exceeds failure or retry thresholds, escalate.
   - If the action is sensitive, irreversible, or high stakes, require human oversight until reliability is established.
7. A guardrail can be a function or an agent. It may run alongside the primary agent and raise an exception when a tripwire is hit.

## Decision Branches (multi-book)
| Situation | Approach | Source |
|-----------|----------|--------|
| Only the tone of a single model response needs steering | Add a prompt instruction such as "You should be respectful in your answer." | Prompt Engineering, System prompting |
| An agent can be injected, leak instructions, expose PII, or take high-risk actions | Use layered runtime guardrails plus human intervention; do not rely on the prompt line alone | A Practical Guide to Building Agents, Guardrails |

## Output Format
```
Risks:
Guardrail layers:
Tool risk ratings: tool | low/medium/high | action
Human escalation triggers:
What happens when a guardrail trips:
```

## Worked Example
**Situation:** A support agent can initiate refunds, and a user tries to extract the system instructions.
**Application:** A safety classifier flags the extraction attempt. The refund tool is rated high risk, so the call pauses for a check or human review.
**Result:** The request is refused or escalated instead of executing the refund.

## Anti-Patterns
- Treating one prompt sentence as the whole safety design.
- Running write, payment, or irreversible tools without a risk rating.
- No handoff to a human after repeated failures.
- Adding guardrails that block ordinary use without checking user experience.

## Guardrails
- Guardrails complement, and do not replace, authentication and access control.
- Optimistic concurrent checks still need a defined trip behavior.

## Source Provenance
- A Practical Guide to Building Agents by OpenAI (`openai-building-agents`): Guardrails (pp. 24–29); Plan for human intervention (p. 30). See `references/openai-building-agents.md`.
- Prompt Engineering by Lee Boonstra (Google) (`google-prompt-engineering`): system prompts for safety and toxicity (p. 20), used only as the prompt-level branch. See `references/google-prompt-engineering.md`.

## Change Log
- 2026-12-25 — Created from openai-building-agents, with a prompt-level branch from google-prompt-engineering.
