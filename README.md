# Sahayak

AI customer support for online stores. Shoppers get help in English, Hindi and Hinglish. The agent looks up orders, checks the return policy, answers from the store's help articles with citations, and handles small cases on its own. A refund above the store's limit goes to a person, with the reasons laid out.

Sahayak is a B2B product: a store's team runs it, and the store's website and server talk to it over a public API with signed webhooks. The example workspace is **StyleNest**, an Indian fashion store, and everything in it is invented.

> **Status:** under active development. The API works today. The web app and the chat widget are being built, see the [roadmap](#roadmap).

## What it does

- **An agent that uses tools.** A LangGraph agent looks up orders and asks the return policy. Every conversation is saved with each message, tool call and result, and replies stream as they are written.
- **Money rules in code.** The refund limit, return window and duplicate-refund checks run inside the tools, so a clever message cannot talk the agent past them.
- **Human approval.** A refund up to the store's limit is issued once the customer confirms. A larger one waits for a teammate to approve or reject it, and the answer reaches the same chat.
- **Cited answers.** Help articles are split into passages, searched by meaning, and cited in the reply.
- **Evaluations as a release gate.** 205 conversations in English, Hinglish and Hindi, graded by code and enforced in CI.
- **Voice.** Speech in and out through Deepgram, with a browser-speech fallback when there is no key.
- **For other systems.** Publishable and secret API keys, a public REST API, signed webhooks and rate limits.
- **Workspaces and roles.** Viewer, agent, admin and owner, rotating refresh tokens and an audit log.
- **Free-tier models.** OpenRouter, then Groq, then Google, in a fallback chain. A scripted mock model covers tests and offline use.

## How a conversation goes

1. A shopper writes to the agent, or speaks to it.
2. The agent looks up the order (the shopper proves who they are with the email or phone on it), searches the help articles, or checks whether an item can be returned.
3. The return-policy engine, which is plain code and not the model, decides what is eligible and how much can be refunded.
4. A refund within the limit is issued. A larger one is saved as pending and a teammate decides.
5. A teammate can take over any conversation. The agent stays quiet until it is handed back.

## Tech stack

| | |
| --- | --- |
| API | Python 3.12, FastAPI, async SQLAlchemy 2, Alembic |
| Database | PostgreSQL 16 with pgvector (SQLite for quick local runs and tests) |
| Agent | LangGraph |
| Models | OpenRouter, Groq and Google free tiers |
| Voice | Deepgram |
| Tooling | GitHub Actions, Docker Compose, pytest, ruff |

The design and its trade-offs are in [docs/architecture.md](docs/architecture.md).

## Run it

With Docker, Postgres included:

```bash
docker compose up --build
```

Without Docker, on a SQLite file:

```bash
cd apps/api
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env
alembic upgrade head
uvicorn --factory sahayak.main:create_app --reload
```

The interactive API docs are at <http://localhost:8000/docs>. With the virtual environment active, `make api`, `make test`, `make lint` and `make migrate` work from the repository root.

### Load the example store

Register a workspace with `POST /api/v1/auth/register`, then load StyleNest's customers, products and orders into it:

```bash
make seed SLUG=my-store
```

A workspace owner can do the same with `POST /api/v1/workspace/demo-data`. The data is the same every time, with dates counted back from today, and some orders are set up so that each return rule has one that shows it. See [docs/return-policy.md](docs/return-policy.md).

## Set up an AI model

One free key is enough. More give a longer fallback chain.

| Provider | Get a key |
| --- | --- |
| OpenRouter | <https://openrouter.ai/keys> |
| Groq | <https://console.groq.com/keys> |
| Google Gemini | <https://aistudio.google.com/apikey> |

Put keys in `apps/api/.env`, which git ignores. Never put a key in code or an issue.

```bash
make llm-check    # which providers answer, how fast, and why one failed
make kb-check     # whether the embeddings work
```

Free models are renamed and retired often. If a check says a model is gone, change `SAHAYAK_OPENROUTER_MODEL`, `SAHAYAK_GROQ_MODEL` or `SAHAYAK_GOOGLE_MODEL`. With no key at all, `SAHAYAK_LLM_PROVIDERS=mock` runs the scripted model.

Free models may keep or train on what you send them. Use invented data with them, never real customer data.

For voice, set `SAHAYAK_DEEPGRAM_API_KEY` and run `make voice-check`. Deepgram's text-to-speech voices do not speak Hindi, so Hindi replies are left to the client's own speech.

## Evaluations

```bash
make evals        # mock model, no key needed; CI enforces this
make evals-live   # your real models, spends free-tier quota
```

The mock run shows that the refund rules, the identity check and the citations hold. It does not measure how well a real model understands people, which is what the live run is for.

## Documentation

- [Architecture](docs/architecture.md)
- [API reference](docs/api.md)
- [Return policy](docs/return-policy.md)

## Roadmap

- [x] API: authentication, workspaces, roles, audit log
- [x] Orders, customers and the return-policy engine
- [x] Support agent with streaming replies and human approval for large refunds
- [x] Help-article search with citations
- [x] Evaluations with a release gate
- [x] Voice, public API, API keys and signed webhooks
- [ ] Your own AI provider key per workspace
- [ ] Product catalog with CSV import and an ingestion API
- [ ] Web app: console, landing page and demo store
- [ ] Embeddable chat widget with store branding
- [ ] Cost tracking, deployment guide and load test
- [ ] WooCommerce and Shopify connectors

## License

[MIT](LICENSE)
