# Capability Index

- **Version:** 1
- **Updated:** 2026-12-25T20:52:57-08:00
- **Domains:** 2
- **Capabilities:** 6

Canonical list of jobs-to-be-done. One capability = one skill. Search this index before
creating a skill; if a similar job exists, merge into it instead of creating a duplicate.

## agent-engineering

| ID | Job | Skill | Trigger | Source books | Status | Last updated |
|----|-----|-------|---------|--------------|--------|--------------|
| agents-layered-guardrails | Design layered agent guardrails and human escalation | `design-layered-agent-guardrails` | An agent needs layered protection or human intervention for risky actions | openai-building-agents, google-prompt-engineering | active | 2026-12-25T20:52:57-08:00 |
| agents-orchestration-design | Choose single-agent or multi-agent orchestration | `design-agent-orchestration` | Deciding whether a workflow needs an agent and how agents should be orchestrated | openai-building-agents | active | 2026-12-25T20:52:56-08:00 |

## prompt-engineering

| ID | Job | Skill | Trigger | Source books | Status | Last updated |
|----|-----|-------|---------|--------------|--------|--------------|
| prompting-configure-llm-output | Configure LLM sampling and output length, and select models | `configure-llm-sampling-and-output` | Choosing or debugging temperature, top-K, top-P, max output tokens, or which model runs a task | google-prompt-engineering, openai-building-agents | active | 2026-12-25T20:52:56-08:00 |
| prompting-few-shot-and-examples | Design zero-shot, one-shot, few-shot, structured prompts, and agent instructions | `design-few-shot-and-structured-prompts` | Writing or revising a prompt or agent instructions where examples, role, context, edge cases, or JSON structure matter | google-prompt-engineering, openai-building-agents | active | 2026-12-25T20:52:56-08:00 |
| prompting-react-tool-use | Prompt a ReAct reason-and-act tool loop | `react-and-tool-use-reasoning` | A task that alternates reasoning with external tool actions | google-prompt-engineering, openai-building-agents | active | 2026-12-25T20:52:56-08:00 |
| prompting-reasoning-techniques | Apply step-back, chain-of-thought, self-consistency, or tree-of-thoughts | `apply-reasoning-prompt-techniques` | A reasoning task where a direct answer is unreliable | google-prompt-engineering | active | 2026-12-25T20:51:06-08:00 |
