.PHONY: api test lint format migrate seed llm-check kb-check evals evals-live voice-check

api: ## run the API on http://localhost:8000 (docs at /docs)
	cd apps/api && uvicorn --factory sahayak.main:create_app --reload

test: ## run the API tests
	cd apps/api && python -m pytest -q

lint: ## lint and check formatting of the API code
	cd apps/api && ruff check . && ruff format --check .

format: ## format the API code
	cd apps/api && ruff check --fix . && ruff format .

migrate: ## apply database migrations
	cd apps/api && alembic upgrade head

seed: ## load the StyleNest example store into a workspace: make seed SLUG=stylenest
	cd apps/api && python -m sahayak.seed --slug $(or $(SLUG),stylenest)

llm-check: ## ask each AI provider a tiny question to see whether its key and model work
	cd apps/api && python -m sahayak.llm --check

kb-check: ## embed two sentences to see whether the embedding setup works and tells related text from unrelated
	cd apps/api && python -m sahayak.knowledge --check

evals: ## run the evaluation cases against the built-in mock model and check the release gate
	cd apps/api && python -m sahayak.evals run --gate

evals-live: ## run them against the real models from your .env (spends free-tier quota, takes minutes)
	cd apps/api && python -m sahayak.evals run --provider live --judge --out evals-live-report.md

voice-check: ## try your Deepgram key: speak a sentence, listen to it again (add WAV=file.wav for Hinglish)
	cd apps/api && python -m sahayak.voice check $(if $(WAV),--wav $(abspath $(WAV)),)
