# Reference: Prompt Engineering

- **Author:** Lee Boonstra (Google)
- **Slug:** `google-prompt-engineering`
- **Processed:** 2026-12-25
- **Skills fed by this book:** `configure-llm-sampling-and-output`

## Frameworks
### Sampling controls (pp. 8–12)
- LLMs predict a probability for each vocabulary token; sampling chooses the next token.
- Temperature controls randomness. 0 is greedy decoding.
- Top-K keeps the K most likely tokens. Top-K of 1 equals greedy decoding.
- Top-P keeps the smallest set of top tokens whose cumulative probability does not exceed P. Range 0 to 1.
- Output length limits tokens generated. It does not rewrite the answer to be stylistically shorter.

## Decision Rules and Heuristics
- Balanced start: temperature 0.2, top-P 0.95, top-K 30.
- Creative start: temperature 0.9, top-P 0.99, top-K 40.
- Less creative start: temperature 0.1, top-P 0.9, top-K 20.
- Single correct answer: temperature 0.
- Repetition loop bug: repeated filler until the output window fills; retune temperature and top-K/top-P.

## Worked Examples / Case Studies
- Movie-review classification uses temperature 0.1 and a token limit of 5 (Table 1).

## Anti-Patterns Noted by the Author
- More freedom in sampling and output length can make text less relevant.
- A short token limit can truncate structured output such as JSON.

## Citations
- pp. 8–12, "LLM output configuration" through "Putting it all together", used in `configure-llm-sampling-and-output`.
