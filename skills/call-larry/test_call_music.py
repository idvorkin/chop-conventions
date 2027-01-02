"""call_music.py against a stand-in for the Music app: no test reaches the real one, or makes a sound."""

import json
import subprocess
from pathlib import Path
from typing import Any

import call_music
import pytest


class Music:
    """Answers `osascript` and `system_profiler` the way the Mac would."""

    def __init__(self) -> None:
        self.running = True
        self.state = "paused"
        self.volume = 70
        self.track: str | None = "Old Song"
        self.playlists = {'Rain "soft"': "Drizzle"}
        self.output = "AirPods"
        self.allowed = True
        self.heard: list[int] = []  # the volume each time a song began

    def begin(self) -> None:
        if self.track:
            self.state = "playing"
            self.heard.append(self.volume)

    def run(self, command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if command[0] == "system_profiler":
            devices = [
                {"_name": "Other Speakers"},
                {
                    "_name": self.output,
                    "coreaudio_default_audio_output_device": "spaudio_yes",
                },
            ]
            said = json.dumps({"SPAudioDataType": [{"_items": devices}]})
            return subprocess.CompletedProcess(command, 0, said, "")
        program, _e, whole, _end, wanted = command
        assert program == "osascript"
        script = whole.splitlines()[2]
        if script == call_music.RUNNING:
            return subprocess.CompletedProcess(
                command, 0, f"{self.running}\n".lower(), ""
            )
        if not self.allowed:
            return subprocess.CompletedProcess(command, 1, "", "Not authorized (-1743)")
        assert self.running or script == call_music.LAUNCH, "it would open Music"
        said = ""
        match script:
            case call_music.LAUNCH:
                self.running = True
            case call_music.STATE:
                said = self.state
            case call_music.VOLUME:
                said = str(self.volume)
            case call_music.TRACK:
                if not self.track:
                    return subprocess.CompletedProcess(command, 1, "", "error -1728")
                said = self.track
            case call_music.SET_VOLUME:
                self.volume = int(wanted)
            case call_music.HAS_PLAYLIST:
                said = str(wanted in self.playlists).lower()
            case call_music.PLAY_PLAYLIST:
                self.track = self.playlists[wanted]
                self.begin()
            case call_music.PLAY:
                self.begin()
            case call_music.PAUSE:
                self.state = "paused"
            case _:
                pytest.fail(f"unknown script: {script}")
        return subprocess.CompletedProcess(command, 0, f"{said}\n", "")


@pytest.fixture
def music(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Music:
    fake = Music()
    monkeypatch.setattr("subprocess.run", fake.run)
    monkeypatch.setattr(call_music, "BEFORE", tmp_path / "CallLarry" / "music.json")
    monkeypatch.setattr(call_music, "START_S", 0.0)
    return fake


@pytest.fixture
def call(
    music: Music, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Any:
    def call(*args: str) -> dict[str, Any]:
        monkeypatch.setattr("sys.argv", ["call_music.py", *args])
        ended = call_music.main()
        said = json.loads(capsys.readouterr().out)
        assert ended == (1 if "problem" in said else 0)
        return said

    return call


def test_it_plays_quietly_and_off_puts_the_volume_back(music: Music, call: Any) -> None:
    said = call("on")
    assert said == {
        "music": "playing",
        "volume": 20,
        "track": "Old Song",
        "output": "AirPods",
    }
    assert call("quieter")["volume"] == 15
    # Another playlist keeps the volume the user settled on, and the one from before the call.
    assert call("on", "--playlist", 'Rain "soft"')["track"] == "Drizzle"
    assert music.heard == [20, 15]
    assert call("louder")["volume"] == 20
    assert call("off")["volume_restored"] is True
    assert (music.state, music.volume) == ("paused", 70)
    music.volume = 50  # the user's own change after the call
    assert call("off")["volume_restored"] is False
    assert music.volume == 50


def test_off_says_that_music_played_before_the_call(music: Music, call: Any) -> None:
    music.state = "playing"
    call("on", "--volume", "5")
    assert music.volume == 5
    assert call("quieter")["volume"] == call("quieter")["volume"] == 0
    assert call("off")["was_playing_before"] is True


@pytest.mark.parametrize("args", [[], ["--playlist", "Jazz"]])
def test_nothing_to_play_is_said_and_changes_nothing(
    music: Music, call: Any, args: list[str]
) -> None:
    music.track = None
    problem = call("on", *args)["problem"]
    assert "Jazz" in problem if args else "nothing to play" in problem
    assert (music.state, music.volume) == ("paused", 70)
    assert not call_music.BEFORE.exists()


def test_it_warns_when_the_microphone_can_hear_the_music(
    music: Music, call: Any
) -> None:
    music.output = "MacBook Air Speakers"
    assert "MacBook Air Speakers" in call("on")["warning"]


def test_only_on_opens_music(music: Music, call: Any) -> None:
    music.running = False
    for action in ("status", "quieter", "louder", "off"):
        assert call(action)["music"] == "not running"
    assert call("on")["music"] == "playing"


def test_a_refused_permission_is_said_plainly(music: Music, call: Any) -> None:
    music.allowed = False
    assert "Automation" in call("on")["problem"]
    assert music.volume == 70
