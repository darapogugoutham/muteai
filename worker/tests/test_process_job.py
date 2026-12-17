"""Celery processing through review, with external media services mocked."""

import json
import logging
import sys
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from muteai_backend.models import Base, DetectedInterval, File, Job, JobStatus, User
from muteai_worker.targets import Interval
from muteai_worker.tasks import process_job, render_job
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


@pytest.fixture
def setup_job(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[uuid.UUID, Engine, MagicMock, list[Path]]]:
    import muteai_worker.tasks as tasks

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    job_id = uuid.uuid4()
    with Session(engine) as db:
        user = User(email="worker@example.com")
        db.add(user)
        db.flush()
        db.add(
            Job(
                id=job_id,
                user_id=user.id,
                prompt="mute bad words",
                enqueued_at=datetime.now(timezone.utc),
            )
        )
        db.add(
            File(
                job_id=job_id,
                kind="input",
                storage_path=f"jobs/{job_id}/input.mp4",
                size_bytes=5,
            )
        )
        db.commit()

    s3 = MagicMock()
    downloaded: list[Path] = []

    def download(_bucket: str, _key: str, filename: str) -> None:
        path = Path(filename)
        path.write_bytes(b"video")
        downloaded.append(path)

    s3.download_file.side_effect = download
    monkeypatch.setenv("MUTEAI_S3_BUCKET", "test-videos")
    monkeypatch.setattr(tasks, "_engine", lambda: engine)
    monkeypatch.setattr(tasks, "_s3_client", lambda: s3)

    def extract(video: Path) -> Path:
        assert video.exists()
        with Session(engine) as db:
            job = db.get(Job, job_id)
            assert job is not None and job.status == JobStatus.TRANSCRIBING
        wav = video.with_suffix(".wav")
        wav.write_bytes(b"wave")
        downloaded.append(wav)
        return wav

    monkeypatch.setattr(tasks, "extract_audio", extract)
    yield job_id, engine, s3, downloaded
    engine.dispose()


