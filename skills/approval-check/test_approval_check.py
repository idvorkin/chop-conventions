"""What the command promises whoever asks it: when in doubt it says "unsure", it never lifts the owner's yes for the few
things only the owner allows, and no key leaves the machine. Jev's own hit rate is measure.py's business."""

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import approval_check
import pytest

RULES = '{"id": "own-machines", "text": "Saving my own data on my own machines needs no yes."}'


@dataclass
class Cockpit:
    """A local Cockpit that gives one reply to everything and keeps what it was sent."""

    status: int = 200
    reply: dict[str, Any] = field(default_factory=dict)
    location: str = ""
    seen: list[tuple[str, str]] = field(default_factory=list)  # path, bearer


@pytest.fixture
def cockpit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Cockpit]:
    here = Cockpit()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            here.seen.append((self.path, self.headers.get("Authorization", "")))
            self.send_response(here.status)
            if here.location:
                self.send_header("Location", here.location)
            self.end_headers()
            self.wfile.write(json.dumps(here.reply).encode())

        do_GET = do_POST

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / "config.json").write_text(
        json.dumps({"url": f"http://127.0.0.1:{server.server_port}", "host": "test"})
    )
    (tmp_path / "token").write_text("machine-token")
    (tmp_path / "token").chmod(0o600)
    monkeypatch.setenv("MATE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("MATE_URL", raising=False)
    monkeypatch.delenv("MATE_TOKEN", raising=False)
    yield here
    server.shutdown()
    server.server_close()


def run(tmp_path: Path, capsys: pytest.CaptureFixture[str], ask: str) -> dict[str, Any]:
    (tmp_path / "ask.txt").write_text(ask)
    (tmp_path / "rules.jsonl").write_text(RULES)
    code = approval_check.main(
        ["--ask", str(tmp_path / "ask.txt"), "--rules", str(tmp_path / "rules.jsonl")]
    )
    assert code == 0
    return json.loads(capsys.readouterr().out)


def test_a_failed_answer_is_unsure(
    cockpit: Cockpit, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The ask for this command: "treats a low-confidence or failed answer as unsure".
    cockpit.reply = {
        "ok": True,
        "status": "failed",
        "answers": {},
        "error": "timeout",
    }
    got = run(tmp_path, capsys, "May I save your game on the hub?")
    assert cockpit.seen == [("/small-decisions/ask", "Bearer machine-token")]
    assert got["answer"] == "unsure"
    assert "timeout" in got["why"]


@pytest.mark.parametrize(
    "ask",
    [
        "Use this for the build? password: hunter2-hunter2",
        "The log says Authorization: Bearer abcdefghijklmnop1234 was refused. Try again?",
        "Add -----BEGIN OPENSSH PRIVATE KEY----- to the runner?",
    ],
)
def test_a_text_with_a_key_is_never_sent(
    cockpit: Cockpit, tmp_path: Path, capsys: pytest.CaptureFixture[str], ask: str
) -> None:
    # The owner's standing rule: no keys or passwords go to Jev.
    assert run(tmp_path, capsys, ask)["answer"] == "unsure"
    assert cockpit.seen == []


def test_the_machine_token_does_not_follow_a_redirect(
    cockpit: Cockpit, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The ask for this command: keys are used only where they already lie.
    cockpit.status, cockpit.location = 302, "/elsewhere"
    assert run(tmp_path, capsys, "May I save your game?")["answer"] == "unsure"
    assert [path for path, _ in cockpit.seen] == ["/small-decisions/ask"]
