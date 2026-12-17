PYTHON ?= .venv/bin/python
NPM ?= npm

.PHONY: dev dev-backend dev-frontend dev-worker test lint format

dev:
	$(NPM) run dev

dev-backend:
	$(PYTHON) -m uvicorn muteai_backend.main:app --reload --reload-dir backend/src --env-file .env

dev-frontend:
	$(NPM) run dev --workspace frontend

dev-worker:
	MUTEAI_LOAD_DOTENV=1 $(PYTHON) -m celery -A muteai_worker.celery_app:app worker --loglevel=info

test:
	$(PYTHON) -m pytest
	$(NPM) run test --workspace frontend

lint:
	$(PYTHON) -m ruff check backend worker muteai
	$(PYTHON) -m ruff format --check backend worker muteai
	$(PYTHON) -m mypy
	$(NPM) run lint --workspace frontend
	$(NPM) run format:check --workspace frontend

format:
	$(PYTHON) -m ruff check --fix backend worker muteai
	$(PYTHON) -m ruff format backend worker muteai
	$(NPM) run format --workspace frontend
