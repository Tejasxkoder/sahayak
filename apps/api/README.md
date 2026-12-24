# Sahayak API

FastAPI backend for Sahayak: accounts, workspaces, roles, the StyleNest store domain and the support agent.

## Run it

```bash
cd apps/api
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env
alembic upgrade head                                   # creates the tables
uvicorn --factory sahayak.main:create_app --reload
```

The API is at http://localhost:8000 and the interactive docs at http://localhost:8000/docs.
With no setup it uses a SQLite file. To use Postgres, set `SAHAYAK_DATABASE_URL` (see `.env.example`).

From the repository root, `make api` and `make test` do the same.

## Layout

```
src/sahayak/
  core/       settings, logging, errors, middleware, password and token handling
  db/         engine, base class, column types
  models/     SQLAlchemy tables
  schemas/    request and response shapes (Pydantic)
  services/   business rules, one transaction per call
  domain/     pure rules with no database, like the return policy
  knowledge/  chunking, embedders, the example help articles
  llm/        AI providers: OpenAI-format client, fallback chain, mock
  agent/      the LangGraph agent: prompts, tools, one turn of a conversation
  api/        routers and shared dependencies
  main.py     create_app()
migrations/   Alembic migrations
tests/
```

Routes stay thin: they validate input, call a service, and shape the output. Rules such as
"a workspace always keeps one owner" live in `services/`, so they hold no matter who calls.

## Test it

```bash
pytest                      # SQLite in memory, no setup, about a minute
ruff check . && ruff format --check .
```

The tests never call a real AI model: they run the agent against a scripted mock. To check your real keys, run `python -m sahayak.llm --check` (see the root README).

To run the same tests against Postgres, as CI does:

```bash
SAHAYAK_TEST_DATABASE_URL=postgresql+asyncpg://sahayak:sahayak@localhost:5432/sahayak_test pytest
```

That database is emptied at the start of every test, so never point it at data you care about.
