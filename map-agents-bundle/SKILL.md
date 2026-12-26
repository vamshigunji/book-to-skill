---
name: "map-agents"
description: "Use this when the user invokes /map-agents to group book skills into Job+Voice Skill Packs, attach them to existing agents, or synthesize an approval-gated 3-part persona for uncovered domains."
---
# /map-agents — Skill Packs, Agent Mapping & Persona Synthesis

Group book-extracted skills into cohesive **Skill Packs**, map them onto your existing specialist agents by default (tried-and-tested), or synthesize a lean 3-part agent persona for genuinely uncovered domains (experimental, approval-gated).

## Trigger
Run this workflow whenever the user invokes `/map-agents` or asks to group skills into packs, wire book skills into agent prompts, or synthesize a new specialist agent persona from extracted skills.

## Guardrails (Anti-Bloat & Accuracy Rules)
- **Group by Job + Audience/Voice, not loose topic:** Never mix conflicting philosophies (e.g., punchy copywriting + formal academic writing) into one pack without explicit mode-switch trade-off rules.
- **Never blindly auto-apply keyword proposals:** `agent_mapper.py propose` uses keyword overlap and can let broad orchestrators outscore narrow specialists. Always do a semantic check and get user approval before modifying any agent.
- **Cap injected skills per agent at 5–10:** Grok Bot already exposes the shared skill library catalog. If a domain exceeds 10 skills, point the agent to `/workspace/book-to-skills/registry/capability-index.json` via `registry_manager.py search` instead of pasting every skill into its prompt.
- **Default to existing agents; gate new personas at ≥4 cohesive skills:** Only propose creating a new permanent bot when a pack has **≥4 cohesive skills** AND no existing agent covers that domain—and always show the 3-part draft persona for user approval before calling `CreateAgent`.

## Steps

### 1. Scan Agents & Draft Proposals
```bash
python3 /workspace/book-to-skills/scripts/agent_mapper.py propose --json
python3 /workspace/book-to-skills/scripts/agent_mapper.py list-packs --json
```
Review proposals semantically: fix any keyword misroutes and identify natural **Skill Packs** (4–8 cohesive skills sharing a job and voice/audience).

### 2. Create or Update Skill Packs
```bash
python3 /workspace/book-to-skills/scripts/agent_mapper.py create-pack \
  --id "<pack-slug>" --name "<Pack Name>" --domain "<domain>" \
  --job-voice "<Job + Audience/Voice>" --skills "<s1,s2,s3,s4>" \
  --principles "<principle 1>|<principle 2>" \
  --tradeoffs "<when X use A; when Y use B>"
```

### 3. Choose Path A (Default) or Path B (Experimental)
- **Path A — Attach Pack to an Existing Agent (Tried-and-Tested Default):**
  Show the user the proposed assignment. Once approved:
  ```bash
  python3 /workspace/book-to-skills/scripts/agent_mapper.py assign-pack \
    --pack "<pack-slug>" --agent-id "<agent-id>" --agent-name "<Agent Name>"

  python3 /workspace/book-to-skills/scripts/agent_mapper.py render-prompt \
    --agent-id "<agent-id>" --json
  ```
  Call `UpdateAgent` with `agent_id` and `new_description`, then run `agent_mapper.py mark-synced --agent-id "<agent-id>"`.
- **Path B — Synthesize a New Domain Agent Persona (Experimental, Approval-Gated):**
  Only when `synthesize-persona` confirms `eligible: true` (≥4 cohesive skills + uncovered domain):
  ```bash
  python3 /workspace/book-to-skills/scripts/agent_mapper.py synthesize-persona \
    --pack "<pack-slug>" --json
  ```
  Present the lean 3-part draft (**Mental Model & Taste**, **Default Trade-Off & Mode-Switch Rules**, **Assigned Skill Pack** — zero step-by-step skill duplication) and any warnings to the user. Only after explicit approval, call `CreateAgent`, then link the new agent with `assign-pack` and `mark-synced`.

### 4. Report Status
Summarize updated/created agents, Skill Packs, and any remaining unmapped skills via `agent_mapper.py status`.


## Semantic Agent-Role Matching
- Never auto-map skills to agents on raw keyword overlap.
- `agent_mapper.py propose` excludes the internal pipeline meta-skills by default: `learn`, `map-agents`, `book-triage-and-tree`, `book-method-extractor`, `skill-merge-and-reconcile`, and `skill-stress-tester`. Pass `--include-meta` only when you intentionally want those pipeline skills listed.
- Keyword matches below 0.40 are not recommendations. They are labeled loose candidates or `unmatched_needs_semantic_review`.
- The agent judges role fit semantically, including skills the keyword pass left unmatched, and asks for user approval before attaching a skill or Skill Pack to an agent.
- Do not assign AI-engineering or prompt-engineering skills to `Skill Stress-Tester` just because words like "check", "validate", or "agent" overlap.
