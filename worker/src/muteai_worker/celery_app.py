"""Celery entry point for MuteAI processing tasks."""

import os
from pathlib import Path

from celery import Celery
from dotenv import load_dotenv

if os.getenv("MUTEAI_LOAD_DOTENV") == "1":
    load_dotenv(Path(__file__).resolve().parents[3] / ".env")

app = Celery(
    "muteai",
    broker=os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0"),
)
app.conf.imports = ("muteai_worker.tasks",)
