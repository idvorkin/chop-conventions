#!/usr/bin/env python3
"""Which microphone is in use, how it is set, and how clear the last dictations were. Read-only; prints JSON."""

from __future__ import annotations

import array
import io
import json
import math
import plistlib
import shutil
import sqlite3
import statistics
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

HOME = Path.home()
WISPR = HOME / "Library/Application Support/Wispr Flow/flow.sqlite"
DEBUGGER = Path("/Applications/Audio Debugger.app")
QUIET_DB, SMALL_GAP_DB, CLIPPED_PCT = -38, 15, 0.1
RECENT = 5


def run(*args: str) -> str | None:
    """What the command printed; None when it is missing, fails or hangs."""
    exe = shutil.which(args[0]) or shutil.which(args[0], path=str(HOME / ".local/bin"))
    if not exe:
        return None
    try:
        done = subprocess.run(
            [exe, *args[1:]], capture_output=True, text=True, timeout=15
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    return done.stdout if done.returncode == 0 else None


def measure(wav: bytes) -> dict[str, float] | None:
    """Levels in dB below full scale, from 50 ms windows; None for a clip too short or not 16-bit."""
    try:
        with wave.open(io.BytesIO(wav)) as w:
            if w.getsampwidth() != 2:
                return None
            rate, x = (
                w.getframerate() * w.getnchannels(),
                array.array("h", w.readframes(w.getnframes())),
            )
    except (wave.Error, EOFError, ValueError):
        return None
    n = rate // 20
    if n == 0 or len(x) < n * 20:
        return None
    power = [
        sum(v * v for v in x[i : i + n : 4]) / len(x[i : i + n : 4])
        for i in range(0, len(x) - n + 1, n)
    ]
    loud = sorted(10 * math.log10(p) - 20 * math.log10(32768) for p in power if p > 0)
    if not loud:
        return {"speech_db": -96, "gap_db": 0, "clipped_pct": 0, "silent_pct": 100}
    speech = loud[int(len(loud) * 0.85)]
    return {
        "speech_db": round(speech),
        "gap_db": round(speech - loud[int(len(loud) * 0.1)]),
        "clipped_pct": round(100 * sum(abs(v) >= 32700 for v in x) / len(x), 2),
        "silent_pct": round(100 * (len(power) - len(loud)) / len(power)),
    }


def dictations(path: Path = WISPR) -> dict[str, Any]:
    """The newest dictations and a median for each mic. Never selects a column with words in it."""
    if not path.exists():
        return {"error": "Wispr Flow has no history on this Mac"}
    recent: list[dict[str, Any]] = []
    mics: dict[str, list[dict[str, float]]] = {}
    try:
        db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            for at, mic, audio in db.execute(
                "select timestamp, micDevice, audio from History where length(audio) > 0 order by timestamp desc limit 300"
            ):
                levels = measure(audio)
                if levels is None:
                    continue
                name = mic or "unknown"
                mics.setdefault(name, []).append(levels)
                if len(recent) < RECENT:
                    recent.append({"at": at, "mic": name, **levels})
        finally:
            db.close()
    except sqlite3.Error as e:
        return {"error": f"could not read Wispr Flow's history: {e}"}
    by_mic = {
        name: {
            "count": len(all_),
            **{
                k: round(statistics.median(m[k] for m in all_))
                for k in ("speech_db", "gap_db")
            },
        }
        for name, all_ in mics.items()
    }
    return {"recent": recent, "by_mic": by_mic}


def macos() -> dict[str, Any]:
    listed = run("mic", "list")
    lines = (listed or "").splitlines()
    default = next(
        (x[1:].replace("(external)", "").strip() for x in lines if x.startswith("*")),
        None,
    )
    volume = (
        run("osascript", "-e", "input volume of (get volume settings)") or ""
    ).strip()
    return {
        "default_mic": default,
        "input_volume": int(volume) if volume.isdigit() else None,
    }


def s70() -> dict[str, Any] | None:
    out = run("s70", "status", "--json")
    try:
        return json.loads(out) if out else None
    except ValueError:
        return None


def debugger(app: Path = DEBUGGER) -> dict[str, Any]:
    try:
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    except (OSError, plistlib.InvalidFileException):
        return {"installed": False}
    return {
        "installed": True,
        "commit": str(info.get("BugKitCommit", ""))[:7],
        "running": run("pgrep", "-x", "AudioDebugger") is not None,
    }


def same_mic(a: str, b: str) -> bool:
    """Wispr Flow writes "S70-RX-C (USB)" for macOS's "S70-RX-C", and "Built-in mic" for the MacBook's own."""
    if a.lower().startswith("built-in"):
        return "macbook" in b.lower() or "built-in" in b.lower()
    return a.split(" (")[0].strip().lower() == b.split(" (")[0].strip().lower()


def problems(
    mac: dict[str, Any], mic: dict[str, Any] | None, said: dict[str, Any]
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []

    def add(what: str, fix: str) -> None:
        out.append({"problem": what, "fix": fix})

    default = mac.get("default_mic")
    recent = said.get("recent") or []
    if mic:
        if mic.get("tx1_connected") and mic.get("tx1_muted"):
            add("the S70 is muted", "s70 mute off")
        if not mic.get("tx1_connected") and not mic.get("tx2_connected"):
            add("no S70 transmitter is connected", "turn the transmitter on")
        if mic.get("gain", 3) < 3:
            add(f"the S70's gain is {mic['gain']} of 3", "s70 optimal")
        if mic.get("tx1_connected") and not mic.get("tx1_nr"):
            add("the S70's noise reduction is off", "s70 optimal")
        if mic.get("nr_level") == 3 and mic.get("tx1_nr"):
            add(
                "the S70's strong noise reduction makes the voice quieter",
                "s70 optimal",
            )
    volume = mac.get("input_volume")
    if volume is not None and volume < 50:
        add(
            f"the Mac's input volume is {volume}",
            "raise it in System Settings › Sound › Input",
        )
    if recent:
        last = recent[0]
        if default and last["mic"] != "unknown" and not same_mic(last["mic"], default):
            add(
                f"Wispr Flow used {last['mic']}, macOS uses {default}",
                "pick the mic in Wispr Flow's settings",
            )
        if last["clipped_pct"] > CLIPPED_PCT:
            add(
                "the last dictation was too loud and clipped",
                "move the mic away or lower the gain",
            )
        elif last["speech_db"] < QUIET_DB:
            add(
                f"the last dictation was too quiet ({last['speech_db']} dB)",
                "move the mic closer, or raise the gain",
            )
        if last["gap_db"] < SMALL_GAP_DB:
            add(
                f"the voice is only {last['gap_db']} dB above the room",
                "move the mic closer, or find a quieter place",
            )
    return out


def main() -> int:
    mac, mic, said = macos(), s70(), dictations()
    report = {
        "problems": problems(mac, mic, said),
        "macos": mac,
        "s70": mic,
        "dictations": said,
        "audio_debugger": debugger(),
    }
    json.dump(report, sys.stdout, indent=2, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
