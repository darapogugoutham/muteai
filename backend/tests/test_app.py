"""Startup smoke test for the FastAPI scaffold."""

from fastapi.testclient import TestClient
from muteai_backend.main import app


def test_openapi_document_is_served() -> None:
    response = TestClient(app).get("/openapi.json")

    assert response.status_code == 200
    assert response.json()["info"]["title"] == "MuteAI"


def test_health_returns_ok() -> None:
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
