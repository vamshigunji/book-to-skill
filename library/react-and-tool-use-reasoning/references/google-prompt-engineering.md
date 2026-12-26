# Reference: Prompt Engineering

- **Author:** Lee Boonstra (Google)
- **Slug:** `google-prompt-engineering`
- **Processed:** 2026-12-25
- **Skills fed by this book:** `react-and-tool-use-reasoning`

## Frameworks
### ReAct (pp. 37–39)
Reason and act combines natural language reasoning with external tools such as search or a code interpreter. It is described as a first step towards agent modeling.

Loop:
1. Reason and generate a plan of action.
2. Perform the action.
3. Observe the result.
4. Update reasoning and plan the next action.
5. Continue until a solution.

## Decision Rules and Heuristics
- In practice, resend previous prompts and responses, and trim extra generated content.
- Set up the model with appropriate examples or instructions.
- Output length restriction matters for ReAct because the model may keep emitting useless tokens after the wanted response (p. 8).

## Worked Examples / Case Studies
- LangChain + Vertex AI + SerpAPI: "How many kids do the band members of Metallica have?" The trace searches the band, then each member, and returns 10.

## Citations
- pp. 37–39 and p. 8, used in `react-and-tool-use-reasoning`.
