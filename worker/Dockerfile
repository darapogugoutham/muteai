FROM python:3.11-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/pyproject.toml /app/backend/pyproject.toml
COPY backend/src /app/backend/src
COPY worker/pyproject.toml /app/worker/pyproject.toml
COPY worker/src /app/worker/src
RUN python -m pip install --no-cache-dir -e /app/backend
RUN python -m pip install --no-cache-dir -e '/app/worker[asr,llm]'

CMD ["celery", "-A", "muteai_worker.celery_app:app", "worker", "--loglevel=info"]
