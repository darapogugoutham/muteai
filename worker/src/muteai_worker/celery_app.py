"""Celery entry point; application tasks will be added later."""

import os
from pathlib import Path

from celery import Celery
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[3] / ".env")

app = Celery(
    "muteai",
    broker=os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0"),
)
