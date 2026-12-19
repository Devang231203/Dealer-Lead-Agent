# How the agent loop works

A plain-words explanation of the loop in `src/agent.py`.

## 1. The tool-calling loop

The agent talks to the model through the **Chat Completions API**, which Groq and Ollama both offer in the
same OpenAI-compatible format.

**Tools are described, not given.** The model never runs code. We send it a list of tool descriptions
(`TOOLS` in `src/tools.py`). Each one looks like this:

```json
{"type": "function",
 "function": {"name": "run_sql",
              "description": "Run ONE read-only SQLite SELECT query ...",
              "parameters": {"type": "object",
                             "properties": {"query": {"type": "string", "description": "..."}},
                             "required": ["query"]}}}
```

The `description` is how the model decides *when* to use the tool. The `parameters` block is a JSON schema
that says *what arguments* to send.

**The model asks for a tool.** When the model wants data, it doesn't answer yet. Its reply has a
`tool_calls` list, and `finish_reason` is `"tool_calls"`. Each tool call has:

- an `id`, for example `call_abc123`;
- `function.name`, for example `score_leads`;
- `function.arguments`, a **JSON string**, for example `"{\"top_n\": 20}"`.

The model can ask for several tools in one reply.

**My code runs the tool and sends the result back.** For each call, `run_tool(name, arguments)` runs the
Python function and returns its result as JSON text. Two messages are added to the conversation:

1. The model's own assistant message, including its `tool_calls`.
2. One message per call: `{"role": "tool", "tool_call_id": "<the same id>", "content": "<result JSON>"}`.

The `tool_call_id` tells the model which result belongs to which request. Then we call the model again
with the longer conversation.

**When the loop stops.**
- The normal case: the model replies without any `tool_calls` (`finish_reason` is `"stop"`), so that reply
  is the final answer.
- The safety stops: after **15 steps** (15 model calls), or if the free rate limit cannot be recovered.

## 2. How context is kept

The API has no memory of its own. Each request carries the **whole message history**: the system prompt,
the user's question, every assistant message with its tool calls, and every tool result. When the model
writes its final answer, it can see everything the tools returned during the run. That is also why long
tool results cost tokens on every later step. `run_agent` cuts any single tool result at 12,000 characters
to stay inside free-tier token limits.

## 3. What can go wrong, and the guard for each

| Risk | What it looks like | Guard in this project |
|---|---|---|
| Infinite loop | The model keeps calling tools and never answers | Hard limit of 15 steps (`MAX_STEPS`). The run stops with `stopped_reason = "max_steps"`. Tested with a fake client that always asks for a tool. |
| Made-up numbers | The model "remembers" a conversion rate or a probability | The system prompt says every number must come from a tool result. The eval check `numbers_grounded` compares every number in the answer against the tool results of that run. |
| Unsafe tool calls | "Delete all leads", or SQL injection like `SELECT 1; DROP TABLE leads` | `run_sql` accepts only one `SELECT`/`WITH` statement and rejects write keywords, comments and `;`. The database is also opened in **SQLite read-only mode**, so even a missed case cannot write. No tool can delete or edit leads. `save_recommendations` only inserts into its own table and skips leads that already bought. Evals check that the data fingerprint is unchanged. |
| Invalid JSON arguments | Small models send `{query: SELECT ...}` or cut-off JSON | `run_tool` accepts a dict or a JSON string. Broken JSON returns `{"error": "Arguments are not valid JSON ..."}` as the tool result, so the model can read it and try again. If Groq itself rejects a malformed tool call (HTTP 400 `tool_use_failed`), the agent tells the model to resend valid JSON. Unknown or missing arguments also come back as readable errors. |
| Free-tier rate limits (HTTP 429) | Groq refuses requests over the per-minute or per-day limit | `LLMCaller` waits for the `retry-after` header if there is one, otherwise 5, 15, then 45 seconds, and retries. If a backup model is set in `.env`, the agent switches to it instead of waiting more than 10 seconds, and the conversation carries on. With no backup left, the run stops with a clear message after 3 failed retries, or if the provider asks for a wait over 120 seconds (the daily limit). Every request is counted and logged. The eval runner marks the remaining runs "not run" instead of "failed". |

## 4. Why the same code runs on Groq or Ollama

Groq and Ollama both implement the **same OpenAI-compatible HTTP API**: the same `/chat/completions`
endpoint, the same `tools` and `tool_calls` format and the same message roles. The `openai` Python package
is just a client for that API shape. The agent creates it as
`OpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY)` and sends `model=LLM_MODEL`. Pointing those three
values at `https://api.groq.com/openai/v1` with a Groq key, or at `http://localhost:11434/v1` with any
dummy key, changes the server and the model but not the protocol. So no code changes.

What *can* change is quality. Different models follow tool schemas and instructions with different
reliability, which is why the evals record the provider and model used.
