#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# dependencies = ["numpy>=1.26", "sherpa-onnx>=1.10"]
# ///
"""Listen beside a Claude Code voice call: record both sides, and say whose voice is on the microphone.

    call_ear.py start             record the next call, or the one under way (macOS asks for permission once)
    call_ear.py status            what the newest recording holds
    call_ear.py nudge             wait for the call's next 20-minute mark, then suggest a break
    call_ear.py check [call]      cut the microphone into utterances and score each against the enrolled voice
    call_ear.py enroll [call]     make the enrolled voice from a call where only the principal spoke
    call_ear.py adopt <file>      use a voice enrolled elsewhere with the same model

A call is a folder under ~/Library/Application Support/CallLarry/calls (default: the newest). Nothing leaves the
machine. A mark is a hint, not a lock: it can't tell a cloned voice from the real one.
"""

import argparse
import hashlib
import json
import plistlib
import subprocess
import sys
import time
import urllib.request
import wave
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np

    Vector = np.ndarray
    Extractor = Callable[[Vector], Vector]

HOME = Path.home() / "Library" / "Application Support" / "CallLarry"
CALLS = HOME / "calls"
APP = HOME / "Call Ear.app"
VOICE = HOME / "voice.json"
SOURCE = Path(__file__).resolve().parent / "call_ear.swift"
BUNDLE = "com.idvorkin.call-ear"

RATE = 16000
# The model and the numbers are the Cockpit's voice_check.py's, which measured them.
MODEL = Path.home() / ".cache" / "call-larry" / "voice.onnx"
MODEL_SHA256 = "00eddc01af58afef93d870df1138e41711619b4b7c1c505b48106ee003daa833"
MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/wespeaker_en_voxceleb_CAM%2B%2B.onnx"
)
THRESHOLD = 0.35
MIN_SPEECH_S = 1.6
ENROLL_SPEECH_S = 3.0
ENROLL_MIN_CLIPS = 5

FRAME = RATE // 10
SPEECH_FLOOR = 0.006
SPEECH_SHARE = 0.18
PAUSE_FRAMES = 7  # a pause this long ends an utterance
NOISY_DB = 15.0  # speech less than this far above the room is hard to make out
CLIPPED_SHARE = 0.001
# ponytail: starting guesses for "pushing the voice", not measured; set them from real calls' marks.jsonl
PUSHING_DB = 3.0
PUSHING_PITCH_PERCENT = 8.0
EFFORT_MIN_CLIPS = 9
BREAK_EVERY_MIN = 20
BREAKS = (
    "stand up and stretch, and drink some water",
    "do ten squats",
    "rest your voice: five quiet minutes, or hum through a straw",
    "take a short walk",
)
ECHO_TAIL_FRAMES = 3  # the call's voice lingers in the room this long


# ------------------------------------------------------------ recording


