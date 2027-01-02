#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# dependencies = ["numpy>=1.26"]
# ///
"""Quiet music from Apple Music under a voice call, to cover the noise around the caller.

    call_music.py on [--volume 20] [--playlist NAME]   play the playlist, else "Call Background" when Music has one,
                                                       else what Music already has loaded
    call_music.py quieter | louder                     one step
    call_music.py match                                one step towards what suits the noise of the last minute
    call_music.py off                                  pause, and put Music's own volume back
    call_music.py status                               change nothing (also without a word)

Only Music's own volume changes, never the Mac's: macOS mixes the music with the call's voice. The first use makes macOS
ask whether Music may be controlled. Prints JSON; `problem` says in plain words what went wrong.
"""

import json
import math
import subprocess
import sys
import time
from typing import Any

import call_ear
from call_usage import Parser

BEFORE = (
    call_ear.HOME / "music.json"
)  # Music as it was, and what `match` knows; there only until `off`
PLAYLIST = "Call Background"
QUIET = 20
STEP = 5
# `match`: in a quiet room QUIET suits, and each decibel of noise over that adds PER_DB.
# ponytail: set from the levels of a few calls with one microphone; `match` starts over from any volume the user sets
QUIET_ROOM_DB = -75.0
PER_DB = 1.5
LOWEST, HIGHEST = 15, 60
MATCH_STEP = 10
LISTEN_S = 60
STALE_S = 30  # a recording not written to for this long is over
START_S = 5.0  # a streamed song can take a moment to begin

# Each gets its argument, if any, as `wanted`. Only these reach Music.
RUNNING = 'return application "Music" is running'
LAUNCH = 'tell application "Music" to launch'
STATE = 'tell application "Music" to return player state as text'
VOLUME = 'tell application "Music" to return sound volume'
TRACK = 'tell application "Music" to return name of current track'
SET_VOLUME = 'tell application "Music" to set sound volume to (wanted as integer)'
HAS_PLAYLIST = 'tell application "Music" to return exists playlist wanted'
PLAY_PLAYLIST = 'tell application "Music" to play playlist wanted'
PLAY = 'tell application "Music" to play'
PAUSE = 'tell application "Music" to pause'


class Problem(Exception):
    """What to tell the user."""