def whisperx_words(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    whisperx = MagicMock()
    whisperx.load_audio.return_value = [0.0] * 16_000
    whisperx.load_model.return_value.transcribe.return_value = {
        "segments": [{"text": "Hello damn"}],
        "language": "en",
    }
    whisperx.load_align_model.return_value = (object(), {"language": "en"})
    whisperx.align.return_value = {
        "word_segments": [
            {"word": "Hello", "start": 0.1, "end": 0.3},
            {"word": "damn", "start": 0.5, "end": 0.7},
        ]
    }
    monkeypatch.setitem(sys.modules, "whisperx", whisperx)
    return whisperx


def test_celery_registers_the_queued_task_name() -> None:
    from muteai_worker.celery_app import app

    app.loader.import_default_modules()
    assert "muteai.process_job" in app.tasks
    assert "muteai.render_job" in app.tasks


def test_process_job_saves_deterministic_intervals_and_cleans_files(
    setup_job: tuple[uuid.UUID, Engine, MagicMock, list[Path]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import muteai_worker.matching as matching

    job_id, engine, s3, paths = setup_job
    whisperx_words(monkeypatch)
    monkeypatch.setattr(
        matching,
        "interpret_prompt",
        lambda *_args: pytest.fail("profanity must not use the LLM"),
    )
    caplog.set_level(logging.INFO, logger="muteai_worker.tasks")

    process_job(str(job_id))

    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job is not None and job.status == JobStatus.AWAITING_REVIEW
        assert job.transcript is not None
        assert [word["text"] for word in job.transcript] == ["Hello", "damn"]
        intervals = db.scalars(
            select(DetectedInterval).where(DetectedInterval.job_id == job_id)
        ).all()
        assert [(item.start_seconds, item.end_seconds) for item in intervals] == [
            (0.4, 0.7)
        ]
        assert intervals[0].matched_text == "damn"
    s3.download_file.assert_called_once()
    assert paths and all(not path.exists() for path in paths)
    records = [r for r in caplog.records if r.name == "muteai_worker.tasks"]
    assert records
    assert all(
        json.loads(record.message)["job_id"] == str(job_id) for record in records
    )


def test_process_job_uses_llm_for_semantic_prompt(
    setup_job: tuple[uuid.UUID, Engine, MagicMock, list[Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import muteai_worker.matching as matching

    job_id, engine, _, paths = setup_job
    whisperx_words(monkeypatch)
    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job is not None
        job.prompt = "mute phone numbers and email addresses"
        db.commit()

    def llm_match(*_args: object) -> list[Interval]:
        with Session(engine) as db:
            job = db.get(Job, job_id)
            assert job is not None and job.status == JobStatus.DETECTING
        return [Interval(0.5, 0.7)]

    llm = MagicMock(side_effect=llm_match)
    monkeypatch.setattr(matching, "interpret_prompt", llm)

    process_job(str(job_id))

    assert llm.call_count == 1
    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job is not None and job.status == JobStatus.AWAITING_REVIEW
        assert db.query(DetectedInterval).filter_by(job_id=job_id).count() == 1
    assert paths and all(not path.exists() for path in paths)


def test_model_failure_sets_failed_and_cleans_files(
    setup_job: tuple[uuid.UUID, Engine, MagicMock, list[Path]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    job_id, engine, _, paths = setup_job
    whisperx = whisperx_words(monkeypatch)
    whisperx.load_model.side_effect = RuntimeError("model crashed")
    caplog.set_level(logging.INFO, logger="muteai_worker.tasks")

    with pytest.raises(RuntimeError, match="model crashed"):
        process_job(str(job_id))

    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job is not None and job.status == JobStatus.FAILED
        assert job.error_message is not None and "model crashed" in job.error_message
    assert paths and all(not path.exists() for path in paths)
    records = [r for r in caplog.records if r.name == "muteai_worker.tasks"]
    assert records and all(
        json.loads(record.message)["job_id"] == str(job_id) for record in records
    )
    assert json.loads(records[-1].message)["event"] == "failed"


def test_ffmpeg_failure_sets_failed_and_cleans_download(
    setup_job: tuple[uuid.UUID, Engine, MagicMock, list[Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import muteai_worker.tasks as tasks

    job_id, engine, _, paths = setup_job
    monkeypatch.setattr(
        tasks, "extract_audio", MagicMock(side_effect=RuntimeError("FFmpeg failed"))
    )

    with pytest.raises(RuntimeError, match="FFmpeg failed"):
        process_job(str(job_id))

    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job is not None and job.status == JobStatus.FAILED
        assert job.error_message is not None and "FFmpeg failed" in job.error_message
    assert paths and all(not path.exists() for path in paths)


def test_llm_failure_sets_failed_and_cleans_files(
    setup_job: tuple[uuid.UUID, Engine, MagicMock, list[Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import muteai_worker.matching as matching

    job_id, engine, _, paths = setup_job
    whisperx_words(monkeypatch)
    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job is not None
        job.prompt = "mute phone numbers and email addresses"
        db.commit()
    monkeypatch.setattr(
        matching, "interpret_prompt", MagicMock(side_effect=RuntimeError("LLM failed"))
    )

    with pytest.raises(RuntimeError, match="LLM failed"):
        process_job(str(job_id))

    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job is not None and job.status == JobStatus.FAILED
        assert job.error_message is not None and "LLM failed" in job.error_message
        assert db.query(DetectedInterval).filter_by(job_id=job_id).count() == 0
    assert paths and all(not path.exists() for path in paths)


def test_render_job_uploads_output_and_marks_done(
    setup_job: tuple[uuid.UUID, Engine, MagicMock, list[Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import muteai_worker.tasks as tasks

    job_id, engine, s3, paths = setup_job
    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job is not None
        job.status = JobStatus.RENDERING
        job.render_mode = "beep"
        db.add(DetectedInterval(job_id=job_id, start_seconds=0.4, end_seconds=0.7))
        db.commit()

    def fake_render(video: Path, intervals: list[Interval], mode: str) -> Path:
        assert mode == "beep"
        assert intervals == [Interval(0.4, 0.7)]
        with Session(engine) as db:
            job = db.get(Job, job_id)
            assert job is not None and job.status == JobStatus.RENDERING
        output = video.with_name("rendered.mp4")
        output.write_bytes(b"rendered video")
        paths.append(output)
        return output

    monkeypatch.setattr(tasks, "render", fake_render)

    render_job(str(job_id))

    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job is not None and job.status == JobStatus.DONE
        output_file = db.query(File).filter_by(job_id=job_id, kind="output").one()
        assert output_file.storage_path == f"jobs/{job_id}/output.mp4"
        assert output_file.size_bytes == len(b"rendered video")
    s3.upload_file.assert_called_once()
    assert s3.upload_file.call_args.args[1:] == (
        "test-videos",
        f"jobs/{job_id}/output.mp4",
    )
    assert paths and all(not path.exists() for path in paths)


def test_render_failure_marks_failed_and_cleans_files(
    setup_job: tuple[uuid.UUID, Engine, MagicMock, list[Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import muteai_worker.tasks as tasks

    job_id, engine, _, paths = setup_job
    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job is not None
        job.status = JobStatus.RENDERING
        job.render_mode = "mute"
        db.commit()
    monkeypatch.setattr(
        tasks, "render", MagicMock(side_effect=RuntimeError("FFmpeg render failed"))
    )

    with pytest.raises(RuntimeError, match="FFmpeg render failed"):
        render_job(str(job_id))

    with Session(engine) as db:
        job = db.get(Job, job_id)
        assert job is not None and job.status == JobStatus.FAILED
        assert (
            job.error_message is not None
            and "FFmpeg render failed" in job.error_message
        )
        assert db.query(File).filter_by(job_id=job_id, kind="output").count() == 0
    assert paths and all(not path.exists() for path in paths)
