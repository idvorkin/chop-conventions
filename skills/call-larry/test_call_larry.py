import json
import os
from pathlib import Path

import call_larry
import pytest


def calls(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, tuple[bool, str]]
) -> list[tuple[list[str], str | None]]:
    """Stand in for the commands: `answers` maps a command's first two words to (ok, output)."""
    seen = []

    def run(args: list[str], text: str | None = None) -> tuple[bool, str]:
        seen.append((args, text))
        if args[0] in (call_larry.EAR, call_larry.LIVE_CONTROL):
            return False, "not here"
        return answers[" ".join(args[:2])]

    monkeypatch.setattr(call_larry, "run", run)
    monkeypatch.setattr(call_larry, "switch_mic", lambda: run(["mic"]))
    return seen


def test_ready_with_a_thread_of_its_own(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen = calls(
        monkeypatch,
        {
            "mic": (True, "already on USB Mic"),
            "larry threads": (True, "[]"),
            "larry post": (True, '{"thread": "t-1"}'),
        },
    )
    assert call_larry.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert (
        out["ready"] and out["thread"] == "t-1" and out["mic"] == "already on USB Mic"
    )
    post, text = seen[-1]
    assert "--thread" not in post and "New voice call" in (text or "")


def test_larry_unreachable_is_not_ready_and_posts_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen = calls(
        monkeypatch, {"mic": (True, "ok"), "larry threads": (False, "no answer")}
    )
    assert call_larry.main() == 1
    out = json.loads(capsys.readouterr().out)
    assert not out["ready"] and out["larry"] == "no answer"
    assert not any("post" in args for args, _ in seen)


def test_a_mic_problem_does_not_stop_the_call(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls(
        monkeypatch,
        {
            "mic": (False, "mic is not installed"),
            "larry threads": (True, "[]"),
            "larry post": (True, '{"thread": "t-2"}'),
        },
    )
    assert call_larry.main() == 0
    assert json.loads(capsys.readouterr().out)["mic_ok"] is False


def test_the_mic_switcher_is_rebuilt_only_when_its_source_is_newer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mic = tmp_path / "mic"
    mic.write_text("old")
    os.utime(mic, (0, 0))
    builds = []

    def run(args: list[str], text: str | None = None) -> tuple[bool, str]:
        if args[0] == "swiftc":
            builds.append(args)
            Path(args[-1]).write_text("new")
        return True, "ok"

    monkeypatch.setattr(call_larry, "MIC", mic)
    monkeypatch.setattr(call_larry, "run", run)
    assert call_larry.switch_mic() == (True, "ok") and mic.read_text() == "new"
    call_larry.switch_mic()
    assert len(builds) == 1
