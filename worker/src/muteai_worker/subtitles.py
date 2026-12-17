"""Build SRT and WebVTT captions from aligned transcript words."""

import textwrap
from collections.abc import Sequence

from muteai_worker.targets import Interval
from muteai_worker.transcription import Word

LINE_WIDTH = 42
LINES_PER_CUE = 2


def _timestamp(seconds: float, separator: str) -> str:
    milliseconds = round(seconds * 1000)
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, fraction = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d}{separator}{fraction:03d}"


def _lines(text: str) -> list[str]:
    return textwrap.wrap(text, width=LINE_WIDTH, break_on_hyphens=False)


def make_subtitles(
    words: Sequence[Word], intervals: Sequence[Interval]
) -> tuple[str, str]:
    """Return SRT and VTT text, masking words that overlap selected intervals."""
    captions: list[tuple[float, float, str]] = []
    cue_words: list[str] = []
    cue_start = 0.0
    cue_end = 0.0

    for word in words:
        visible = word.text.strip()
        if not visible:
            continue
        if any(
            word.start < interval.end and interval.start < word.end
            for interval in intervals
        ):
            visible = "***"

        candidate = " ".join([*cue_words, visible])
        if cue_words and len(_lines(candidate)) > LINES_PER_CUE:
            captions.append(
                (cue_start, cue_end, "\n".join(_lines(" ".join(cue_words))))
            )
            cue_words = []

        if not cue_words:
            cue_start = word.start
        cue_words.append(visible)
        cue_end = word.end

    if cue_words:
        captions.append((cue_start, cue_end, "\n".join(_lines(" ".join(cue_words)))))

    srt_cues = [
        f"{index}\n{_timestamp(start, ',')} --> {_timestamp(end, ',')}\n{text}"
        for index, (start, end, text) in enumerate(captions, start=1)
    ]
    vtt_cues = [
        f"{_timestamp(start, '.')} --> {_timestamp(end, '.')}\n{text}"
        for start, end, text in captions
    ]
    srt = "\n\n".join(srt_cues) + ("\n" if srt_cues else "")
    vtt = "WEBVTT\n" + ("\n" + "\n\n".join(vtt_cues) + "\n" if vtt_cues else "")
    return srt, vtt
