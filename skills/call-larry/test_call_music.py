"""call_music.py against a stand-in for the Music app: no test reaches the real one, or makes a sound."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import call_ear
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
        self.transport = "bluetooth"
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
                    "coreaudio_device_transport": f"coreaudio_device_type_{self.transport}",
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
    monkeypatch.setattr(call_ear, "CALLS", tmp_path / "CallLarry" / "calls")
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


def test_on_prefers_the_call_background_playlist(music: Music, call: Any) -> None:
    music.playlists["Call Background"] = "Waves"
    assert call("on")["track"] == "Waves"
    assert call("on", "--playlist", 'Rain "soft"')["track"] == "Drizzle"


@pytest.fixture
def room() -> Any:
    """Makes the recording of a call: a loud minute long ago, then speech with the room's noise between the words."""
    np = pytest.importorskip("numpy")
    you = call_ear.CALLS / "2027-01-01-100000" / "you.pcm"

    def room(db: float) -> Path:
        def sound(seconds: int, loud: float) -> Any:
            return np.random.default_rng(0).normal(0, loud, seconds * call_ear.RATE)

        noise = 10 ** (db / 20)
        parts = [sound(60, 0.2), *[sound(8, 0.1), sound(2, noise)] * 6]
        you.parent.mkdir(parents=True, exist_ok=True)
        you.write_bytes((np.concatenate(parts) * 32767).astype("<i2").tobytes())
        return you

    return room


def test_match_follows_the_noise_in_steps_within_limits(
    music: Music, call: Any, room: Any
) -> None:
    call("on")
    room(-55)
    said = call("match")
    assert (said["volume_was"], said["volume"], said["noise_db"]) == (20, 30, -55)
    assert [call("match")["volume"] for _ in range(3)] == [40, 50, 50]
    room(-30)
    assert [call("match")["volume"] for _ in range(2)] == [60, 60]
    room(-80)
    assert [call("match")["volume"] for _ in range(6)] == [50, 40, 30, 20, 15, 15]
    assert call("off")["volume_restored"] is True
    assert music.volume == 70


@pytest.mark.parametrize("by_hand", [True, False])
def test_match_keeps_the_users_volume_and_goes_on_from_it(
    music: Music, call: Any, room: Any, by_hand: bool
) -> None:
    call("on")
    room(-55)
    call("match")
    if by_hand:
        music.volume = 70  # above the limit, and still the user's
    else:
        call("on", "--volume", "70")
    assert call("match")["volume"] == 70
    assert call("match")["volume"] == 70
    room(-59)
    assert call("match")["volume"] == 64


def test_match_leaves_music_alone_when_it_is_not_playing(
    music: Music, call: Any
) -> None:
    assert call("match")["music"] == "paused"
    assert music.volume == 70
    assert not call_music.BEFORE.exists()


@pytest.mark.parametrize(
    ("output", "transport", "fits"),
    [
        ("External Headphones", "builtin", True),
        ("MacBook Air Speakers", "builtin", False),
        ("Kitchen Speaker", "bluetooth", False),
        ("Monitor", "hdmi", False),
    ],
)
def test_match_needs_headphones(
    music: Music, call: Any, room: Any, output: str, transport: str, fits: bool
) -> None:
    call("on")
    room(-55)
    music.output, music.transport = output, transport
    said = call("match")
    assert fits or output in said["problem"]
    assert music.volume == (30 if fits else 20)


def test_match_needs_a_recording_of_now(music: Music, call: Any, room: Any) -> None:
    call("on")
    assert "no call is being recorded" in call("match")["problem"]
    you = room(-55)
    os.utime(you, (1, 1))
    assert "no call is being recorded" in call("match")["problem"]
    you.write_bytes(bytes(call_ear.RATE * 4))
    assert "silent" in call("match")["problem"]
    assert music.volume == 20