def build() -> None:
    """The recorder as an app of its own, rebuilt when its source changes."""
    stamp = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    contents = APP / "Contents"
    built = contents / "Resources" / "source.sha256"
    if built.is_file() and built.read_text() == stamp:
        return
    (contents / "MacOS").mkdir(parents=True, exist_ok=True)
    (contents / "Resources").mkdir(exist_ok=True)
    why = "Records your voice calls with Claude Code, on this Mac only."
    with (contents / "Info.plist").open("wb") as f:
        plistlib.dump(
            {
                "CFBundleIdentifier": BUNDLE,
                "CFBundleName": "Call Ear",
                "CFBundleExecutable": "CallEar",
                "CFBundlePackageType": "APPL",
                "LSUIElement": True,
                "LSMinimumSystemVersion": "14.4",
                "NSMicrophoneUsageDescription": why,
                "NSAudioCaptureUsageDescription": why,
            },
            f,
        )
    target = contents / "MacOS" / "CallEar"
    subprocess.run(
        ["swiftc", "-O", "-suppress-warnings", "-o", target, SOURCE], check=True
    )
    found = subprocess.run(
        ["security", "find-identity", "-v", "-p", "codesigning"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    # A real identity keeps the permissions across rebuilds; "-" signs without one.
    identity = next(
        (line.split()[1] for line in found.splitlines() if "Apple Development" in line),
        "-",
    )
    built.write_text(stamp)
    subprocess.run(
        ["codesign", "--force", "--sign", identity, APP],
        check=True,
        capture_output=True,
    )


def recording() -> bool:
    found = subprocess.run(["pgrep", "-x", "CallEar"], capture_output=True, check=False)
    return found.returncode == 0


def start(wait_s: int) -> dict[str, Any]:
    if recording():
        return {"recording": True, "note": "already listening", **status(newest())}
    build()
    folder = CALLS / datetime.now().strftime("%Y-%m-%d-%H%M%S")
    folder.mkdir(parents=True, mode=0o700)
    subprocess.run(["open", "-n", "-g", APP, "--args", folder, str(wait_s)], check=True)
    time.sleep(3)
    return {"recording": recording(), **status(folder)}


def call_started(folder: Path) -> float | None:
    """When the call under way began, which can be before the listener did: its process runs only for the call."""
    about = folder / "call.json"
    if not about.is_file():
        return None
    call = json.loads(about.read_text())
    found = subprocess.run(
        ["/bin/ps", "-o", "lstart=", "-p", str(call["pid"])],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if not found or not recording():
        return None
    return datetime.strptime(
        " ".join(found.split()), "%a %b %d %H:%M:%S %Y"
    ).timestamp()


def nudge(folder: Path) -> dict[str, Any]:
    """Waits for the call's next break and says what to do in it; `suggest` is None when the call ended first."""
    first = call_started(folder)
    if first is None:
        return {"call_over": True, "suggest": None}
    rounds = int((time.time() - first) // (60 * BREAK_EVERY_MIN)) + 1
    due = first + rounds * 60 * BREAK_EVERY_MIN
    while time.time() < due:
        time.sleep(min(15, max(0.1, due - time.time())))
        if call_started(folder) != first:
            return {"call_over": True, "suggest": None}
    return {
        "call_minutes": rounds * BREAK_EVERY_MIN,
        "suggest": BREAKS[(rounds - 1) % len(BREAKS)],
    }


def newest() -> Path:
    calls = sorted(p for p in CALLS.glob("*") if p.is_dir())
    if not calls:
        sys.exit("no calls recorded yet")
    return calls[-1]


def status(folder: Path) -> dict[str, Any]:
    log = folder / "ear.log"
    seconds = {
        name: (folder / f"{name}.pcm").stat().st_size // (2 * RATE)
        for name in ("you", "claude")
        if (folder / f"{name}.pcm").is_file()
    }
    started = call_started(folder)
    return {
        "call": str(folder),
        "call_minutes": round((time.time() - started) / 60) if started else None,
        "seconds": seconds,
        "log": log.read_text().splitlines()[-6:] if log.is_file() else [],
    }


# ------------------------------------------------------------ utterances


def levels(track: "Vector") -> "Vector":
    import numpy as np

    frames = track[: len(track) // FRAME * FRAME].reshape(-1, FRAME)
    return np.sqrt((frames**2).mean(axis=1))


def loud(level: "Vector") -> "Vector":
    import numpy as np

    if not len(level):
        return level > 0
    return level > max(SPEECH_FLOOR, float(np.percentile(level, 95)) * SPEECH_SHARE)


def utterances(you: "Vector", claude: "Vector") -> list[tuple[int, int]]:
    """Where the microphone holds speech, in frames (start, end), leaving out what was heard over the call's voice:
    on a loudspeaker that is the call itself."""
    import numpy as np

    speech = loud(levels(you))
    call = levels(claude) > SPEECH_FLOOR
    call = np.convolve(call, np.ones(ECHO_TAIL_FRAMES + 1))[: len(call)] > 0
    shared = min(len(speech), len(call))
    speech[:shared] &= ~call[:shared]
    found: list[tuple[int, int]] = []
    for i in np.flatnonzero(speech).tolist():
        if found and i - found[-1][1] < PAUSE_FRAMES:
            found[-1] = (found[-1][0], i + 1)
        else:
            found.append((i, i + 1))
    return [(a, b) for a, b in found if b - a >= 3]


def read_track(path: Path, last_s: int | None = None) -> "Vector":
    """The track, or only its last seconds."""
    import numpy as np

    raw = b""
    if path.is_file():
        with path.open("rb") as file:
            if last_s is not None:
                samples = path.stat().st_size // 2
                file.seek(2 * max(0, samples - last_s * RATE))
            raw = file.read()
    return np.frombuffer(raw[: len(raw) // 2 * 2], "<i2").astype(np.float32) / 32768


def unit(v: "Vector") -> "Vector":
    import numpy as np

    size = float(np.linalg.norm(v))
    if not size:
        sys.exit("an empty voice vector")
    return v / size


def fetch_model() -> Path:
    if (
        MODEL.is_file()
        and hashlib.sha256(MODEL.read_bytes()).hexdigest() == MODEL_SHA256
    ):
        return MODEL
    with urllib.request.urlopen(MODEL_URL, timeout=60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        sys.exit("the downloaded voice model is not the expected one")
    MODEL.parent.mkdir(parents=True, exist_ok=True)
    MODEL.write_bytes(data)
    return MODEL


def load_extractor() -> "Extractor":
    import numpy as np
    import sherpa_onnx

    model = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(fetch_model()), num_threads=1
        )
    )

    def extract(sound: "Vector") -> "Vector":
        stream = model.create_stream()
        stream.accept_waveform(RATE, sound)
        stream.input_finished()
        return np.array(model.compute(stream), dtype=np.float32)

    return extract


def clips(folder: Path) -> list[dict[str, Any]]:
    """Each utterance: when, how much speech, and the speech itself with its pauses cut."""
    you, claude = read_track(folder / "you.pcm"), read_track(folder / "claude.pcm")
    found = []
    for a, b in utterances(you, claude):
        sound = you[a * FRAME : b * FRAME]
        frames = sound.reshape(-1, FRAME)
        speech = frames[loud(levels(sound))].reshape(-1)
        found.append(
            {
                "at_s": a / 10,
                "speech_s": round(len(speech) / RATE, 1),
                "sound": sound,
                "speech": speech,
            }
        )
    return found


def room_level(you: "Vector") -> float:
    """How loud the microphone is when nobody speaks: its quiet frames, leaving out digital silence."""
    import numpy as np

    level = levels(you)
    quiet = level[level > 1e-5]
    return float(np.percentile(quiet, 10)) if len(quiet) else 0.0


def sound_problems(speech: "Vector", room: float) -> tuple[float | None, list[str]]:
    """(decibels of speech over the room, what is wrong with the sound)."""
    import numpy as np

    if not len(speech):
        return None, []
    over = (
        round(20 * float(np.log10(np.sqrt((speech**2).mean()) / room)), 1)
        if room
        else None
    )
    wrong = ["noisy"] if over is not None and over < NOISY_DB else []
    if float((np.abs(speech) > 0.99).mean()) > CLIPPED_SHARE:
        wrong.append("clipped")
    return over, wrong


def level_db(speech: "Vector") -> float:
    import numpy as np

    return (
        round(10 * float(np.log10((speech**2).mean() + 1e-10)), 1)
        if len(speech)
        else -100.0
    )


def pitch(speech: "Vector") -> float | None:
    """The middle pitch of the voiced parts, in Hz, by autocorrelation. None when too little of it is voiced."""
    import numpy as np

    size = RATE // 25
    frames = speech[: len(speech) // size * size].reshape(-1, size)
    low, high = RATE // 350, RATE // 70
    found = []
    for frame in frames:
        still = frame - frame.mean()
        power = float(still @ still)
        if power < 1e-6:
            continue
        match = (
            np.array([still[lag:] @ still[:-lag] for lag in range(low, high)]) / power
        )
        best = int(match.argmax())
        if match[best] > 0.5:
            found.append(RATE / (low + best))
    return round(float(np.median(found)), 1) if len(found) >= 10 else None


def effort(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Signs of pushing the voice: the last third of the call's longer utterances against the first third, on the same
    microphone. A rise in both loudness and pitch is the sign; the mic can't give true loudness."""
    long = [
        r for r in rows if r["pitch_hz"] is not None and r["speech_s"] >= MIN_SPEECH_S
    ]
    result: dict[str, Any] = {
        "spoken_min": round(sum(r["speech_s"] for r in rows) / 60, 1)
    }
    if len(long) < EFFORT_MIN_CLIPS:
        return {
            **result,
            "pushing": None,
            "why": f"{len(long)} of the {EFFORT_MIN_CLIPS} longer utterances needed",
        }
    third = len(long) // 3
    first, last = long[:third], long[-third:]
    louder = median(r["level_db"] for r in last) - median(r["level_db"] for r in first)
    higher = 100 * (
        median(r["pitch_hz"] for r in last) / median(r["pitch_hz"] for r in first) - 1
    )
    return {
        **result,
        "louder_db": round(louder, 1),
        "higher_pitch_percent": round(higher, 1),
        "pushing": louder >= PUSHING_DB and higher >= PUSHING_PITCH_PERCENT,
    }


def save_wav(path: Path, sound: "Vector") -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((sound * 32767).astype("<i2").tobytes())


def judge(
    speech: "Vector", extract: "Extractor", voice: "Vector | None"
) -> dict[str, Any]:
    if len(speech) < MIN_SPEECH_S * RATE:
        return {"voice": "too_short"}
    if voice is None:
        return {"voice": "not_enrolled"}
    score = round(float(unit(extract(speech[-10 * RATE :])) @ voice), 2)
    return {"voice": "principal" if score >= THRESHOLD else "unsure", "score": score}


def check(folder: Path) -> dict[str, Any]:
    import numpy as np

    voice = None
    if VOICE.is_file():
        voice = np.array(json.loads(VOICE.read_text())["vector"], dtype=np.float32)
    extract = load_extractor()
    samples, trouble = folder / "samples", folder / "trouble"
    for each in (samples, trouble):
        each.mkdir(exist_ok=True, mode=0o700)
        for old in each.glob("*.wav"):
            old.unlink()
    room = room_level(read_track(folder / "you.pcm"))
    rows: list[dict[str, Any]] = []
    for clip in clips(folder):
        mark = judge(clip["speech"], extract, voice)
        over, wrong = sound_problems(clip["speech"], room)
        if mark["voice"] == "unsure":
            wrong.append("unsure")
        name = f"{clip['at_s']:07.1f}-{'-'.join(wrong) or mark['voice']}.wav"
        save_wav((trouble if wrong else samples) / name, clip["sound"])
        rows.append(
            {
                "at_s": clip["at_s"],
                "speech_s": clip["speech_s"],
                **mark,
                "level_db": level_db(clip["speech"]),
                "pitch_hz": pitch(clip["speech"]),
                "over_room_db": over,
                "trouble": wrong,
                "sample": name,
            }
        )
    (folder / "marks.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    log = (folder / "ear.log").read_text().splitlines()
    return {
        "call": str(folder),
        "mics": [line for line in log if "call's mic" in line],
        "utterances": len(rows),
        "marks": dict(Counter(r["voice"] for r in rows)),
        "effort": effort(rows),
        "trouble": [r for r in rows if r["trouble"]],
    }


def keep_voice(vector: list[float]) -> None:
    VOICE.parent.mkdir(parents=True, exist_ok=True)
    VOICE.unlink(missing_ok=True)
    VOICE.touch(mode=0o600)
    VOICE.write_text(json.dumps({"model": MODEL_SHA256, "vector": vector}))


def adopt(file: Path) -> dict[str, Any]:
    """Use a voice enrolled elsewhere with the same model, such as the Cockpit's. Its numbers are never printed."""
    import numpy as np

    given = json.loads(file.read_text())
    if given.get("model") != MODEL_SHA256:
        sys.exit("that voice was enrolled with another model")
    keep_voice([float(x) for x in unit(np.array(given["vector"], dtype=np.float32))])
    return {"adopted": True}


def enroll(folder: Path) -> dict[str, Any]:
    import numpy as np

    extract = load_extractor()
    used = [
        unit(extract(c["speech"][-10 * RATE :]))
        for c in clips(folder)
        if c["speech_s"] >= ENROLL_SPEECH_S
    ]
    if len(used) < ENROLL_MIN_CLIPS:
        sys.exit(
            f"only {len(used)} utterances of {ENROLL_SPEECH_S:g} s or more; {ENROLL_MIN_CLIPS} are needed"
        )
    voice = unit(np.mean(used, axis=0))
    keep_voice([float(x) for x in voice])
    return {
        "enrolled_from": str(folder),
        "utterances": len(used),
        "lowest": round(min(float(v @ voice) for v in used), 2),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "action", choices=["start", "status", "nudge", "check", "enroll", "adopt"]
    )
    parser.add_argument("call", nargs="?", type=Path)
    parser.add_argument(
        "--wait", type=int, default=600, help="seconds to wait for a call to start"
    )
    args = parser.parse_args()
    if args.action == "adopt" and not args.call:
        parser.error("adopt needs a file")
    if args.action == "start":
        result = start(args.wait)
    else:
        result = {
            "status": status,
            "nudge": nudge,
            "check": check,
            "enroll": enroll,
            "adopt": adopt,
        }[args.action](args.call or newest())
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
