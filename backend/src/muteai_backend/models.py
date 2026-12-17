"""Persistent users, processing jobs, detections, and file references."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base for the MuteAI database schema."""


class JobStatus(str, enum.Enum):
    QUEUED = "queued"
    TRANSCRIBING = "transcribing"
    DETECTING = "detecting"
    AWAITING_REVIEW = "awaiting_review"
    RENDERING = "rendering"
    DONE = "done"
    FAILED = "failed"


_NEXT_STATES: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.QUEUED: frozenset({JobStatus.TRANSCRIBING, JobStatus.FAILED}),
    JobStatus.TRANSCRIBING: frozenset({JobStatus.DETECTING, JobStatus.FAILED}),
    JobStatus.DETECTING: frozenset({JobStatus.AWAITING_REVIEW, JobStatus.FAILED}),
    JobStatus.AWAITING_REVIEW: frozenset({JobStatus.RENDERING, JobStatus.FAILED}),
    JobStatus.RENDERING: frozenset({JobStatus.DONE, JobStatus.FAILED}),
    JobStatus.DONE: frozenset(),
    JobStatus.FAILED: frozenset(),
}


class InvalidJobTransition(ValueError):
    """The requested job status does not follow the processing workflow."""


def _status_type() -> Enum:
    return Enum(
        JobStatus,
        name="job_status",
        values_callable=lambda values: [status.value for status in values],
        create_constraint=True,
        validate_strings=True,
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    jobs: Mapped[list[Job]] = relationship(back_populates="user")


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            "status <> 'failed' OR "
            "(error_message IS NOT NULL AND length(trim(error_message)) > 0)",
            name="ck_jobs_failure_message",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    prompt: Mapped[str] = mapped_column(Text)
    status: Mapped[JobStatus] = mapped_column(
        _status_type(), default=JobStatus.QUEUED, server_default=JobStatus.QUEUED.value
    )
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    enqueued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    transcript: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    render_mode: Mapped[str | None] = mapped_column(String(8))

    user: Mapped[User] = relationship(back_populates="jobs")
    intervals: Mapped[list[DetectedInterval]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )
    files: Mapped[list[File]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("status", JobStatus.QUEUED)
        super().__init__(**kwargs)

    def transition_to(
        self, status: JobStatus, *, error_message: str | None = None
    ) -> None:
        """Advance the job; a failed status requires a useful error message."""
        if status not in _NEXT_STATES[self.status]:
            raise InvalidJobTransition(
                f"Cannot move job from {self.status} to {status}"
            )
        if status == JobStatus.FAILED:
            if error_message is None or not error_message.strip():
                raise ValueError("Failed jobs require an error message")
            self.error_message = error_message.strip()
        elif error_message is not None:
            raise ValueError("Only failed jobs may have an error message")
        self.status = status


class DetectedInterval(Base):
    __tablename__ = "detected_intervals"
    __table_args__ = (
        CheckConstraint(
            "start_seconds >= 0 AND end_seconds > start_seconds",
            name="ck_detected_intervals_time_range",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), index=True
    )
    start_seconds: Mapped[float] = mapped_column(Float)
    end_seconds: Mapped[float] = mapped_column(Float)
    matched_text: Mapped[str | None] = mapped_column(Text)

    job: Mapped[Job] = relationship(back_populates="intervals")


class File(Base):
    __tablename__ = "files"
    __table_args__ = (
        CheckConstraint("size_bytes >= 0", name="ck_files_nonnegative_size"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(32))
    storage_path: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    job: Mapped[Job] = relationship(back_populates="files")
