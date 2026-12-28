"""Unit tests for generate-tts.py.

The Gemini call is patched or goes to a local fake server, and ffmpeg is always
patched: no network, no paid request.
"""

import base64
import importlib.util
import json
import os
import sys
import threading
import wave
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

_SPEC = importlib.util.spec_from_file_location(
    "generate_tts", Path(__file__).resolve().parent / "generate-tts.py"
)
assert _SPEC is not None and _SPEC.loader is not None
tts = importlib.util.module_from_spec(_SPEC)
sys.modules["generate_tts"] = tts
_SPEC.loader.exec_module(tts)


@pytest.mark.parametrize(
    "line,expected",
    [
        ("GOOGLE_API_KEY=abc", ("GOOGLE_API_KEY", "abc")),
        ('GOOGLE_API_KEY="abc"', ("GOOGLE_API_KEY", "abc")),
        ("GOOGLE_API_KEY='abc'", ("GOOGLE_API_KEY", "abc")),
        ('export GOOGLE_API_KEY="a=b c"', ("GOOGLE_API_KEY", "a=b c")),
        ("  export   K = v  ", ("K", "v")),
        ('K="unbalanced', ("K", '"unbalanced')),
        ("exported=1", ("exported", "1")),
    ],
)
def test_parse_env_line(line: str, expected: tuple[str, str]) -> None:
    assert tts.parse_env_line(line) == expected


def test_load_env_strips_export_and_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    env.write_text('# c\nexport TTS_TEST_KEY_A="quoted"\nTTS_TEST_KEY_B=plain\n')
    monkeypatch.delenv("TTS_TEST_KEY_A", raising=False)
    monkeypatch.setenv("TTS_TEST_KEY_B", "already")
    tts.load_env(str(env))
    try:
        assert os.environ["TTS_TEST_KEY_A"] == "quoted"
        assert os.environ["TTS_TEST_KEY_B"] == "already"  # never overrides
    finally:
        os.environ.pop("TTS_TEST_KEY_A", None)


def _product(chain: str) -> float:
    total = 1.0
    for part in chain.split(","):
        step = float(part.removeprefix("atempo="))
        assert 0.5 <= step <= 2.0
        total *= step
    return total


@pytest.mark.parametrize("speed", [0.1, 0.25, 0.3, 0.5, 1.0, 1.8, 2.0, 3.0, 8.0, 100.0])
def test_atempo_chain_stays_in_band_and_multiplies_to_speed(speed: float) -> None:
    assert _product(tts.atempo_filter_chain(speed)) == pytest.approx(speed)


def test_atempo_chain_below_half_is_chained() -> None:
    assert tts.atempo_filter_chain(0.25) == "atempo=0.5,atempo=0.5"


@pytest.mark.parametrize(
    "bad", [0, -1, 0.05, 101, float("nan"), float("inf"), "2", None, True]
)
def test_validate_speed_rejects(bad: object) -> None:
    with pytest.raises(ValueError):
        tts.validate_speed(bad)


def test_generate_one_bad_speed_fails_before_api_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    monkeypatch.setattr(tts, "call_gemini_tts", lambda *a, **k: calls.append(a))
    job = tts.TTSJob(
        text="hi", output=str(tmp_path / "o.wav"), voice="Kore", speed=0.01
    )
    result = tts.generate_one(job, tts.Via.OPENROUTER, "http://unused.invalid", "key")
    assert result.success is False
    assert "speed" in result.error
    assert calls == []


def test_generate_one_reports_duration_after_speed_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rate = tts.DEFAULT_SAMPLE_RATE
    pcm = b"\x00\x00" * rate * 2  # 2.0s from the API

    def fake_speed(wav_path: str, speed: float) -> None:
        # Stand-in for ffmpeg: rewrite the file at 1/speed of its length.
        with wave.open(wav_path, "rb") as w:
            frames = w.readframes(w.getnframes())
        tts.pcm_to_wav(frames[: int(len(frames) / speed)], wav_path, rate)

    monkeypatch.setattr(tts, "call_gemini_tts", lambda *a, **k: (pcm, rate))
    monkeypatch.setattr(tts, "post_process_speed", fake_speed)
    out = str(tmp_path / "o.wav")
    job = tts.TTSJob(text="hi", output=out, voice="Kore", speed=2.0)
    result = tts.generate_one(job, tts.Via.OPENROUTER, "http://unused.invalid", "key")
    assert result.success is True
    assert tts.wav_duration_s(out) == 1.0
    assert "~1.0s" in capsys.readouterr().err


