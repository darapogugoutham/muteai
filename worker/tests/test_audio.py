"""End-to-end checks against small synthetic MP4 inputs."""

import subprocess
import wave
from pathlib import Path

import pytest
from muteai_worker.audio import NoAudioTrackError, extract_audio


def make_video(path: Path, *, with_audio: bool) -> Path:
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=16x16:r=10:d=1",
    ]
    if with_audio:
        command += ["-f", "lavfi", "-i", "sine=frequency=440:duration=1"]
    command += ["-c:v", "mpeg4"]
    if with_audio:
        command += ["-c:a", "aac"]
    command += ["-y", str(path)]
    subprocess.run(command, check=True, capture_output=True, text=True)
    return path


def test_extract_audio_returns_16khz_mono_wav(tmp_path: Path) -> None:
    video = make_video(tmp_path / "with-audio.mp4", with_audio=True)

    wav_path = extract_audio(video)

    assert wav_path.exists()
    assert wav_path.suffix == ".wav"
    with wave.open(str(wav_path), "rb") as wav:
        assert wav.getframerate() == 16_000
        assert wav.getnchannels() == 1
        assert wav.getnframes() / wav.getframerate() > 0


def test_extract_audio_rejects_video_without_audio(tmp_path: Path) -> None:
    video = make_video(tmp_path / "silent.mp4", with_audio=False)

    with pytest.raises(NoAudioTrackError):
        extract_audio(video)

    assert not list(tmp_path.glob("*.wav"))


def test_extract_audio_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        extract_audio(tmp_path / "missing.mp4")
