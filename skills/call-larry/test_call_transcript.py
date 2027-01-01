import subprocess
from pathlib import Path
from typing import Any

import call_transcript
import pytest


def test_a_reconnect_keeps_one_call_and_a_long_break_starts_another() -> None:
    text = call_transcript.as_text(
        [
            (0, "User", "Hello."),
            (300, "Claude", "Hi."),
            (300 + call_transcript.BREAK_SECONDS + 1, "User", "Back again."),
        ]
    )
    assert text.count("# Call of") == 2
    assert text.index("Claude: Hi.") < text.rindex("# Call of") < text.index("Back")


def test_it_is_attached_once_per_text(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    attached: list[str] = []

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        attached.append(Path(command[command.index("--attach") + 1]).read_text())
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    said: list[call_transcript.Line] = [(0, "User", "Hello.")]
    for talk in (said, said, [*said, (5, "Claude", "Hi.")]):
        assert call_transcript.send(talk, "abc", "thread-1") == 0
    ids = [command[command.index("--id") + 1] for command in ran]
    assert ids[0] == ids[1] != ids[2]
    assert "User: Hello." in attached[0]
