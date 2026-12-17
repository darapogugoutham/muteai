"""Run the local extract, transcribe, match, and render pipeline."""

import argparse
import re
import shutil
from pathlib import Path
from typing import Sequence

from dotenv import load_dotenv
from muteai_worker.audio import extract_audio
from muteai_worker.prompt_interpretation import interpret_prompt
from muteai_worker.render import render
from muteai_worker.targets import Interval, find_targets
from muteai_worker.transcription import Word, transcribe


def _match(prompt: str, words: list[Word]) -> list[Interval]:
    request = prompt.strip().casefold()
    if request in {"mute bad words", "mute profanity"}:
        return find_targets(words, "profanity")
    simple_word = re.fullmatch(r"mute\s+(\S+)", request)
    if simple_word:
        return find_targets(words, [simple_word.group(1)])
    return interpret_prompt(prompt, words)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Mute or beep selected video speech")
    parser.add_argument("input", type=Path, help="input MP4 with an audio track")
    parser.add_argument("--prompt", required=True, help="what speech to remove")
    parser.add_argument("--mode", choices=("mute", "beep"), default="mute")
    parser.add_argument("--out", required=True, type=Path, help="output MP4 path")
    parser.add_argument(
        "--yes", action="store_true", help="render without confirmation"
    )
    args = parser.parse_args(argv)

    try:
        video = args.input.resolve(strict=True)
    except FileNotFoundError:
        parser.error(f"Input video not found: {args.input}")
    output = args.out.resolve()
    if output == video:
        raise ValueError("Output cannot overwrite the input video")
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")

    wav = extract_audio(video)
    try:
        try:
            words = transcribe(wav)
        except ModuleNotFoundError as exc:
            if exc.name != "whisperx":
                raise
            parser.error(
                "WhisperX is not installed. Use Python 3.11–3.13 and install "
                "the worker ASR extra: python -m pip install -e './worker[asr]'"
            )
        intervals = _match(args.prompt, words)
        print("Detected words:")
        for word in words:
            print(f"  {word.text}  {word.start:.3f}–{word.end:.3f}")
        print("Selected intervals:")
        for interval in intervals:
            print(f"  {interval.start:.3f}–{interval.end:.3f}")
        if not intervals:
            print("No matching words found; output will be a copy.")

        if not args.yes:
            try:
                confirmed = input("Render video? [y/N] ").strip().casefold()
            except EOFError:
                confirmed = ""
            if confirmed not in {"y", "yes"}:
                print("Cancelled.")
                return 0

        rendered = render(video, intervals, mode=args.mode)
        try:
            shutil.move(str(rendered), str(output))
        finally:
            rendered.unlink(missing_ok=True)
        print(f"Saved {output}")
        return 0
    finally:
        wav.unlink(missing_ok=True)


if __name__ == "__main__":
    load_dotenv()
    raise SystemExit(main())
