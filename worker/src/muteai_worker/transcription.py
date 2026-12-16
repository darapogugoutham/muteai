"""Transcribe speech and align recognized words to the audio."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Word:
    """An aligned word; confidence is the aligner's score when available."""

    text: str
    start: float
    end: float
    confidence: float | None


def transcribe(wav_path: str | Path) -> list[Word]:
    """Return words with timestamps from faster-whisper plus forced alignment."""
    wav = Path(wav_path).resolve(strict=True)

    # Keep model imports lazy so fast unit tests and unrelated worker tasks do
    # not load the large ASR dependency.
    import whisperx

    device = os.getenv("WHISPERX_DEVICE", "cpu")
    compute_type = os.getenv("WHISPERX_COMPUTE_TYPE", "int8")
    model_size = os.getenv("WHISPERX_MODEL_SIZE", "small")

    audio = whisperx.load_audio(str(wav))
    model = whisperx.load_model(model_size, device, compute_type=compute_type)
    result = model.transcribe(audio, batch_size=8)
    if not result["segments"]:
        return []

    align_model, metadata = whisperx.load_align_model(
        language_code=result["language"], device=device
    )
    aligned = whisperx.align(result["segments"], align_model, metadata, audio, device)

    duration = len(audio) / 16_000  # whisperx.load_audio returns 16 kHz samples.
    words: list[Word] = []
    for segment in aligned["word_segments"]:
        # WhisperX cannot time every token (for example, unsupported symbols).
        if "start" not in segment or "end" not in segment:
            continue
        start = max(0.0, min(float(segment["start"]), duration))
        end = max(0.0, min(float(segment["end"]), duration))
        if not segment["word"].strip() or end <= start:
            continue
        score = segment.get("score")
        words.append(
            Word(
                text=segment["word"].strip(),
                start=start,
                end=end,
                confidence=float(score) if score is not None else None,
            )
        )
    return words
