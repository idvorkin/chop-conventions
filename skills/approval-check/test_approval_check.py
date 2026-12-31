"""What the command promises whoever asks it: when in doubt it says "unsure", it never lifts the owner's yes for the few
things only the owner allows, and no key leaves the machine. Jev's own hit rate is measure.py's business.

test_replies.json holds five made-up drafts with what Jev (typesafe/jev-1.16) really answered to them. After a change to
a question they have to be asked again."""

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import approval_check
import pytest

REPLIES = json.loads((Path(__file__).parent / "test_replies.json").read_text())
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
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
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


def judged(name: str, **rule: bool) -> dict[str, Any]:
    """The answer to a recorded draft, with Jev's recorded replies."""
    case = REPLIES[name]
    return approval_check.check(
        case["ask"],
        [approval_check.Rule(**r, **rule) for r in case["rules"]],
        [],
        lambda state, questions: {q: case["replies"][q] for q in questions},
    )


@pytest.mark.parametrize(
    ("name", "answer", "rule"),
    [
        # The ask behind this command: a card asked for a yes that a newer rule had already made needless.
        ("saved-data", "not needed", "own-machines"),
        # A detail of wanted work, which a standing rule leaves to the assistant.
        ("page-split", "not needed", "plans-and-picks"),
        # The rule says "clean up as you see fit", but a yes to a deletion is never lifted on Jev's word.
        ("old-recordings", "unsure", "free-hand"),
        # The rule frees the step, but nobody asked for this work.
        ("new-app", "unsure", "free-hand"),
        # The ask for this command: "treats a low-confidence or failed answer as unsure".
        ("new-printer", "unsure", ""),
    ],
)
def test_the_answer_to_a_draft(name: str, answer: str, rule: str) -> None:
    got = judged(name)
    assert (got["answer"], got["rule"]) == (answer, rule)


def test_a_rule_without_the_owners_own_words_lifts_nothing() -> None:
    # The owner's standing rules mark such a rule "heard": false, and say that it is never a yes.
    assert judged("saved-data", heard=False)["answer"] == "unsure"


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
