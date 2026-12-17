"""Direct-to-S3 upload and processing enqueue API tests."""

import uuid
from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient
from muteai_backend.auth import get_current_user
from muteai_backend.jobs import MAX_UPLOAD_BYTES, get_queue, get_s3_client, get_session
from muteai_backend.main import app
from muteai_backend.models import Base, DetectedInterval, File, Job, JobStatus, User
from muteai_backend.rate_limit import get_rate_limiter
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
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_rate_limiter] = lambda: MagicMock()
    try:
        with TestClient(app) as client:
            yield client, user.id, s3, queue, db
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def request_body(user_id: uuid.UUID, **overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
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


def review_job(db: Session, user_id: uuid.UUID) -> Job:
    job = Job(
        id=uuid.uuid4(),
        user_id=user_id,
        prompt="mute bad words",
        status=JobStatus.AWAITING_REVIEW,
        transcript=[
            {"text": "hello", "start": 0.1, "end": 0.3, "confidence": 0.9},
            {"text": "damn", "start": 0.5, "end": 0.7, "confidence": 0.8},
        ],
    )
    job.intervals.append(
        DetectedInterval(start_seconds=0.4, end_seconds=0.8, matched_text="damn")
    )
    db.add(job)
    db.commit()
    return job


def test_get_job_returns_status_intervals_and_transcript(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
) -> None:
    client, user_id, _, _, db = api
    job = review_job(db, user_id)

    response = client.get(f"/jobs/{job.id}")

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(job.id)
    assert body["status"] == "awaiting_review"
    assert body["transcript"] == job.transcript
    assert body["intervals"][0]["start"] == 0.4
    assert body["intervals"][0]["end"] == 0.8
    assert body["intervals"][0]["matched_text"] == "damn"
    assert client.get(f"/jobs/{uuid.uuid4()}").status_code == 404


def test_patch_intervals_confirms_and_replaces_review_list(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
) -> None:
    client, user_id, _, _, db = api
    job = review_job(db, user_id)

    response = client.patch(
        f"/jobs/{job.id}/intervals",
        json={"intervals": [{"start": 0.5, "end": 0.7}]},
    )

    assert response.status_code == 200
    db.expire_all()
    saved = db.get(Job, job.id)
    assert saved is not None and saved.reviewed_at is not None
    intervals = db.query(DetectedInterval).filter_by(job_id=job.id).all()
    assert [(item.start_seconds, item.end_seconds) for item in intervals] == [
        (0.5, 0.7)
    ]
    assert response.json()["intervals"][0]["matched_text"] == "damn"
    assert (
        client.patch(
            f"/jobs/{job.id}/intervals",
            json={"intervals": [{"start": 0.8, "end": 0.4}]},
        ).status_code
        == 422
    )


def test_render_before_review_returns_409_then_enqueues_after_confirmation(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
) -> None:
    client, user_id, _, queue, db = api
    job = review_job(db, user_id)

    early = client.post(f"/jobs/{job.id}/render", json={"mode": "beep"})
    assert early.status_code == 409
    queue.send_task.assert_not_called()

    confirmed = client.patch(f"/jobs/{job.id}/intervals", json={"intervals": []})
    assert confirmed.status_code == 200
    started = client.post(f"/jobs/{job.id}/render", json={"mode": "beep"})
    assert started.status_code == 202
    assert started.json() == {"id": str(job.id), "status": "rendering", "mode": "beep"}
    db.expire_all()
    saved = db.get(Job, job.id)
    assert saved is not None and saved.status == JobStatus.RENDERING
    assert saved.render_mode == "beep"
    queue.send_task.assert_called_once_with(
        "muteai.render_job", args=[str(job.id)], task_id=f"render-{job.id}"
    )
    assert (
        client.post(f"/jobs/{job.id}/render", json={"mode": "mute"}).status_code == 409
    )


def test_download_requires_done_and_returns_one_hour_url(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
) -> None:
    client, user_id, s3, _, db = api
    job = review_job(db, user_id)
    assert client.get(f"/jobs/{job.id}/download").status_code == 409

    job.status = JobStatus.DONE
    key = f"jobs/{job.id}/output.mp4"
    db.add(File(job_id=job.id, kind="output", storage_path=key, size_bytes=50))
    db.commit()
    s3.generate_presigned_url.return_value = (
        "https://bucket.example/output?signature=example"
    )

    response = client.get(f"/jobs/{job.id}/download")

    assert response.status_code == 200
    assert response.json() == {
        "url": "https://bucket.example/output?signature=example",
        "expires_in": 3600,
    }
    s3.generate_presigned_url.assert_called_once_with(
        "get_object", Params={"Bucket": "test-videos", "Key": key}, ExpiresIn=3600
    )


def test_review_is_rejected_before_detection(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
) -> None:
    client, user_id, _, _, _ = api
    job_id = client.post("/jobs", json=request_body(user_id)).json()["id"]

    response = client.patch(f"/jobs/{job_id}/intervals", json={"intervals": []})

    assert response.status_code == 409


def test_render_queue_failure_keeps_job_reviewed(
    api: tuple[TestClient, uuid.UUID, MagicMock, MagicMock, Session],
) -> None:
    client, user_id, _, queue, db = api
    job = review_job(db, user_id)
    client.patch(f"/jobs/{job.id}/intervals", json={"intervals": []})
    queue.send_task.side_effect = ConnectionError("Redis unavailable")

    response = client.post(f"/jobs/{job.id}/render", json={"mode": "mute"})

    assert response.status_code == 503
    db.expire_all()
    saved = db.get(Job, job.id)
    assert saved is not None and saved.status == JobStatus.AWAITING_REVIEW
    assert saved.reviewed_at is not None
    assert saved.render_mode is None
