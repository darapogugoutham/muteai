"""Pure matching and interval merging for transcript words."""

from dataclasses import dataclass
from typing import Iterable
from unicodedata import category

from muteai_worker.profanity_words import PROFANITY_WORDS
from muteai_worker.transcription import Word

PADDING_SECONDS = 0.1


@dataclass(frozen=True)
class Interval:
    """A half-open time range in seconds."""

    start: float
    end: float


def _normalize(token: str) -> str:
    """Remove punctuation and fold case while preserving letters and digits."""
    return "".join(
        char for char in token if not category(char).startswith("P")
    ).casefold()


def _merge(intervals: list[Interval]) -> list[Interval]:
    """Sort ranges, then fold each overlap into the previous range."""
    merged: list[Interval] = []
    for current in sorted(intervals, key=lambda interval: interval.start):
        if merged and current.start <= merged[-1].end:
            previous = merged[-1]
            merged[-1] = Interval(previous.start, max(previous.end, current.end))
        else:
            merged.append(current)
    return merged


def find_targets(
    words: list[Word], targets: Iterable[str] | str, *, duration: float | None = None
) -> list[Interval]:
    """Find words/phrases, pad each match, clamp, and merge overlaps.

    ``targets="profanity"`` uses the bundled list. Without ``duration``, the
    largest word end is used, so trailing silence cannot be included.
    """
    if duration is not None and duration < 0:
        raise ValueError("duration must be non-negative")
    if not words:
        return []

    limit = duration if duration is not None else max(word.end for word in words)
    if limit <= 0:
        return []

    requested = (
        PROFANITY_WORDS
        if targets == "profanity"
        else [targets]
        if isinstance(targets, str)
        else targets
    )
    patterns = {
        tuple(
            normalized for token in target.split() if (normalized := _normalize(token))
        )
        for target in requested
    }
    patterns.discard(())
    if not patterns:
        return []

    tokens = [_normalize(word.text) for word in words]
    intervals: list[Interval] = []
    for pattern in patterns:
        length = len(pattern)
        for start_index in range(len(words) - length + 1):
            if tuple(tokens[start_index : start_index + length]) != pattern:
                continue
            start = round(max(0.0, words[start_index].start - PADDING_SECONDS), 6)
            end = round(
                min(limit, words[start_index + length - 1].end + PADDING_SECONDS), 6
            )
            if end > start:
                intervals.append(Interval(start, end))

    return _merge(intervals)
