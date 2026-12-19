# AGENTS.md – Dealer Lead Agent

## Project
An AI agent that helps a car dealership's sales team decide which leads (enquiries) to follow up today, and explains why.

## Stack
- Python 3.11
- pandas, numpy, SQLite
- scikit-learn, xgboost, joblib
- pytest
- streamlit
- A free LLM with tool calling (function calling)

## LLM access (free only)
- Use the `openai` Python SDK **only as a client** for an OpenAI-compatible endpoint (Chat Completions API with `tools`). No OpenAI account is needed.
- Default provider: **Groq free tier**, base URL `https://api.groq.com/openai/v1`.
- Automatic backups: free models listed in `.env` as `LLM_BACKUP1_...` to `LLM_BACKUP5_...` (other Groq models, then Google Gemini). A key is never sent to a different provider.
- Offline option: **local Ollama server**, base URL `http://localhost:11434/v1`.
- **No paid API is used anywhere in this project.** Do not import or install the `anthropic` SDK.
- Switching provider means changing `.env` only, never code.

## Secrets and configuration
- Read `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` and the `LLM_BACKUP...` values only from `.env`, using `python-dotenv`.
- Never print, log or hard-code the API key. Logs may name the provider (base URL) and model, never the key.
- `.env` is git-ignored. `.env.example` holds placeholders only.

## Rate limits
Free tiers have rate limits. Any code that calls the LLM must:
- Handle HTTP 429: wait for the `retry-after` header if present; otherwise back off 5, 15, then 45 seconds; then give up with a clear message saying the free limit was reached.
- With a backup model left, switch to it instead of waiting more than 10 seconds. The evals never switch, so each report measures one model.
- Count the LLM requests it makes and report the count.

## Code style
- Keep functions small, typed (type hints) and documented (docstrings).
- Add a pytest test for every non-trivial function.
- Tests must never call the real LLM; use a fake client instead. Tests must not need network access.

## Results and honesty
- Never invent results. Any metric must come from running code and be saved to `results/`.
- Use random seed **42** everywhere so results are reproducible.

## Folder layout
```
data/      raw and cleaned data, SQLite database (generated files are git-ignored)
src/       application code (cleaning, model, tools, agent, app)
evals/     agent evaluation cases and runner
tests/     pytest tests
results/   metrics and reports produced by running code
models/    trained model files (git-ignored)
logs/      agent run logs (git-ignored)
docs/      explanations (agent loop) and the code review
```
