"""Prompt selection tests use an injected LLM client, never the network."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from muteai_worker.prompt_interpretation import (
    PromptInterpretationError,
    interpret_prompt,
)
from muteai_worker.targets import Interval
from muteai_worker.transcription import Word


@pytest.fixture
def transcript() -> list[Word]:
    return [
        Word("Call", 0.0, 0.3, None),
        Word("555-0100", 0.4, 1.1, None),
        Word("or", 1.2, 1.4, None),
        Word("email", 1.5, 1.8, None),
        Word("me@example.com", 1.9, 2.7, None),
    ]


def client_with(*outputs: str) -> MagicMock:
    client = MagicMock()
    client.responses.create.side_effect = [
        SimpleNamespace(output_text=output) for output in outputs
    ]
    return client


def test_selects_phone_and_email_spans_from_existing_words(
    transcript: list[Word],
) -> None:
    client = client_with(
        '{"matches": [{"start_word": 1, "end_word": 2}, '
        '{"start_word": 4, "end_word": 5}]}'
    )

    intervals = interpret_prompt(
        "mute phone numbers and email addresses", transcript, client=client
    )

    assert intervals == [Interval(0.4, 1.1), Interval(1.9, 2.7)]
    request = client.responses.create.call_args.kwargs
    assert request["temperature"] == 0
    assert request["text"]["format"]["type"] == "json_schema"
    assert request["text"]["format"]["strict"] is True
    assert set(request["text"]["format"]["schema"]["properties"]) == {"matches"}
    assert '"555-0100"' in request["input"][1]["content"]


def test_invalid_json_retries_once_then_raises(transcript: list[Word]) -> None:
    client = client_with("not JSON", "still not JSON")

    with pytest.raises(PromptInterpretationError):
        interpret_prompt("mute phone numbers", transcript, client=client)

    assert client.responses.create.call_count == 2


def test_empty_matches_return_empty_list(transcript: list[Word]) -> None:
    client = client_with('{"matches": []}')

    assert interpret_prompt("mute nothing", transcript, client=client) == []
    assert client.responses.create.call_count == 1


@pytest.mark.parametrize(
    "output",
    [
        '{"matches": [{"start_word": 1, "end_word": 99}]}',
        '{"matches": [{"start_word": 1, "end_word": 2, "start": 42.0}]}',
        '{"matches": [{"start_word": true, "end_word": 2}]}',
    ],
)
def test_rejects_invalid_or_invented_spans(transcript: list[Word], output: str) -> None:
    client = client_with(output, output)

    with pytest.raises(PromptInterpretationError):
        interpret_prompt("mute phone numbers", transcript, client=client)

    assert client.responses.create.call_count == 2


def test_invalid_transcript_timestamps_are_rejected_before_llm() -> None:
    client = client_with('{"matches": []}')
    invalid = [Word("bad", 2.0, 1.0, None)]

    with pytest.raises(PromptInterpretationError):
        interpret_prompt("mute bad", invalid, client=client)

    client.responses.create.assert_not_called()
