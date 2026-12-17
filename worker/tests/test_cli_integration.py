"""Exercise the CLI's real media pipeline on the committed speech fixture."""

import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from muteai.__main__ import main

SPEECH_CLIP = Path(__file__).parent / "fixtures" / "known_speech.wav"


def _mean_volume(path: Path, start: float, length: float) -> float:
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


def test_cli_extracts_transcribes_matches_and_renders(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    whisperx = MagicMock()
    whisperx.load_audio.return_value = [0.0] * round(2.15325 * 16_000)
    whisperx.load_model.return_value.transcribe.return_value = {
        "segments": [{"text": "Hello world. This is a test."}],
        "language": "en",
    }
    whisperx.load_align_model.return_value = (object(), {"language": "en"})
    whisperx.align.return_value = {
        "word_segments": [
            {"word": "Hello", "start": 0.1, "end": 0.5},
            {"word": "world.", "start": 0.55, "end": 0.9},
            {"word": "This", "start": 1.0, "end": 1.2},
        ]
    }
    monkeypatch.setitem(sys.modules, "whisperx", whisperx)

    video = tmp_path / "speech.mp4"
    output = tmp_path / "clean.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=32x32:r=10:d=2.2",
            "-i",
            str(SPEECH_CLIP),
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            "-shortest",
            "-y",
            str(video),
        ],
        check=True,
        capture_output=True,
    )

    assert (
        main(
            [
                str(video),
                "--prompt",
                "mute world",
                "--mode",
                "mute",
                "--out",
                str(output),
                "--yes",
            ]
        )
        == 0
    )

    report = capsys.readouterr().out
    selected = re.search(r"Selected intervals:\n  (\d+\.\d+)–(\d+\.\d+)", report)
    assert selected is not None, report
    start, end = map(float, selected.groups())
    assert output.is_file()
    middle_start = start + (end - start) * 0.3
    middle_length = (end - start) * 0.4
    assert _mean_volume(output, middle_start, middle_length) < -50
    assert _mean_volume(video, middle_start, middle_length) > -50
