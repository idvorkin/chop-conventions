import json
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_ear  # noqa: E402


def track(*parts: tuple[float, float]) -> "np.ndarray":
    """Tones and silences: (seconds, loudness)."""
    return np.concatenate(
        [
            np.sin(np.arange(int(s * call_ear.RATE)) * 0.1).astype(np.float32) * loud
            for s, loud in parts
        ]
    )


def test_a_short_pause_stays_in_one_utterance_and_a_long_one_splits() -> None:
    you = track((1, 0), (2, 0.2), (0.4, 0), (1, 0.2), (2, 0), (1, 0.2), (1, 0))
    assert call_ear.utterances(you, track((8.4, 0))) == [(10, 44), (64, 74)]


def test_what_the_call_itself_was_saying_is_not_the_callers() -> None:
    you = track((3, 0.2), (2, 0), (2, 0.2))
    claude = track((3, 0.2), (4, 0))
    assert call_ear.utterances(you, claude) == [(50, 70)]


def test_too_little_speech_gets_no_guess() -> None:
    def never(_: "np.ndarray") -> "np.ndarray":
        raise AssertionError("scored a clip that is too short")

    assert call_ear.judge(track((1, 0.2)), never, np.ones(2)) == {"voice": "too_short"}


@pytest.mark.parametrize(
    ("vector", "mark"), [([1.0, 0.0], "principal"), ([0.0, 1.0], "unsure")]
)
def test_the_mark_follows_the_match(vector: list[float], mark: str) -> None:
    said = call_ear.judge(
        track((2, 0.2)), lambda _: np.array(vector), np.array([1.0, 0.0])
    )
    assert said["voice"] == mark


@pytest.mark.parametrize(
    ("room", "loud", "wrong"),
    [(0.001, 0.2, []), (0.05, 0.2, ["noisy"]), (0.001, 1.5, ["clipped"])],
)
def test_noise_and_clipping_are_named(
    room: float, loud: float, wrong: list[str]
) -> None:
    said = np.clip(track((2, loud)), -1, 1)
    assert call_ear.sound_problems(said, room)[1] == wrong


def test_pitch_of_a_steady_voice() -> None:
    at = np.arange(2 * call_ear.RATE) / call_ear.RATE
    voice = sum(np.sin(2 * np.pi * 120 * n * at) / n for n in range(1, 6)) * 0.1
    assert call_ear.pitch(voice.astype(np.float32)) == pytest.approx(120, rel=0.02)


@pytest.mark.parametrize(
    ("level", "hz", "pushing"),
    [(-20.0, 140.0, True), (-20.0, 110.0, False), (-26.0, 140.0, False)],
)
def test_pushing_needs_both_louder_and_higher(
    level: float, hz: float, pushing: bool
) -> None:
    calm = {"speech_s": 3.0, "level_db": -26.0, "pitch_hz": 110.0}
    late = {"speech_s": 3.0, "level_db": level, "pitch_hz": hz}
    assert call_ear.effort([calm] * 6 + [late] * 3)["pushing"] is pushing


def test_a_short_call_says_nothing_about_the_voice() -> None:
    assert call_ear.effort([])["pushing"] is None


def test_a_nudge_comes_at_the_next_mark_and_changes_each_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0 + 19 * 60]
    monkeypatch.setattr(call_ear.time, "time", lambda: now[0])
    monkeypatch.setattr(
        call_ear.time, "sleep", lambda s: now.__setitem__(0, now[0] + s)
    )
    monkeypatch.setattr(call_ear, "call_started", lambda _: 1000.0)
    first, second = call_ear.nudge(Path()), call_ear.nudge(Path())
    assert (first["call_minutes"], second["call_minutes"]) == (20, 40)
    assert first["suggest"] != second["suggest"]


def test_no_nudge_after_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(call_ear, "call_started", lambda _: None)
    assert call_ear.nudge(Path())["call_over"]


def test_a_voice_from_elsewhere_is_kept_private_and_only_from_the_same_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(call_ear, "VOICE", tmp_path / "kept" / "voice.json")
    given = tmp_path / "given.json"
    given.write_text(json.dumps({"model": "another", "vector": [3, 4]}))
    with pytest.raises(SystemExit):
        call_ear.adopt(given)
    given.write_text(json.dumps({"model": call_ear.MODEL_SHA256, "vector": [3, 4]}))
    call_ear.adopt(given)
    assert json.loads(call_ear.VOICE.read_text())["vector"] == pytest.approx([0.6, 0.8])
    assert call_ear.VOICE.stat().st_mode & 0o077 == 0
