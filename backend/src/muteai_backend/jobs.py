"""Create direct S3 uploads and enqueue completed uploads for processing."""

import os
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from celery import Celery
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from muteai_backend.auth import get_current_user
from muteai_backend.database import get_session
from muteai_backend.models import DetectedInterval, File, Job, JobStatus, User
from muteai_backend.rate_limit import JobCreationLimiter, get_rate_limiter

MAX_UPLOAD_BYTES = 500 * 1024 * 1024
UPLOAD_EXPIRES_SECONDS = 900
DOWNLOAD_EXPIRES_SECONDS = 3600
MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
}

router = APIRouter(prefix="/jobs", tags=["jobs"])


class CreateJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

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


class TranscriptWord(BaseModel):
    text: str
    start: float
    end: float
    confidence: float | None


class IntervalView(BaseModel):
    id: uuid.UUID
    start: float
    end: float
    matched_text: str | None


class JobDetail(BaseModel):
    id: uuid.UUID
    status: JobStatus
    error_message: str | None
    transcript: list[TranscriptWord]
    intervals: list[IntervalView]
    render_mode: str | None


class ReviewInterval(BaseModel):
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_order(self) -> "ReviewInterval":
        if self.end <= self.start:
            raise ValueError("Interval end must be after start")
        return self


class ReviewIntervalsRequest(BaseModel):
    intervals: list[ReviewInterval] = Field(max_length=10_000)


class RenderRequest(BaseModel):
    mode: Literal["mute", "beep"]


class RenderResponse(BaseModel):
    id: uuid.UUID
    status: JobStatus
    mode: Literal["mute", "beep"]


class DownloadResponse(BaseModel):
    url: str
    expires_in: int = DOWNLOAD_EXPIRES_SECONDS


def get_s3_client() -> Any:
    return boto3.client("s3", config=Config(signature_version="s3v4"))


@lru_cache
def get_queue() -> Celery:
    broker = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
    return Celery("muteai_api", broker=broker)


def _bucket() -> str:
    bucket = os.getenv("MUTEAI_S3_BUCKET")
    if not bucket:
        raise HTTPException(503, "MUTEAI_S3_BUCKET is not configured")
    return bucket


def _owned_job(
    db: Session, job_id: uuid.UUID, user: User, *, lock: bool = False
) -> Job:
    job = db.get(Job, job_id, with_for_update=lock)
    if job is None or job.user_id != user.id:
        raise HTTPException(404, "Job not found")
    return job


def _job_detail(db: Session, job: Job) -> JobDetail:
    intervals = db.scalars(
        select(DetectedInterval)
        .where(DetectedInterval.job_id == job.id)
        .order_by(DetectedInterval.start_seconds, DetectedInterval.id)
    ).all()
    return JobDetail(
        id=job.id,
        status=job.status,
        error_message=job.error_message,
        transcript=[
            TranscriptWord.model_validate(word) for word in job.transcript or []
        ],
        intervals=[
            IntervalView(
                id=item.id,
                start=item.start_seconds,
                end=item.end_seconds,
                matched_text=item.matched_text,
            )
            for item in intervals
        ],
        render_mode=job.render_mode,
    )


@router.post("", response_model=CreateJobResponse, status_code=201)
def create_job(
    request: CreateJobRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_session),
    s3: Any = Depends(get_s3_client),
    limiter: JobCreationLimiter = Depends(get_rate_limiter),
) -> CreateJobResponse:
    bucket = _bucket()
    limiter.check(user.id)

    job = Job(id=uuid.uuid4(), user_id=user.id, prompt=request.prompt)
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
    user: User = Depends(get_current_user),
    db: Session = Depends(get_session),
    s3: Any = Depends(get_s3_client),
    queue: Any = Depends(get_queue),
) -> StartJobResponse:
    job = _owned_job(db, job_id, user, lock=True)
    bucket = _bucket()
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


@router.get("/{job_id}", response_model=JobDetail)
def get_job(
    job_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_session),
) -> JobDetail:
    job = _owned_job(db, job_id, user)
    return _job_detail(db, job)


@router.patch("/{job_id}/intervals", response_model=JobDetail)
def review_intervals(
    job_id: uuid.UUID,
    request: ReviewIntervalsRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_session),
) -> JobDetail:
    job = _owned_job(db, job_id, user, lock=True)
    if job.status != JobStatus.AWAITING_REVIEW:
        raise HTTPException(409, "Job is not awaiting review")

    db.execute(delete(DetectedInterval).where(DetectedInterval.job_id == job_id))
    words = job.transcript or []
    for interval in request.intervals:
        matched_text = " ".join(
            str(word["text"])
            for word in words
            if float(word["start"]) < interval.end
            and interval.start < float(word["end"])
        )
        db.add(
            DetectedInterval(
                job_id=job_id,
                start_seconds=interval.start,
                end_seconds=interval.end,
                matched_text=matched_text or None,
            )
        )
    job.reviewed_at = datetime.now(timezone.utc)
    db.commit()
    return _job_detail(db, job)


@router.post("/{job_id}/render", response_model=RenderResponse, status_code=202)
def start_render(
    job_id: uuid.UUID,
    request: RenderRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_session),
    queue: Any = Depends(get_queue),
) -> RenderResponse:
    job = _owned_job(db, job_id, user, lock=True)
    if job.status != JobStatus.AWAITING_REVIEW or job.reviewed_at is None:
        raise HTTPException(409, "Review must be confirmed before rendering")

    job.render_mode = request.mode
    job.transition_to(JobStatus.RENDERING)
    try:
        db.flush()
        queue.send_task(
            "muteai.render_job", args=[str(job_id)], task_id=f"render-{job_id}"
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(503, "Could not enqueue render") from exc
    return RenderResponse(id=job.id, status=job.status, mode=request.mode)


@router.get("/{job_id}/download", response_model=DownloadResponse)
def download_job(
    job_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_session),
    s3: Any = Depends(get_s3_client),
) -> DownloadResponse:
    job = _owned_job(db, job_id, user)
    if job.status != JobStatus.DONE:
        raise HTTPException(409, "Job is not finished")
    output = db.scalar(select(File).where(File.job_id == job_id, File.kind == "output"))
    if output is None:
        raise HTTPException(409, "Rendered file is not available")
    try:
        url = s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": _bucket(), "Key": output.storage_path},
            ExpiresIn=DOWNLOAD_EXPIRES_SECONDS,
        )
    except (BotoCoreError, ClientError) as exc:
        raise HTTPException(502, "Could not create download URL") from exc
    return DownloadResponse(url=url)