def osascript(script: str, wanted: str = "") -> str:
    # The name of a playlist goes in as an argument, so it can never be read as a command.
    whole = f"on run argv\nset wanted to item 1 of argv\n{script}\nend run"
    try:
        done = subprocess.run(
            ["osascript", "-e", whole, "--", wanted],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        raise Problem(
            "Music did not answer; macOS may be asking for permission on the screen"
        ) from None
    if "-1743" in done.stderr:
        raise Problem(
            "macOS does not let this app control Music: System Settings, Privacy & Security, Automation"
        )
    if done.returncode:
        raise Problem(f"Music said: {done.stderr.strip()}")
    return done.stdout.strip()


def output_device() -> tuple[str, bool]:
    """(what the Mac plays through, whether it is headphones). The name is empty when it can't be told."""
    try:
        done = subprocess.run(
            ["system_profiler", "SPAudioDataType", "-json"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        for group in json.loads(done.stdout)["SPAudioDataType"]:
            for device in group["_items"]:
                if "coreaudio_default_audio_output_device" in device:
                    name = device["_name"]
                    kind = device.get("coreaudio_device_transport", "")
                    # ponytail: a Bluetooth speaker without "speaker" in its name passes for headphones
                    worn = kind.endswith("bluetooth") or any(
                        word in name.lower()
                        for word in ("headphone", "headset", "pods")
                    )
                    return name, worn and "speaker" not in name.lower()
    except subprocess.SubprocessError, ValueError, KeyError:
        pass
    return "", False


def running() -> bool:
    return osascript(RUNNING) == "true"


def status() -> dict[str, Any]:
    if not running():
        return {"music": "not running"}
    result: dict[str, Any] = {
        "music": osascript(STATE),
        "volume": int(osascript(VOLUME)),
    }
    try:
        result["track"] = osascript(TRACK)
    except Problem:  # nothing loaded, or a station, which has no current track
        pass
    return result


def remember() -> None:
    """Keep Music's own volume, unless an earlier `on` already did: by now it may be the quiet one."""
    if not BEFORE.exists():
        before = {
            "volume": int(osascript(VOLUME)),
            "playing": osascript(STATE) == "playing",
        }
        BEFORE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        BEFORE.write_text(json.dumps(before))


def set_by_script(base: tuple[int, float]) -> None:
    """Note the volume as the script's own choice; any other volume `match` finds later is the user's.
    `base` is a volume and the noise, in decibels, that it suits."""
    before = json.loads(BEFORE.read_text())
    before |= {"set": int(osascript(VOLUME)), "base": base}
    BEFORE.write_text(json.dumps(before))


def off() -> dict[str, Any]:
    if (
        not running()
    ):  # Music keeps its volume, and the next `off` can still put it back
        return {"music": "not running", "volume_restored": False}
    osascript(PAUSE)
    before = json.loads(BEFORE.read_text()) if BEFORE.exists() else None
    if before:
        osascript(SET_VOLUME, str(before["volume"]))
        BEFORE.unlink()
    return status() | {
        "volume_restored": before is not None,
        "was_playing_before": bool(before and before["playing"]),
    }


def on(volume: int | None, playlist: str | None) -> dict[str, Any]:
    if not running():
        osascript(LAUNCH)
    if playlist is None:
        playlist = PLAYLIST if osascript(HAS_PLAYLIST, PLAYLIST) == "true" else None
    elif osascript(HAS_PLAYLIST, playlist) != "true":
        raise Problem(f"Music has no playlist called {playlist}")
    first = volume is None and not BEFORE.exists()
    if volume is None:  # a new playlist keeps the volume the user settled on
        volume = QUIET if first else int(osascript(VOLUME))
    remember()
    osascript(SET_VOLUME, str(volume))  # before the first sound
    if first:
        set_by_script((QUIET, QUIET_ROOM_DB))
    why = ""
    try:
        if playlist is None:
            osascript(PLAY)
        else:
            osascript(PLAY_PLAYLIST, playlist)
    except Problem as problem:
        why = f" ({problem})"
    give_up = time.monotonic() + START_S
    while why or osascript(STATE) != "playing":
        if why or time.monotonic() > give_up:
            off()  # paused first, so that a late start can't be loud
            raise Problem(
                f"there is nothing to play: pick a song in Music, or name a playlist{why}"
            )
        time.sleep(0.25)
    device, _ = output_device()
    result = status() | {"output": device or "unknown"}
    # ponytail: goes by the name, so a Bluetooth speaker with another name gets no warning
    if "speaker" in device.lower():
        result["warning"] = (
            f"the sound comes out of {device}, so the microphone can hear the music: use headphones"
        )
    return result


def step(by: int) -> dict[str, Any]:
    if not running():
        return {"music": "not running"}
    remember()
    volume = int(osascript(VOLUME)) + by
    osascript(SET_VOLUME, str(min(100, max(0, volume))))
    return status()


def room_db() -> float:
    """How loud the room was in the last minute, between words, in decibels below the loudest the microphone gives."""
    tracks = sorted(call_ear.CALLS.glob("*/you.pcm"))
    if not tracks or time.time() - tracks[-1].stat().st_mtime > STALE_S:
        raise Problem(
            "no call is being recorded now, so the noise in the room can't be heard"
        )
    level = call_ear.room_level(call_ear.read_track(tracks[-1], LISTEN_S))
    if not level:
        raise Problem(
            "the microphone's recording is silent, so the noise can't be heard"
        )
    return 20 * math.log10(level)


def match_room() -> dict[str, Any]:
    if not running() or osascript(STATE) != "playing":
        return status()
    device, headphones = output_device()
    if not headphones:  # the music would raise the noise, and the noise the music
        raise Problem(
            f"the sound comes out of {device or 'an unknown device'}, not headphones as far as the script can tell, "
            "so the microphone may hear the music itself: the volume stays as it is"
        )
    noise = room_db()
    remember()
    before = json.loads(BEFORE.read_text())
    volume = int(osascript(VOLUME))
    if before.get("set") != volume:
        set_by_script((volume, noise))
        why = "the user chose this volume: it stays, and follows the noise from here"
    else:
        base, base_noise = before["base"]
        suits = round(base + PER_DB * (noise - base_noise))
        # A base the user set outside the limits widens them.
        suits = min(max(suits, min(LOWEST, base)), max(HIGHEST, base))
        by = min(MATCH_STEP, max(-MATCH_STEP, suits - volume))
        osascript(SET_VOLUME, str(volume + by))
        set_by_script((base, base_noise))
        why = f"{suits} suits the noise"
    return status() | {"volume_was": volume, "noise_db": round(noise), "why": why}


def main() -> int:
    parser = Parser(__doc__)
    parser.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=["on", "quieter", "louder", "match", "off", "status"],
    )
    parser.add_argument("--volume", type=int, choices=range(101), metavar="0-100")
    parser.add_argument("--playlist", metavar="NAME")
    asked = parser.parse_args()
    if asked.action != "on" and (asked.volume, asked.playlist) != (None, None):
        parser.error("--volume and --playlist go with on")
    try:
        match asked.action:
            case "on":
                result = on(asked.volume, asked.playlist)
            case "off":
                result = off()
            case "quieter":
                result = step(-STEP)
            case "louder":
                result = step(STEP)
            case "match":
                result = match_room()
            case _:
                result = status()
    except Problem as problem:
        print(json.dumps({"problem": str(problem)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
