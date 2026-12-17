"""Download and analyze uploaded videos until the review step."""

import json
import logging
import os
import uuid
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import boto3
from muteai_backend.models import DetectedInterval, File, Job, JobStatus
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from muteai_worker.audio import extract_audio
from muteai_worker.celery_app import app
from muteai_worker.matching import match_prompt
from muteai_worker.transcription import transcribe

_logger = logging.getLogger(__name__)


@lru_cache
def _engine() -> Engine:
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is required")
    return create_engine(url, pool_pre_ping=True)


def _s3_client() -> Any:
    return boto3.client("s3")


def _log_event(job_id: str, event: str, **details: Any) -> None:
    message = json.dumps({"job_id": job_id, "event": event, **details}, sort_keys=True)
    if event == "failed":
        _logger.error(message)
    else:
        _logger.info(message)


@app.task(name="muteai.process_job")
def process_job(job_id: str) -> None:
    """Analyze an S3 input and persist intervals for human review."""
    parsed_id = uuid.UUID(job_id)
    with Session(_engine()) as db:
        job = db.get(Job, parsed_id, with_for_update=True)
        if job is None:
            _log_event(job_id, "failed", error="Job not found")
            raise ValueError(f"Job not found: {job_id}")
        if job.status != JobStatus.QUEUED or job.enqueued_at is None:
            _log_event(job_id, "skipped", status=job.status.value)
            return

        job.transition_to(JobStatus.TRANSCRIBING)
        db.commit()
        _log_event(job_id, "transcribing")

        try:
            input_file = db.scalar(
                select(File).where(File.job_id == parsed_id, File.kind == "input")
            )
            if input_file is None:
                raise ValueError("Job has no input file")
            bucket = os.getenv("MUTEAI_S3_BUCKET")
            if not bucket:
                raise ValueError("MUTEAI_S3_BUCKET is required")

            with TemporaryDirectory(prefix=f"muteai-{job_id}-") as temporary:
                video = Path(temporary) / f"input{Path(input_file.storage_path).suffix}"
                _log_event(job_id, "downloading")
                _s3_client().download_file(bucket, input_file.storage_path, str(video))
                if video.stat().st_size != input_file.size_bytes:
                    raise ValueError("Downloaded file size does not match the upload")
                wav = extract_audio(video)
                _log_event(job_id, "audio_extracted")
                words = transcribe(wav)
                _log_event(job_id, "transcribed", word_count=len(words))

                job.transition_to(JobStatus.DETECTING)
                db.commit()
                _log_event(job_id, "detecting", word_count=len(words))
                intervals = match_prompt(job.prompt, words)

                for interval in intervals:
                    db.add(
                        DetectedInterval(
                            job_id=parsed_id,
                            start_seconds=interval.start,
                            end_seconds=interval.end,
                            matched_text=" ".join(
                                word.text
                                for word in words
                                if word.start < interval.end
                                and interval.start < word.end
                            ),
                        )
                    )
                job.transition_to(JobStatus.AWAITING_REVIEW)
                db.commit()
                _log_event(job_id, "awaiting_review", interval_count=len(intervals))
        except Exception as exc:
            db.rollback()
            job = db.get(Job, parsed_id)
            if job is not None and job.status in {
                JobStatus.QUEUED,
                JobStatus.TRANSCRIBING,
                JobStatus.DETECTING,
            }:
                error = f"{type(exc).__name__}: {exc}"[:2000]
                job.transition_to(JobStatus.FAILED, error_message=error)
                db.commit()
            _log_event(job_id, "failed", error=f"{type(exc).__name__}: {exc}")
            raise
