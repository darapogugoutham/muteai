"""Choose local word matching or semantic LLM matching for a prompt."""

import re

from muteai_worker.prompt_interpretation import interpret_prompt
from muteai_worker.targets import Interval, find_targets
from muteai_worker.transcription import Word


def match_prompt(prompt: str, words: list[Word]) -> list[Interval]:
    """Match profanity and simple words locally; use the LLM for other prompts."""
    request = prompt.strip().casefold()
    if request in {"mute bad words", "mute profanity"}:
        return find_targets(words, "profanity")
    simple_word = re.fullmatch(r"mute\s+(\S+)", request)
    if simple_word:
        return find_targets(words, [simple_word.group(1)])
    return interpret_prompt(prompt, words)
