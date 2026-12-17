"""Create direct S3 uploads and enqueue completed uploads for processing."""

import os
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from celery import Celery
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from muteai_backend.models import File, Job, JobStatus, User

MAX_UPLOAD_BYTES = 500 * 1024 * 1024
UPLOAD_EXPIRES_SECONDS = 900
MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
}

router = APIRouter(prefix="/jobs", tags=["jobs"])


class CreateJobRequest(BaseModel):
    user_id: uuid.UUID
    filename: str
    content_type: str
    size_bytes: int = Field(gt=0, le=MAX_UPLOAD_BYTES)
    prompt: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_video_type(self) -> "CreateJobRequest":
        if not self.filename or "/" in self.filename or "\\" in self.filename:
            raise ValueError("filename must be a single file name")
        expected = MEDIA_TYPES.get(Path(self.filename).suffix.lower())
        if expected is None or self.content_type != expected:
            raise ValueError(
                "Use an MP4, MOV, MKV, or WebM with its matching media type"
            )
        return self


class PresignedUpload(BaseModel):
    method: str = "POST"
    url: str
    fields: dict[str, str]
    expires_in: int = UPLOAD_EXPIRES_SECONDS


class CreateJobResponse(BaseModel):
    id: uuid.UUID
    status: JobStatus
    upload: PresignedUpload


class StartJobResponse(BaseModel):
    id: uuid.UUID
    status: JobStatus


@lru_cache
def _engine() -> Engine:
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is required")
    return create_engine(url, pool_pre_ping=True)


def get_session() -> Iterator[Session]:
    with Session(_engine()) as session:
        yield session


def get_s3_client() -> Any:
    return boto3.client("s3")


@lru_cache
def get_queue() -> Celery:
    broker = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
    return Celery("muteai_api", broker=broker)


def _bucket() -> str:
    bucket = os.getenv("MUTEAI_S3_BUCKET")
    if not bucket:
        raise HTTPException(503, "MUTEAI_S3_BUCKET is not configured")
    return bucket


@router.post("", response_model=CreateJobResponse, status_code=201)
def create_job(
    request: CreateJobRequest,
    db: Session = Depends(get_session),
    s3: Any = Depends(get_s3_client),
) -> CreateJobResponse:
    bucket = _bucket()
    if db.get(User, request.user_id) is None:
        raise HTTPException(404, "User not found")

    job = Job(id=uuid.uuid4(), user_id=request.user_id, prompt=request.prompt)
    key = f"jobs/{job.id}/input{Path(request.filename).suffix.lower()}"
    try:
        signed = s3.generate_presigned_post(
            Bucket=bucket,
            Key=key,
            Fields={"Content-Type": request.content_type},
            Conditions=[
                {"Content-Type": request.content_type},
                ["content-length-range", 1, MAX_UPLOAD_BYTES],
            ],
            ExpiresIn=UPLOAD_EXPIRES_SECONDS,
        )
    except (BotoCoreError, ClientError) as exc:
        raise HTTPException(502, "Could not create S3 upload form") from exc

    db.add(job)
    db.add(
        File(
            job=job,
            kind="input",
            storage_path=key,
            size_bytes=request.size_bytes,
        )
    )
    db.commit()
    return CreateJobResponse(
        id=job.id,
        status=job.status,
        upload=PresignedUpload(url=signed["url"], fields=signed["fields"]),
    )


@router.post("/{job_id}/start", response_model=StartJobResponse, status_code=202)
def start_job(
    job_id: uuid.UUID,
    db: Session = Depends(get_session),
    s3: Any = Depends(get_s3_client),
    queue: Any = Depends(get_queue),
) -> StartJobResponse:
    bucket = _bucket()
    job = db.get(Job, job_id, with_for_update=True)
    if job is None:
        raise HTTPException(404, "Job not found")
    if job.status != JobStatus.QUEUED or job.enqueued_at is not None:
        raise HTTPException(409, "Job has already started")
    input_file = db.scalar(
        select(File).where(File.job_id == job_id, File.kind == "input")
    )
    if input_file is None:
        raise HTTPException(409, "Job has no input file")

    try:
        uploaded = s3.head_object(Bucket=bucket, Key=input_file.storage_path)
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code in {"404", "NoSuchKey", "NotFound"}:
            raise HTTPException(409, "Upload has not completed") from exc
        raise HTTPException(502, "Could not verify S3 upload") from exc
    except BotoCoreError as exc:
        raise HTTPException(502, "Could not verify S3 upload") from exc

    expected_type = MEDIA_TYPES[Path(input_file.storage_path).suffix]
    actual_size = uploaded.get("ContentLength")
    if (
        not isinstance(actual_size, int)
        or actual_size != input_file.size_bytes
        or not 0 < actual_size <= MAX_UPLOAD_BYTES
        or uploaded.get("ContentType") != expected_type
    ):
        raise HTTPException(409, "Uploaded file size or media type does not match")

    job.enqueued_at = datetime.now(timezone.utc)
    try:
        db.flush()
        queue.send_task("muteai.process_job", args=[str(job_id)], task_id=str(job_id))
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(503, "Could not enqueue job") from exc
    return StartJobResponse(id=job.id, status=job.status)
