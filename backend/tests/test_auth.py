"""Password login, token ownership, and per-user job creation limits."""

import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import jwt
import pytest
import redis
from fastapi.testclient import TestClient
from muteai_backend.jobs import get_queue, get_s3_client, get_session
from muteai_backend.main import app
from muteai_backend.models import Base, Job, User
from muteai_backend.rate_limit import JobCreationLimiter, get_rate_limiter
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

PASSWORD = "a long test password 123"


class FakeRedis:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def eval(self, _script: str, _keys: int, key: str, _window: int) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def ttl(self, _key: str) -> int:
        return 3600


@pytest.fixture
def auth_api(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, Session, MagicMock, JobCreationLimiter]]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    db = Session(engine)
    s3 = MagicMock()
    s3.generate_presigned_post.return_value = {
        "url": "https://bucket.example/upload",
        "fields": {"key": "signed"},
    }
    monkeypatch.setenv("MUTEAI_JWT_SECRET", "test-secret-" * 6)
    monkeypatch.setenv("MUTEAI_S3_BUCKET", "test-videos")
    limiter = JobCreationLimiter(FakeRedis(), limit=10, window_seconds=3600)

    def session_override() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_s3_client] = lambda: s3
    app.dependency_overrides[get_queue] = lambda: MagicMock()
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    try:
        with TestClient(app) as client:
            yield client, db, s3, limiter
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def register(client: TestClient, email: str) -> tuple[str, uuid.UUID]:
    response = client.post(
        "/auth/register", json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 201, response.text
    return response.json()["access_token"], uuid.UUID(response.json()["user_id"])


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def job_body() -> dict[str, object]:
    return {
        "filename": "clip.mp4",
        "content_type": "video/mp4",
        "size_bytes": 100,
        "prompt": "mute bad words",
    }


def test_register_hashes_password_and_login_issues_token(
    auth_api: tuple[TestClient, Session, MagicMock, JobCreationLimiter],
) -> None:
    client, db, _, _ = auth_api
    token, user_id = register(client, "Person@Example.com")
    user = db.get(User, user_id)
    assert user is not None
    assert user.email == "person@example.com"
    assert user.password_hash is not None
    assert user.password_hash.startswith("$argon2id$")
    assert PASSWORD not in user.password_hash

    login = client.post(
        "/auth/login", json={"email": "person@example.com", "password": PASSWORD}
    )
    assert login.status_code == 200
    assert login.json()["token_type"] == "bearer"
    assert login.json()["access_token"] != token
    assert (
        client.post(
            "/auth/login", json={"email": "person@example.com", "password": "wrong"}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/register", json={"email": "PERSON@example.com", "password": PASSWORD}
        ).status_code
        == 409
    )


def test_registration_requires_jwt_secret(
    auth_api: tuple[TestClient, Session, MagicMock, JobCreationLimiter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, db, _, _ = auth_api
    monkeypatch.delenv("MUTEAI_JWT_SECRET")

    response = client.post(
        "/auth/register", json={"email": "person@example.com", "password": PASSWORD}
    )

    assert response.status_code == 503
    assert db.query(User).count() == 0


def test_missing_or_invalid_token_cannot_create_or_read_job(
    auth_api: tuple[TestClient, Session, MagicMock, JobCreationLimiter],
) -> None:
    client, _, _, _ = auth_api
    token, _ = register(client, "owner@example.com")
    job_id = client.post("/jobs", json=job_body(), headers=headers(token)).json()["id"]

    assert client.post("/jobs", json=job_body()).status_code == 401
    assert client.get(f"/jobs/{job_id}").status_code == 401
    assert (
        client.get(f"/jobs/{job_id}", headers=headers("not-a-jwt")).status_code == 401
    )


def test_expired_token_is_rejected(
    auth_api: tuple[TestClient, Session, MagicMock, JobCreationLimiter],
) -> None:
    client, _, _, _ = auth_api
    _, user_id = register(client, "owner@example.com")
    now = datetime.now(timezone.utc)
    expired = jwt.encode(
        {
            "sub": str(user_id),
            "iat": now - timedelta(hours=2),
            "exp": now - timedelta(hours=1),
            "iss": "muteai",
            "aud": "muteai-api",
            "jti": str(uuid.uuid4()),
        },
        "test-secret-" * 6,
        algorithm="HS256",
    )

    assert (
        client.post("/jobs", json=job_body(), headers=headers(expired)).status_code
        == 401
    )


def test_all_job_routes_require_authentication(
    auth_api: tuple[TestClient, Session, MagicMock, JobCreationLimiter],
) -> None:
    client, _, _, _ = auth_api
    job_id = uuid.uuid4()
    responses = [
        client.post("/jobs", json=job_body()),
        client.post(f"/jobs/{job_id}/start"),
        client.get(f"/jobs/{job_id}"),
        client.patch(f"/jobs/{job_id}/intervals", json={"intervals": []}),
        client.post(f"/jobs/{job_id}/render", json={"mode": "mute"}),
        client.get(f"/jobs/{job_id}/download"),
    ]

    assert all(response.status_code == 401 for response in responses)


def test_other_user_cannot_access_any_job_route(
    auth_api: tuple[TestClient, Session, MagicMock, JobCreationLimiter],
) -> None:
    client, db, _, _ = auth_api
    owner_token, owner_id = register(client, "owner@example.com")
    other_token, other_id = register(client, "other@example.com")
    job_id = client.post("/jobs", json=job_body(), headers=headers(owner_token)).json()[
        "id"
    ]
    assert db.get(Job, uuid.UUID(job_id)).user_id == owner_id  # type: ignore[union-attr]

    other = headers(other_token)
    assert client.get(f"/jobs/{job_id}", headers=other).status_code == 404
    assert client.post(f"/jobs/{job_id}/start", headers=other).status_code == 404
    assert (
        client.patch(
            f"/jobs/{job_id}/intervals", json={"intervals": []}, headers=other
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/jobs/{job_id}/render", json={"mode": "mute"}, headers=other
        ).status_code
        == 404
    )
    assert client.get(f"/jobs/{job_id}/download", headers=other).status_code == 404
    assert (
        client.post(
            "/jobs",
            json={**job_body(), "user_id": str(other_id)},
            headers=headers(owner_token),
        ).status_code
        == 422
    )


def test_job_creation_rate_limit_returns_429(
    auth_api: tuple[TestClient, Session, MagicMock, JobCreationLimiter],
) -> None:
    client, _, s3, limiter = auth_api
    limiter.limit = 1
    token, _ = register(client, "owner@example.com")

    first = client.post("/jobs", json=job_body(), headers=headers(token))
    second = client.post("/jobs", json=job_body(), headers=headers(token))

    assert first.status_code == 201
    assert second.status_code == 429
    assert second.headers["Retry-After"] == "3600"
    s3.generate_presigned_post.assert_called_once()


def test_job_creation_fails_closed_when_redis_is_unavailable(
    auth_api: tuple[TestClient, Session, MagicMock, JobCreationLimiter],
) -> None:
    client, _, s3, limiter = auth_api
    token, _ = register(client, "owner@example.com")
    limiter.client = MagicMock()
    limiter.client.eval.side_effect = redis.ConnectionError("Redis unavailable")

    response = client.post("/jobs", json=job_body(), headers=headers(token))

    assert response.status_code == 503
    s3.generate_presigned_post.assert_not_called()


def test_job_creation_limit_is_per_user(
    auth_api: tuple[TestClient, Session, MagicMock, JobCreationLimiter],
) -> None:
    client, _, _, limiter = auth_api
    limiter.limit = 1
    owner_token, _ = register(client, "owner@example.com")
    other_token, _ = register(client, "other@example.com")

    assert (
        client.post("/jobs", json=job_body(), headers=headers(owner_token)).status_code
        == 201
    )
    assert (
        client.post("/jobs", json=job_body(), headers=headers(owner_token)).status_code
        == 429
    )
    assert (
        client.post("/jobs", json=job_body(), headers=headers(other_token)).status_code
        == 201
    )
