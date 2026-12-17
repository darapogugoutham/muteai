"""Job state rules and database constraints."""

import pytest
from muteai_backend.models import (
    Base,
    InvalidJobTransition,
    Job,
    JobStatus,
    User,
)
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


def make_job(session: Session) -> Job:
    user = User(email="person@example.com")
    job = Job(user=user, prompt="mute bad words")
    session.add(job)
    session.commit()
    return job


def test_new_job_starts_queued_before_first_save() -> None:
    job = Job(user=User(email="new@example.com"), prompt="mute bad words")

    assert job.status == JobStatus.QUEUED
    job.transition_to(JobStatus.TRANSCRIBING)
    assert job.status == JobStatus.TRANSCRIBING


def test_job_progresses_through_review_to_done(session: Session) -> None:
    job = make_job(session)
    assert job.status == JobStatus.QUEUED

    for next_status in (
        JobStatus.TRANSCRIBING,
        JobStatus.DETECTING,
        JobStatus.AWAITING_REVIEW,
        JobStatus.RENDERING,
        JobStatus.DONE,
    ):
        job.transition_to(next_status)
        session.commit()
        session.refresh(job)
        assert job.status == next_status


@pytest.mark.parametrize(
    ("from_status", "to_status"),
    [
        (JobStatus.QUEUED, JobStatus.RENDERING),
        (JobStatus.TRANSCRIBING, JobStatus.DONE),
        (JobStatus.AWAITING_REVIEW, JobStatus.DETECTING),
        (JobStatus.DONE, JobStatus.RENDERING),
        (JobStatus.FAILED, JobStatus.QUEUED),
    ],
)
def test_invalid_transition_raises_without_changing_status(
    session: Session, from_status: JobStatus, to_status: JobStatus
) -> None:
    job = make_job(session)
    job.status = from_status
    if from_status == JobStatus.FAILED:
        job.error_message = "Failed earlier"
    session.commit()

    with pytest.raises(InvalidJobTransition):
        job.transition_to(to_status)

    assert job.status == from_status


def test_failed_job_requires_and_persists_error_message(session: Session) -> None:
    job = make_job(session)
    job.transition_to(JobStatus.TRANSCRIBING)

    with pytest.raises(ValueError, match="error message"):
        job.transition_to(JobStatus.FAILED)
    assert job.status == JobStatus.TRANSCRIBING

    job.transition_to(JobStatus.FAILED, error_message="FFmpeg could not read audio")
    session.commit()
    session.expire_all()
    saved = session.get(Job, job.id)
    assert saved is not None
    assert saved.status == JobStatus.FAILED
    assert saved.error_message == "FFmpeg could not read audio"


def test_database_rejects_failed_status_without_message(session: Session) -> None:
    job = make_job(session)
    with pytest.raises(IntegrityError):
        session.execute(
            text("UPDATE jobs SET status = 'failed' WHERE id = :id"), {"id": job.id.hex}
        )
        session.commit()
