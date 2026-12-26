# Reference: Prompt Engineering

- **Author:** Lee Boonstra (Google)
- **Slug:** `google-prompt-engineering`
- **Processed:** 2026-12-25
- **Skills fed by this book:** `apply-reasoning-prompt-techniques`

## Frameworks
### Step-back prompting (pp. 25–28)
Ask a general question, then feed that answer into the specific task prompt. Intended to activate background knowledge and to mitigate bias by focusing on general principles.

### Chain of thought (pp. 29–31)
Generate intermediate reasoning steps. Low effort, no fine-tuning required, interpretable, and more robust across model versions. Costs more output tokens.

### Self-consistency (pp. 32–35)
1. Generate diverse reasoning paths by prompting multiple times at high temperature.
2. Extract each answer.
3. Choose the most common answer.
High cost; gives a pseudo-probability of correctness.

### Tree of thoughts (pp. 36–37)
Generalizes CoT by exploring multiple reasoning paths. Each thought is a coherent intermediate language sequence. Suited to complex tasks that require exploration.

## Decision Rules and Heuristics
- CoT: answer after the reasoning; extract the answer separately; temperature 0.
- Self-consistency: high temperature to diversify paths.
- Tables 9 and 10 sit inside the step-back section but are captioned "self consistency". Trust the section text, not those captions.

## Worked Examples / Case Studies
- Step-back: first list engaging FPS themes, then write the level storyline using those themes as context.
- CoT: age riddle fails without steps and succeeds when steps are requested.
- Self-consistency: classify an email as IMPORTANT or NOT IMPORTANT across attempts and take the majority.

## Citations
- pp. 25–37 and p. 64, used in `apply-reasoning-prompt-techniques`.
