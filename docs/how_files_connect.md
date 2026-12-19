# How the files connect

The project has two parts. The first part prepares the data and the model, and you run it once. The second part
answers questions, and it runs every time someone asks one. They meet at two files: `data/leads.db` and
`models/lead_scorer.pkl`.

```mermaid
flowchart TD
    subgraph once["Part 1: prepare (run once)"]
        G["data/generate_leads.py<br>makes 5,000 synthetic leads"] --> C["src/clean.py<br>fixes the data"]
        C --> DB[("data/leads.db")]
        A["src/connectors/ads_connector.py<br>loads sample ad data"] --> DB
        DB --> M["src/model.py<br>trains the lead scorer"]
        M --> P[("models/lead_scorer.pkl")]
    end
    subgraph ask["Part 2: answer a question"]
        APP["src/app.py<br>web page"] --> AG["src/agent.py<br>talks to the LLM"]
        AG --> T["src/tools.py<br>the 5 things the agent can do"]
    end
    T --> DB
    T --> P
```

## What each file does

| File | Its one job | Project files it uses |
|---|---|---|
| `src/config.py` | Paths, the random seed and fixed lists | none |
| `src/db.py` | Creates and reads the SQLite database | none |
| `data/generate_leads.py` | Makes the raw leads, with planted mistakes | `config` |
| `src/clean.py` | Fixes the mistakes and fills the database | `config`, `db` |
| `src/connectors/ads_connector.py` | Loads ad data and works out cost per sale | `config`, `db` |
| `src/connectors/http_client.py` | Sends API requests, waits on rate limits | none |
| `src/connectors/ads_api.py` | Reads campaigns from the Google Ads and Meta APIs | `ads_connector`, `http_client` |
| `src/connectors/consent.py` | Decides who may be contacted | `clean` |
| `src/connectors/crm_connector.py` | Reads HubSpot contacts into their own lead database | `config`, `db`, `clean`, `consent`, `http_client` |
| `src/connectors/mock_server.py` | Plays the three APIs on your own computer | `config` |
| `src/connectors/run_connectors.py` | Runs all the API connectors | `config`, `generate_leads` and the connectors above |
| `src/model.py` | Trains, tests and loads the lead scorer | `config`, `db` |
| `src/tools.py` | The 5 tools the agent can call | `config`, `db`, `clean`, `model`, `ads_connector` |
| `src/agent.py` | The loop between the LLM and the tools | `config`, `tools` |
| `src/app_data.py` | Numbers and tables for the web page | `config`, `db` |
| `src/app.py` | The web page | `config`, `agent`, `app_data` |
| `src/run_queries.py` | Prints the 5 queries in `src/queries.sql` | `config`, `db` |
| `evals/run_evals.py` | Tests the agent's answers on 15 cases | `config`, `db`, `clean`, `agent`, `evals/checks.py` |
| `evals/checks.py` | The rules that pass or fail an answer | `config`, `db` |

**The rule:** a file only uses files nearer the start of the chain, never the other way round.

```
config, db  →  clean, model, ads_connector  →  tools  →  agent  →  app, evals
```

So `tools.py` knows nothing about the LLM, and `agent.py` knows nothing about the web page. `tools.py` uses
`clean.py` for one thing only: the same phone-number rule, so that duplicates are spotted the same way everywhere.

## What happens when you ask a question

Question: "Which 20 leads should we call today and why?"

1. `app.py` passes the question to `run_agent()` in `agent.py`.
2. `agent.py` sends the LLM the question and the list of tools.
3. The LLM asks for `score_leads`. `agent.py` passes that to `run_tool()` in `tools.py`.
4. `tools.py` reads the open leads from `leads.db`, scores them with `lead_scorer.pkl` and returns the top 20.
5. The LLM writes a reason for each lead and asks for `save_recommendations`, which stores the list.
6. The LLM replies without asking for a tool, so the loop stops. `agent.py` saves a log in `logs/`.
7. `app.py` shows the call list, the answer and every tool call.

The loop itself is explained in [agent_loop.md](agent_loop.md).

## Reading order

Start at the bottom of the chain: `config.py`, `db.py`, `clean.py`, `model.py`, `tools.py`, `agent.py`, then
`app.py`. Short on time? Read `run_agent()` in `agent.py` and `run_tool()` in `tools.py`. They are the core.
