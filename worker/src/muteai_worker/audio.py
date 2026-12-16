"""Extract a WAV audio stream from a video file."""

import json
import tempfile
from pathlib import Path
from subprocess import run


class NoAudioTrackError(ValueError):
    """Raised when a video has no audio stream."""


def extract_audio(video_path: str | Path) -> Path:
    """Return a new 16 kHz mono PCM WAV from the video's first audio stream."""
    video = Path(video_path).resolve(strict=True)

    probe = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=index",
            "-of",
            "json",
            str(video),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    if not json.loads(probe.stdout)["streams"]:
        raise NoAudioTrackError(f"No audio track in {video}")

    with tempfile.NamedTemporaryFile(
        prefix=f"{video.stem}-", suffix=".wav", dir=video.parent, delete=False
    ) as output:
        wav_path = Path(output.name)

    try:
        run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(video),
                "-map",
                "0:a:0",
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                "-f",
                "wav",
                "-y",
                str(wav_path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except BaseException:
        wav_path.unlink(missing_ok=True)
        raise

    return wav_path
