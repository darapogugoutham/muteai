"""Behavioral tests for timestamp target matching."""

from muteai_worker.targets import Interval, find_targets
from muteai_worker.transcription import Word


def word(text: str, start: float, end: float) -> Word:
    return Word(text=text, start=start, end=end, confidence=None)


def test_exact_word_match_ignores_case_and_punctuation() -> None:
    words = [word("Hello,", 0.2, 0.5), word("helloworld", 0.6, 0.9)]

    assert find_targets(words, ["HELLO!"], duration=1.0) == [Interval(0.1, 0.6)]


def test_phrase_matches_only_consecutive_words() -> None:
    words = [
        word("Shut,", 0.2, 0.4),
        word("up!", 0.5, 0.7),
        word("shut", 1.0, 1.2),
        word("right", 1.3, 1.5),
        word("up", 1.6, 1.8),
    ]

    assert find_targets(words, ["SHUT up"], duration=2.0) == [Interval(0.1, 0.8)]


def test_profanity_mode_uses_bundled_words() -> None:
    words = [word("Damn!", 0.3, 0.5), word("ordinary", 0.8, 1.0)]

    assert find_targets(words, "profanity", duration=1.2) == [Interval(0.2, 0.6)]


def test_overlapping_phrase_matches_merge() -> None:
    words = [
        word("bad", 0.4, 0.6),
        word("word", 0.7, 0.9),
        word("choice", 1.0, 1.2),
    ]

    assert find_targets(words, ["bad word", "word choice"], duration=2.0) == [
        Interval(0.3, 1.3)
    ]


def test_padding_is_clamped_to_clip_duration() -> None:
    words = [word("start", 0.02, 0.1), word("end", 0.9, 0.98)]

    assert find_targets(words, ["start", "end"], duration=1.0) == [
        Interval(0.0, 0.2),
        Interval(0.8, 1.0),
    ]


def test_default_duration_uses_last_word_end() -> None:
    assert find_targets([word("end", 0.8, 1.0)], ["end"]) == [Interval(0.7, 1.0)]


def test_empty_targets_return_no_intervals() -> None:
    assert find_targets([word("hello", 0.1, 0.3)], [], duration=1.0) == []
