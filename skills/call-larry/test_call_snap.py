import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

import call_snap
import pytest


def test_the_word_said_twice_in_a_breath_is_one_picture() -> None:
    ask = call_snap.Ask()
    assert ask.heard("you", 100.0)
    assert not ask.heard("you", 101.8)
    assert ask.heard("you", 104.0)


def test_the_calls_own_voice_never_takes_a_picture() -> None:
    ask = call_snap.Ask()
    assert not ask.heard("claude", 100.0)
    assert not ask.heard("you", 100.4)  # its echo in the microphone
    assert ask.heard("you", 105.0)


def test_with_the_camera_off_nothing_is_taken_and_the_reason_is_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    off = tmp_path / "live-control"
    off.write_text("#!/bin/sh\necho 'the camera is off' >&2\nexit 1\n")
    off.chmod(0o755)
    monkeypatch.setattr(call_snap, "LIVE", off)
    monkeypatch.setattr(call_snap, "SNAPSHOTS", tmp_path / "s")
    monkeypatch.setattr(call_snap, "LOG", tmp_path / "s" / "log.jsonl")
    row = call_snap.take(datetime(2026, 1, 2, 3, 4, 5))
    assert row == {"heard": "2026-01-02T03:04:05", "not_taken": "the camera is off"}
    assert call_snap.latest() == {"picture": None}


@pytest.mark.skipif(
    not Path("/usr/bin/afplay").exists(), reason="the shutter sound needs macOS"
)
def test_a_picture_is_named_by_when_the_word_was_heard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    camera = tmp_path / "live-control"
    camera.write_text('#!/bin/sh\nprintf jpg > "$4"\n')
    camera.chmod(0o755)
    monkeypatch.setattr(call_snap, "LIVE", camera)
    popen = subprocess.Popen

    def no_afplay(args: list[Any], **kw: Any) -> Any:  # macOS only
        return popen(["true"] if args[0] == "/usr/bin/afplay" else args, **kw)

    monkeypatch.setattr(subprocess, "Popen", no_afplay)
    monkeypatch.setattr(call_snap, "SNAPSHOTS", tmp_path / "s")
    monkeypatch.setattr(call_snap, "LOG", tmp_path / "s" / "log.jsonl")
    row = call_snap.take(datetime(2026, 1, 2, 3, 4, 5))
    assert row["picture"] == str(tmp_path / "s" / "2026-01-02-030405.jpg")
    assert call_snap.latest()["taken"] == "03:04:05"
