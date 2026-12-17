"""CLI behavior with the expensive media stages replaced by test doubles."""

from pathlib import Path

import pytest
from muteai_worker.targets import Interval
from muteai_worker.transcription import Word

from muteai.__main__ import main


def test_cli_prints_words_and_confirms_before_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import muteai.__main__ as cli

    video = tmp_path / "input.mp4"
    video.touch()
    wav = tmp_path / "audio.wav"
    wav.touch()
    output = tmp_path / "clean.mp4"
    monkeypatch.setattr(cli, "extract_audio", lambda _path: wav)
    monkeypatch.setattr(
        cli,
        "transcribe",
        lambda _path: [Word("bad", 0.1, 0.3, None), Word("word", 0.4, 0.6, None)],
    )
    calls: list[tuple[Path, list[Interval], str]] = []

    def fake_render(path: Path, intervals: list[Interval], mode: str) -> Path:
        calls.append((path, intervals, mode))
        rendered = tmp_path / "rendered.mp4"
        rendered.write_bytes(b"rendered")
        return rendered

    monkeypatch.setattr(cli, "render", fake_render)
    monkeypatch.setattr("builtins.input", lambda _prompt: "no")

    assert main([str(video), "--prompt", "mute bad", "--out", str(output)]) == 0
    assert "bad  0.100–0.300" in capsys.readouterr().out
    assert calls == []
    assert not wav.exists()

    assert (
        main(
            [
                str(video),
                "--prompt",
                "mute bad",
                "--mode",
                "beep",
                "--out",
                str(output),
                "--yes",
            ]
        )
        == 0
    )
    assert calls == [(video, [Interval(0.0, 0.4)], "beep")]
    assert output.read_bytes() == b"rendered"
    assert not wav.exists()


def test_cli_rejects_overwriting_input(tmp_path: Path) -> None:
    video = tmp_path / "input.mp4"
    video.touch()

    with pytest.raises(ValueError, match="input video"):
        main([str(video), "--prompt", "mute bad words", "--out", str(video), "--yes"])


def test_cli_explains_missing_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(
            [
                str(tmp_path / "missing.mp4"),
                "--prompt",
                "mute bad words",
                "--out",
                str(tmp_path / "clean.mp4"),
            ]
        )

    assert exit_info.value.code == 2
    assert "Input video not found" in capsys.readouterr().err


def test_cli_explains_missing_whisperx(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import muteai.__main__ as cli

    video = tmp_path / "input.mp4"
    video.touch()
    wav = tmp_path / "audio.wav"
    wav.touch()
    monkeypatch.setattr(cli, "extract_audio", lambda _path: wav)

    def missing_model(_path: Path) -> list[Word]:
        raise ModuleNotFoundError("No module named 'whisperx'", name="whisperx")

    monkeypatch.setattr(cli, "transcribe", missing_model)

    with pytest.raises(SystemExit) as exit_info:
        main(
            [
                str(video),
                "--prompt",
                "mute bad words",
                "--out",
                str(tmp_path / "clean.mp4"),
            ]
        )

    assert exit_info.value.code == 2
    assert "WhisperX is not installed" in capsys.readouterr().err
    assert not wav.exists()
