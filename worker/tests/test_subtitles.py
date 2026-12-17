"""SRT and WebVTT rendering from aligned words and muted intervals."""

import re

from muteai_worker.subtitles import make_subtitles
from muteai_worker.targets import Interval
from muteai_worker.transcription import Word


def word(text: str, start: float, end: float) -> Word:
    return Word(text=text, start=start, end=end, confidence=None)


def test_muted_words_and_timestamp_syntax() -> None:
    words = [word("Call", 0.2, 0.5), word("me", 0.6, 0.8), word("now!", 0.9, 1.2)]

    srt, vtt = make_subtitles(words, [Interval(0.55, 0.85)])

    assert srt == "1\n00:00:00,200 --> 00:00:01,200\nCall *** now!\n"
    assert vtt == "WEBVTT\n\n00:00:00.200 --> 00:00:01.200\nCall *** now!\n"


def test_any_overlap_mutes_word() -> None:
    srt, _ = make_subtitles([word("private", 1.0, 1.5)], [Interval(1.4, 1.6)])

    assert "***" in srt
    assert "private" not in srt


def test_long_subtitles_wrap_at_42_characters() -> None:
    words = [word("seven", index * 0.2, index * 0.2 + 0.1) for index in range(18)]

    srt, vtt = make_subtitles(words, [])

    for document in (srt, vtt):
        text_lines = [
            line for line in document.splitlines() if line.startswith("seven")
        ]
        assert len(text_lines) > 1
        assert all(len(line) <= 42 for line in text_lines)
        assert " ".join(text_lines) == " ".join(["seven"] * 18)
    assert len(re.findall(r"\d\d:\d\d:\d\d,\d{3} --> \d\d:\d\d:\d\d,\d{3}", srt)) >= 2
    assert len(re.findall(r"\d\d:\d\d:\d\d\.\d{3} --> \d\d:\d\d:\d\d\.\d{3}", vtt)) >= 2


def test_empty_words_return_empty_documents() -> None:
    assert make_subtitles([], [Interval(0, 1)]) == ("", "WEBVTT\n")
