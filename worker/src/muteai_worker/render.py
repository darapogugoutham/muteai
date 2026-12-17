"""Render muted or beeped intervals into a new MP4 video."""

import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Literal, Sequence

from muteai_worker.targets import Interval, _merge

RenderMode = Literal["mute", "beep"]


def _duration(video: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(video),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(json.loads(result.stdout)["format"]["duration"])


def _interval_expression(intervals: Sequence[Interval]) -> str:
    return "+".join(
        f"between(t,{interval.start:.6f},{interval.end:.6f})" for interval in intervals
    )


def render(
    video_path: str | Path, intervals: Sequence[Interval], mode: RenderMode
) -> Path:
    """Return an MP4 with selected audio intervals silenced or replaced by a beep.

    The input is untouched. Empty intervals produce a byte-identical copy.
    """
    if mode not in ("mute", "beep"):
        raise ValueError(f"Unsupported render mode: {mode}")
    video = Path(video_path).resolve(strict=True)

    with tempfile.NamedTemporaryFile(
        prefix=f"{video.stem}-render-", suffix=".mp4", dir=video.parent, delete=False
    ) as temporary:
        output = Path(temporary.name)

    try:
        if not intervals:
            shutil.copyfile(video, output)
            return output

        duration = _duration(video)
        for interval in intervals:
            if (
                not math.isfinite(interval.start)
                or not math.isfinite(interval.end)
                or interval.start < 0
                or interval.end <= interval.start
                or interval.end > duration
            ):
                raise ValueError(f"Invalid interval for video duration {duration}")

        expression = _interval_expression(_merge(list(intervals)))
        muted_audio = f"[0:a:0]volume=0:enable='{expression}'"
        if mode == "mute":
            filter_graph = f"{muted_audio}[aout]"
        else:
            tone = (
                f"sine=frequency=1000:sample_rate=48000:duration={duration:.6f},"
                f"volume=0:enable='not({expression})'[tone]"
            )
            filter_graph = (
                f"{muted_audio}[muted];{tone};"
                "[muted][tone]amix=inputs=2:duration=first:"
                "dropout_transition=0:normalize=0[aout]"
            )

        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(video),
                "-filter_complex",
                filter_graph,
                "-map",
                "0:v:0",
                "-map",
                "[aout]",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-t",
                str(duration),
                "-y",
                str(output),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    return output
