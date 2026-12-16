"""Fast mocked tests and an opt-in real WhisperX check."""

import sys
import wave
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from muteai_worker.transcription import Word, transcribe

SPEECH_CLIP = Path(__file__).parent / "fixtures" / "known_speech.wav"


def clip_duration() -> float:
    with wave.open(str(SPEECH_CLIP), "rb") as clip:
        return clip.getnframes() / clip.getframerate()


@pytest.fixture
def whisperx_mock(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    whisperx = MagicMock()
    whisperx.load_audio.return_value = [0.0] * round(clip_duration() * 16_000)
    whisperx.load_model.return_value.transcribe.return_value = {
        "segments": [{"text": "Hello world. This is a test."}],
        "language": "en",
    }
    whisperx.load_align_model.return_value = (object(), {"language": "en"})
    whisperx.align.return_value = {
        "word_segments": [
            {"word": "Hello", "start": 0.1, "end": 0.5, "score": 0.95},
            {"word": "world.", "start": 0.55, "end": 0.9, "score": 0.92},
            {"word": "This", "start": 1.0, "end": 1.2, "score": 0.91},
            {"word": "is", "start": 1.25, "end": 1.4, "score": 0.9},
            {"word": "a", "start": 1.45, "end": 1.5, "score": 0.89},
            {"word": "test.", "start": 1.55, "end": 2.0, "score": 0.88},
        ]
    }
    monkeypatch.setitem(sys.modules, "whisperx", whisperx)
    return whisperx


def test_transcribe_returns_aligned_words(whisperx_mock: MagicMock) -> None:
    words = transcribe(SPEECH_CLIP)

    assert all(isinstance(word, Word) for word in words)
    assert [word.text for word in words] == [
        "Hello",
        "world.",
        "This",
        "is",
        "a",
        "test.",
    ]
    assert all(0 <= word.start < word.end <= clip_duration() for word in words)
    assert words[0].confidence == pytest.approx(0.95)
    whisperx_mock.load_model.assert_called_once_with(
        "small", "cpu", compute_type="int8"
    )
    whisperx_mock.load_align_model.assert_called_once_with(
        language_code="en", device="cpu"
    )
    whisperx_mock.align.assert_called_once()


def test_model_size_can_be_set_with_env(
    monkeypatch: pytest.MonkeyPatch, whisperx_mock: MagicMock
) -> None:
    monkeypatch.setenv("WHISPERX_MODEL_SIZE", "tiny")

    transcribe(SPEECH_CLIP)

    whisperx_mock.load_model.assert_called_once_with("tiny", "cpu", compute_type="int8")


@pytest.mark.integration
def test_real_model_recognizes_speech() -> None:
    pytest.importorskip("whisperx")

    words = transcribe(SPEECH_CLIP)

    assert {"hello", "world"} <= {word.text.lower().strip(".,!") for word in words}
    assert all(0 <= word.start < word.end <= clip_duration() for word in words)