def test_batch_voice_is_the_default_for_jobs_without_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, str] = {}

    def fake_generate(job: Any, via: Any, api_url: str, api_key: str) -> Any:
        seen[Path(job.output).name] = job.voice
        return tts.TTSResult(
            output=job.output, success=True, error=None, duration_s=0.0
        )

    monkeypatch.delenv("GEMINI_VIA", raising=False)
    monkeypatch.setenv("OPEN_ROUTER_KEY", "unused")
    monkeypatch.setattr(tts, "generate_one", fake_generate)
    jobs = tmp_path / "lines.json"
    jobs.write_text(
        json.dumps(
            [
                {"text": "a", "output": str(tmp_path / "plain.wav")},
                {"text": "b", "output": str(tmp_path / "own.wav"), "voice": "Puck"},
            ]
        )
    )
    result = CliRunner().invoke(
        tts._build_app(), ["batch", str(jobs), "--voice", "Kore"]
    )
    assert result.exit_code == 0, result.output
    assert seen == {"plain.wav": "Kore", "own.wav": "Puck"}


class FakeServer(HTTPServer):
    """Answers every POST with `reply` and keeps what it was sent."""

    reply: tuple[int, str, bytes] = (200, "application/json", b"{}")

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.seen: list[tuple[dict[str, str], dict[str, Any]]] = []
        self.url = f"http://127.0.0.1:{self.server_port}/"


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        assert isinstance(self.server, FakeServer)
        body = self.rfile.read(int(self.headers["Content-Length"]))
        headers = {k.lower(): v for k, v in self.headers.items()}
        self.server.seen.append((headers, json.loads(body)))
        status, content_type, reply = self.server.reply
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def server() -> Iterator[FakeServer]:
    with FakeServer() as fake:
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        yield fake
        fake.shutdown()


PCM = b"\x01\x00" * 1000


def test_openrouter_call_is_pinned_and_returns_the_sound(server: FakeServer) -> None:
    server.reply = (200, "audio/pcm;rate=16000;channels=1", PCM)
    got = tts.call_gemini_tts("hi", "Kore", tts.Via.OPENROUTER, server.url, "or-key")
    assert got == (PCM, 16000)
    ((headers, body),) = server.seen
    assert headers["authorization"] == "Bearer or-key"
    assert "x-goog-api-key" not in headers
    assert (body["input"], body["voice"]) == ("hi", "Kore")
    assert body["response_format"] == "pcm"
    assert body["provider"] == {
        "zdr": True,
        "data_collection": "deny",
        "only": ["google-vertex/us-central1"],
        "allow_fallbacks": False,
    }


def test_openrouter_error_is_raised_and_not_retried_elsewhere(
    server: FakeServer,
) -> None:
    error = {"error": {"code": 402, "message": "Insufficient credits"}}
    server.reply = (402, "application/json", json.dumps(error).encode())
    with pytest.raises(tts.TTSError, match="Insufficient credits"):
        tts.call_gemini_tts("hi", "Kore", tts.Via.OPENROUTER, server.url, "k")
    assert len(server.seen) == 1


def test_openrouter_tiny_sound_is_an_error(server: FakeServer) -> None:
    server.reply = (200, "audio/pcm", b"\x00\x00")
    with pytest.raises(tts.TTSError, match="only 2 bytes"):
        tts.call_gemini_tts("hi", "Kore", tts.Via.OPENROUTER, server.url, "k")


def test_google_call_keeps_its_own_format(server: FakeServer) -> None:
    audio = {
        "mimeType": "audio/L16;codec=pcm;rate=24000",
        "data": base64.b64encode(PCM).decode(),
    }
    reply = {"candidates": [{"content": {"parts": [{"inlineData": audio}]}}]}
    server.reply = (200, "application/json", json.dumps(reply).encode())
    got = tts.call_gemini_tts("hi", "Kore", tts.Via.GOOGLE, server.url, "g-key")
    assert got == (PCM, 24000)
    ((headers, body),) = server.seen
    assert headers["x-goog-api-key"] == "g-key"
    assert "authorization" not in headers
    assert body["contents"] == [{"parts": [{"text": "hi"}]}]


def test_resolve_route(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OPEN_ROUTER_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "g")
    # Google's key being there is no reason to use Google.
    with pytest.raises(tts.TTSError, match="OPEN_ROUTER_KEY"):
        tts.resolve_route(tts.Via.OPENROUTER, None)
    monkeypatch.setenv("OPENROUTER_API_KEY", "o")
    assert tts.resolve_route(tts.Via.OPENROUTER, None) == (tts.OPENROUTER_URL, "o")
    assert tts.resolve_route(tts.Via.GOOGLE, None) == (tts.GOOGLE_URL, "g")
    assert tts.resolve_route(tts.Via.GOOGLE, "http://p/") == ("http://p/", "g")
    # OpenRouter's key goes to OpenRouter only.
    with pytest.raises(tts.TTSError, match="--via google"):
        tts.resolve_route(tts.Via.OPENROUTER, "http://p/")
