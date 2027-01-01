import json
import os
from pathlib import Path
from types import SimpleNamespace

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
    monkeypatch.setattr("sys.argv", ["call_larry.py"])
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


def closed_live_control(
    monkeypatch: pytest.MonkeyPatch, starts_in: float
) -> tuple[list[list[str]], SimpleNamespace]:
    """Stand in for a closed Live Control that answers `starts_in` seconds after it is opened, and for the clock.

    Its words are the start of what the real `live-control` prints.
    """
    seen: list[list[str]] = []
    clock = SimpleNamespace(now=0.0, opened=float("inf"))

    def sleep(seconds: float) -> None:
        clock.now += seconds

    def run(args: list[str], text: str | None = None) -> tuple[bool, str]:
        seen.append(args)
        if args[0] == "open":
            clock.opened = clock.now
        if args[0] == call_larry.LIVE_CONTROL:
            if clock.now < clock.opened + starts_in:
                return False, "live-control: Live Control is not running"
            return True, "sharing is on"
        return True, '{"thread": "t-3"}'

    monkeypatch.setattr(call_larry, "run", run)
    monkeypatch.setattr(call_larry, "switch_mic", lambda: (True, "ok"))
    monkeypatch.setattr("sys.argv", ["call_larry.py"])
    monkeypatch.setattr(
        call_larry, "time", SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep)
    )
    return seen, clock


# Source of the next two: the user asked on a call to make sure that call Larry works well, and after a restart
# Live Control was installed but closed, so the screen part failed.
def test_a_closed_live_control_is_opened_in_the_background_and_shares(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen, _ = closed_live_control(monkeypatch, starts_in=3)
    assert call_larry.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["screen_ok"] and out["screen"].startswith("sharing is on")
    opens = [args for args in seen if args[0] == "open"]
    assert opens == [["open", "-g", "/Applications/Live Control.app"]]


def test_a_live_control_that_never_answers_is_named_and_the_call_goes_on(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, clock = closed_live_control(monkeypatch, starts_in=float("inf"))
    assert call_larry.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert not out["screen_ok"] and "did not answer in 15 seconds" in out["screen"]
    assert clock.now == 15
    assert out["ready"] and out["thread"] == "t-3"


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
