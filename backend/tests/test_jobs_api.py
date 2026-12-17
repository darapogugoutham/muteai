"""Direct-to-S3 upload and processing enqueue API tests."""

import uuid
from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from muteai_backend.jobs import MAX_UPLOAD_BYTES, get_queue, get_s3_client, get_session
from muteai_backend.main import app
from muteai_backend.models import Base, File, Job, JobStatus, User
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


@pytest.fixture
def api(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session]]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    db = Session(engine)
    user = User(email="uploader@example.com")
    db.add(user)
    db.commit()
    s3 = MagicMock()
    s3.generate_presigned_post.return_value = {
        "url": "https://bucket.example/upload",
        "fields": {"key": "signed-key", "policy": "signed-policy"},
    }
    queue = MagicMock()
    monkeypatch.setenv("MUTEAI_S3_BUCKET", "test-videos")

    def session_override() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_s3_client] = lambda: s3
    app.dependency_overrides[get_queue] = lambda: queue
    try:
        with TestClient(app) as client:
            yield client, user.id, s3, queue, db
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def request_body(user_id: uuid.UUID, **overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "user_id": str(user_id),
        "filename": "clip.mp4",
        "content_type": "video/mp4",
        "size_bytes": 1_000_000,
        "prompt": "mute bad words",
    }
    body.update(overrides)
    return body


@pytest.mark.parametrize(
    ("filename", "content_type"),
    [("clip.avi", "video/x-msvideo"), ("clip.mp4", "video/webm")],
)
def test_rejects_wrong_file_type(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
    filename: str,
    content_type: str,
) -> None:
    client, user_id, s3, _, db = api

    response = client.post(
        "/jobs",
        json=request_body(user_id, filename=filename, content_type=content_type),
    )

    assert response.status_code == 422
    assert db.query(Job).count() == 0
    s3.generate_presigned_post.assert_not_called()


def test_rejects_oversize_file(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
) -> None:
    client, user_id, s3, _, db = api

    response = client.post(
        "/jobs", json=request_body(user_id, size_bytes=MAX_UPLOAD_BYTES + 1)
    )

    assert response.status_code == 422
    assert db.query(Job).count() == 0
    s3.generate_presigned_post.assert_not_called()


@pytest.mark.parametrize(
    ("filename", "content_type"),
    [
        ("clip.mov", "video/quicktime"),
        ("clip.mkv", "video/x-matroska"),
        ("clip.webm", "video/webm"),
    ],
)
def test_accepts_other_supported_video_types(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
    filename: str,
    content_type: str,
) -> None:
    client, user_id, _, _, _ = api

    response = client.post(
        "/jobs",
        json=request_body(user_id, filename=filename, content_type=content_type),
    )

    assert response.status_code == 201


def test_creates_job_and_starts_only_after_upload(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
) -> None:
    client, user_id, s3, queue, db = api

    created = client.post("/jobs", json=request_body(user_id))

    assert created.status_code == 201
    job_id = uuid.UUID(created.json()["id"])
    assert created.json()["status"] == "queued"
    assert created.json()["upload"] == {
        "method": "POST",
        "url": "https://bucket.example/upload",
        "fields": {"key": "signed-key", "policy": "signed-policy"},
        "expires_in": 900,
    }
    key = f"jobs/{job_id}/input.mp4"
    s3.generate_presigned_post.assert_called_once_with(
        Bucket="test-videos",
        Key=key,
        Fields={"Content-Type": "video/mp4"},
        Conditions=[
            {"Content-Type": "video/mp4"},
            ["content-length-range", 1, MAX_UPLOAD_BYTES],
        ],
        ExpiresIn=900,
    )
    job = db.get(Job, job_id)
    assert job is not None and job.status == JobStatus.QUEUED
    assert (
        db.query(File).filter_by(job_id=job_id, kind="input").one().storage_path == key
    )

    s3.head_object.side_effect = ClientError(
        {"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject"
    )
    missing = client.post(f"/jobs/{job_id}/start")
    assert missing.status_code == 409
    queue.send_task.assert_not_called()

    s3.head_object.side_effect = None
    s3.head_object.return_value = {
        "ContentLength": 1_000_000,
        "ContentType": "video/mp4",
    }
    started = client.post(f"/jobs/{job_id}/start")
    assert started.status_code == 202
    assert started.json()["status"] == "queued"
    assert db.get(Job, job_id).enqueued_at is not None  # type: ignore[union-attr]
    queue.send_task.assert_called_once_with(
        "muteai.process_job", args=[str(job_id)], task_id=str(job_id)
    )
    assert client.post(f"/jobs/{job_id}/start").status_code == 409


@pytest.mark.parametrize(
    ("size", "content_type"),
    [(2_000_000, "video/mp4"), (1_000_000, "video/webm")],
)
def test_start_rejects_upload_metadata_mismatch(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
    size: int,
    content_type: str,
) -> None:
    client, user_id, s3, queue, _ = api
    job_id = client.post("/jobs", json=request_body(user_id)).json()["id"]
    s3.head_object.return_value = {"ContentLength": size, "ContentType": content_type}

    assert client.post(f"/jobs/{job_id}/start").status_code == 409
    queue.send_task.assert_not_called()


def test_queue_failure_does_not_mark_job_enqueued(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
) -> None:
    client, user_id, s3, queue, db = api
    job_id = uuid.UUID(client.post("/jobs", json=request_body(user_id)).json()["id"])
    s3.head_object.return_value = {
        "ContentLength": 1_000_000,
        "ContentType": "video/mp4",
    }
    queue.send_task.side_effect = ConnectionError("Redis unavailable")

    response = client.post(f"/jobs/{job_id}/start")

    assert response.status_code == 503
    db.expire_all()
    job = db.get(Job, job_id)
    assert job is not None and job.enqueued_at is None
