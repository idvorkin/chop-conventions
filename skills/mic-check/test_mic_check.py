from __future__ import annotations

import array
import io
import json
import math
import sqlite3
import wave
from pathlib import Path

import mic_check as mc


def clip(voice: float, room: float, seconds: float = 2) -> bytes:
    """A tone at `voice` for the second half, at `room` for the first (both 0..1)."""
    n = int(16000 * seconds)
    x = array.array(
        "h",
        (
            int(32767 * (room if i < n / 2 else voice) * math.sin(i / 5))
            for i in range(n)
        ),
    )
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(x.tobytes())
    return out.getvalue()


def test_levels() -> None:
    good = mc.measure(clip(0.1, 0.001))
    assert (
        good
        and -25 < good["speech_db"] < -21
        and 35 <= good["gap_db"] <= 45
        and good["clipped_pct"] == 0
    )
    silent = mc.measure(clip(0.1, 0))
    assert silent and silent["silent_pct"] == 50
    assert mc.measure(clip(0, 0)) == {
        "speech_db": -96,
        "gap_db": 0,
        "clipped_pct": 0,
        "silent_pct": 100,
    }
    assert mc.measure(b"not a wav") is None and mc.measure(clip(0.1, 0.1, 0.2)) is None


def test_history_is_measured_and_its_words_never_leave(tmp_path: Path) -> None:
    path = tmp_path / "flow.sqlite"
    db = sqlite3.connect(path)
    db.execute(
        "create table History (timestamp text, micDevice text, audio blob, formattedText text)"
    )
    rows = [
        ("2026-12-27 09:00", "S70-RX-C (USB)", clip(0.01, 0.005)),
        ("2026-12-26 09:00", None, clip(0.1, 0.001)),
    ]
    db.executemany("insert into History values (?, ?, ?, 'a secret')", rows)
    db.commit()
    db.close()
    said = mc.dictations(path)
    assert [r["mic"] for r in said["recent"]] == ["S70-RX-C (USB)", "unknown"]
    assert said["by_mic"]["S70-RX-C (USB)"]["count"] == 1
    assert "secret" not in json.dumps(said)
    assert "error" in mc.dictations(tmp_path / "none.sqlite")


def test_the_morning_it_was_written() -> None:
    mac = {"default_mic": "S70-RX-C", "input_volume": 100}
    mic = {
        "tx1_connected": True,
        "tx1_muted": False,
        "tx1_nr": False,
        "nr_level": 2,
        "gain": 2,
    }
    last = {
        "mic": "S70-RX-C (USB)",
        "speech_db": -41,
        "gap_db": 8,
        "clipped_pct": 0.0,
        "silent_pct": 0,
    }
    found = [p["problem"] for p in mc.problems(mac, mic, {"recent": [last]})]
    assert (
        found[:2] == ["the S70's gain is 2 of 3", "the S70's noise reduction is off"]
        and len(found) == 4
    )
    fine = {**mic, "tx1_nr": True, "gain": 3}
    assert (
        mc.problems(mac, fine, {"recent": [{**last, "speech_db": -30, "gap_db": 25}]})
        == []
    )


def test_mic_names() -> None:
    assert mc.same_mic("Built-in mic (recommended)", "MacBook Air Microphone")
    assert mc.same_mic("S70-RX-C (USB)", "S70-RX-C") and not mc.same_mic(
        "Wireless  (USB)", "S70-RX-C"
    )


def test_without_the_tools(tmp_path: Path) -> None:
    assert (
        mc.problems(
            {"default_mic": None, "input_volume": None}, None, {"error": "none"}
        )
        == []
    )
    assert mc.debugger(tmp_path) == {"installed": False}
