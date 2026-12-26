#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["numpy>=1.26", "sherpa-onnx>=1.10"]
# ///
"""Take a picture through Live Control's camera whenever the user says "snapshot" on the call.

    call_snap.py            follow the call being recorded until it ends (run it in the background)
    call_snap.py --latest   the newest picture, and when it was taken

It follows the second listener's recording (call_ear.py), so no other microphone is opened, and spots the word on this
Mac. It never turns the camera on: said with the camera off, the word is logged and nothing is taken. Each picture is
snapshots/<date>-<time>.jpg under ~/Library/Application Support/CallLarry, named by when the word was heard.
"""

import argparse
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import time
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import call_ear

SNAPSHOTS = call_ear.HOME / "snapshots"
LOG = SNAPSHOTS / "log.jsonl"
LIVE = Path("/Applications/Live Control.app/Contents/Helpers/live-control")
PLAYER = "/usr/bin/afplay"  # macOS only
SHUTTER = Path(
    "/System/Library/Components/CoreAudio.component/Contents/SharedSupport/SystemSounds/system/Screen Capture.aif"
)

MODEL = Path.home() / ".cache" / "call-larry" / "words"
MODEL_NAME = "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
MODEL_SHA256 = "f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a"
MODEL_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/{MODEL_NAME}.tar.bz2"
PART = "-epoch-12-avg-2-chunk-16-left-64.onnx"
# "SNAPSHOT" and "SNAP SHOT" in the model's own word pieces
WORDS = "▁S N A P S HO T :1.5 #0.2 @snapshot\n▁S N A P ▁S HO T :1.5 #0.2 @snapshot\n"

TICK_S = 0.2
APART_S = 3.0  # the word again within this long is the same request
ECHO_S = 3.0  # the call's voice saying the word is not the user asking


class Ask:
    """Which times the word is heard are the user asking for a picture."""

    def __init__(self) -> None:
        self.user = self.voice = float("-inf")

    def heard(self, track: str, at: float) -> bool:
        if track == "claude":
            self.voice = at
            return False
        fresh = at - self.user >= APART_S and at - self.voice >= ECHO_S
        if fresh:
            self.user = at
        return fresh


def fetch_model() -> Path:
    folder = MODEL / MODEL_NAME
    if (folder / "words.txt").is_file():
        return folder
    with urllib.request.urlopen(MODEL_URL, timeout=60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        sys.exit("the downloaded word model is not the expected one")
    MODEL.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as packed:
        packed.extractall(MODEL, filter="data")
    # written last, so a download cut short is done again
    (folder / "words.txt").write_text(WORDS)
    return folder


def load_spotter() -> Any:
    import sherpa_onnx

    m = fetch_model()
    return sherpa_onnx.KeywordSpotter(
        tokens=str(m / "tokens.txt"),
        encoder=str(m / f"encoder{PART}"),
        decoder=str(m / f"decoder{PART}"),
        joiner=str(m / f"joiner{PART}"),
        keywords_file=str(m / "words.txt"),
        num_threads=1,
    )


class Track:
    """One side of the call, read from where it is now as it grows."""

    def __init__(self, spotter: Any, path: Path, from_start: bool = False) -> None:
        self.spotter, self.path, self.stream = spotter, path, spotter.create_stream()
        size = path.stat().st_size if path.is_file() else 0
        self.at = 0 if from_start else size // 2 * 2

    def heard(self) -> bool:
        import numpy as np

        if not self.path.is_file():
            return False
        with self.path.open("rb") as f:
            f.seek(self.at)
            raw = f.read(2 * call_ear.RATE)
        raw = raw[: len(raw) // 2 * 2]
        self.at += len(raw)
        self.stream.accept_waveform(
            call_ear.RATE, np.frombuffer(raw, "<i2").astype(np.float32) / 32768
        )
        found = False
        while self.spotter.is_ready(self.stream):
            self.spotter.decode_stream(self.stream)
            if self.spotter.get_result(self.stream):
                found = True
                self.spotter.reset_stream(self.stream)
        return found


def take(when: datetime) -> dict[str, Any]:
    SNAPSHOTS.mkdir(mode=0o700, parents=True, exist_ok=True)
    picture = SNAPSHOTS / f"{when:%Y-%m-%d-%H%M%S}.jpg"
    done = subprocess.run(
        [LIVE, "camera", "look", "--out", picture],
        capture_output=True,
        text=True,
        check=False,
    )
    row: dict[str, Any] = {"heard": when.isoformat(timespec="seconds")}
    if done.returncode == 0 and picture.is_file():
        row["picture"] = str(picture)
        subprocess.Popen([PLAYER, SHUTTER])
    else:
        row["not_taken"] = (done.stderr or done.stdout).strip()
    with LOG.open("a") as f:
        f.write(json.dumps(row) + "\n")
    return row


def follow(folder: Path, take: Callable[[datetime], dict[str, Any]] = take) -> None:
    spotter, ask = load_spotter(), Ask()
    # the call's own voice first: its "snapshot" must be known before the microphone's echo of it
    tracks = [
        (name, Track(spotter, folder / f"{name}.pcm")) for name in ("claude", "you")
    ]
    print(json.dumps({"listening": str(folder)}), flush=True)
    while call_ear.recording():
        for name, track in tracks:
            if track.heard() and ask.heard(name, time.monotonic()):
                print(json.dumps(take(datetime.now())), flush=True)
        time.sleep(TICK_S)


def latest() -> dict[str, Any]:
    pictures = sorted(SNAPSHOTS.glob("*.jpg"))
    if not pictures:
        return {"picture": None}
    taken = datetime.strptime(pictures[-1].stem, "%Y-%m-%d-%H%M%S")
    age = round((datetime.now() - taken).total_seconds())
    return {
        "picture": str(pictures[-1]),
        "taken": f"{taken:%H:%M:%S}",
        "seconds_ago": age,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--latest", action="store_true")
    if parser.parse_args().latest:
        print(json.dumps(latest(), indent=2))
        return 0
    if not call_ear.recording():
        sys.exit("no call is being recorded; run call_ear.py start first")
    follow(call_ear.newest())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
