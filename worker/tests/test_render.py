"""End-to-end FFmpeg checks for rendered video audio."""

import json
import math
import re
import subprocess
from array import array
from pathlib import Path

import pytest
from muteai_worker.render import render
from muteai_worker.targets import Interval


@pytest.fixture
def video(tmp_path: Path) -> Path:
    path = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=32x32:r=10:d=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=3",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            "-shortest",
            "-y",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def duration(path: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(json.loads(result.stdout)["format"]["duration"])


def mean_volume(path: Path, start: float, length: float) -> float:
    result = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-af",
            f"atrim=start={start}:duration={length},volumedetect",
            "-f",
            "null",
            "-",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    match = re.search(r"mean_volume: (-?inf|-?\d+(?:\.\d+)?) dB", result.stderr)
    assert match is not None
    return float(match.group(1))


def zero_crossing_rate(path: Path, start: float, length: float) -> float:
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-af",
            f"atrim=start={start}:duration={length}",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
    )
    samples = array("h")
    samples.frombytes(result.stdout)
    crossings = sum(
        (left < 0 <= right) or (right < 0 <= left)
        for left, right in zip(samples, samples[1:])
    )
    return crossings / (len(samples) / 16000)


def test_mute_silences_only_the_interval(video: Path) -> None:
    output = render(video, [Interval(1.0, 2.0)], mode="mute")

    assert output.exists() and output != video
    assert mean_volume(output, 1.2, 0.6) < -50
    for start in (0.2, 2.3):
        assert math.isclose(
            mean_volume(output, start, 0.4),
            mean_volume(video, start, 0.4),
            abs_tol=1.0,
        )
    assert abs(duration(output) - duration(video)) < 0.1


def test_beep_replaces_interval_with_1khz_tone(video: Path) -> None:
    output = render(video, [Interval(1.0, 2.0)], mode="beep")

    assert mean_volume(output, 1.2, 0.6) > -40
    assert 1800 < zero_crossing_rate(output, 1.2, 0.6) < 2200
    assert math.isclose(
        mean_volume(output, 0.2, 0.4), mean_volume(video, 0.2, 0.4), abs_tol=1.0
    )
    assert abs(duration(output) - duration(video)) < 0.1


@pytest.mark.parametrize("mode", ["mute", "beep"])
def test_empty_intervals_returns_identical_copy(video: Path, mode: str) -> None:
    output = render(video, [], mode=mode)

    assert output.exists() and output != video
    assert output.read_bytes() == video.read_bytes()
    assert abs(duration(output) - duration(video)) < 0.1
