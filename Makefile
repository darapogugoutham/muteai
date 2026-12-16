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
	$(PYTHON) -m celery -A muteai_worker.celery_app:app worker --loglevel=info

test:
	$(PYTHON) -m unittest discover -s backend/tests -v || test $$? -eq 5
	$(PYTHON) -m unittest discover -s worker/tests -v || test $$? -eq 5
	$(NPM) run test --workspace frontend

lint:
	$(PYTHON) -m ruff check backend worker
	$(PYTHON) -m ruff format --check backend worker
	$(NPM) run lint --workspace frontend
	$(NPM) run format:check --workspace frontend

format:
	$(PYTHON) -m ruff check --fix backend worker
	$(PYTHON) -m ruff format backend worker
	$(NPM) run format --workspace frontend
