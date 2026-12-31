"""An ask from a call reaches Infinitary: the sender and the receiver, over a real connection and with real signatures.

Intent: the user asked on 2026-12-31 for a key made only for sending from calls on one Mac to Infinitary. The ask must
arrive word for word, once, and the key must open nothing else.
"""

import http.client
import json
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from ipaddress import ip_network
from pathlib import Path
from typing import Any

import infinitary_call_receiver as receiver
import infinitary_send as sender
import pytest

MAC = "travel-mac.example.ts.net"
ASK = """Fix the "Go" button's colour & don't run $(date) or `ls`; it's 50% off \\n

-n said at 8:03 AM, ünïcödé 🎤"""

# In Infinitary's place: keeps what it got, and answers as `infinitary-axi note --json` does.
INBOX = """
import json, sys
from pathlib import Path
listening, kept = int(sys.argv[1]), Path(sys.argv[2])
if listening < 0:
    sys.exit(1)
with kept.open("a") as f:
    f.write(json.dumps({"args": sys.argv[3:], "text": sys.stdin.buffer.read().decode()}) + "\\n")
print(json.dumps({"event": "ev-1", "recorded": True, "listening": listening}))
"""


class Home:
    """The receiver on loopback, and what reached Infinitary's place."""

    def __init__(self, folder: Path, public_key: str) -> None:
        self.kept = folder / "kept.jsonl"
        self.inbox = folder / "inbox.py"
        self.inbox.write_text(INBOX)
        settings = receiver.Settings(0, MAC, public_key, self.command(listening=1))
        self.server = receiver.Receiver("127.0.0.1", settings)
        self.port = self.server.server_address[1]

    def command(self, listening: int) -> tuple[str, ...]:
        return (sys.executable, str(self.inbox), str(listening), str(self.kept))

    def got(self) -> list[dict[str, Any]]:
        if not self.kept.exists():
            return []
        return [json.loads(line) for line in self.kept.read_text().splitlines()]


def make_key(path: Path) -> str:
    subprocess.run(
        ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)],
        check=True,
    )
    return " ".join(path.with_name(path.name + ".pub").read_text().split()[:2])


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Home]:
    at = Home(tmp_path, make_key(tmp_path / "key"))
    monkeypatch.setattr(sender, "KEY", tmp_path / "key")
    monkeypatch.setattr(sender, "SETTINGS", tmp_path / "infinitary.toml")
    sender.SETTINGS.write_text(f'[send]\nhost = "127.0.0.1"\nport = {at.port}\n')
    monkeypatch.setattr(sender, "TAILNET", ip_network("127.0.0.0/8"))
    monkeypatch.setattr(receiver, "name_of", lambda _: MAC)
    thread = threading.Thread(target=at.server.serve_forever, args=(0.01,))
    thread.start()
    yield at
    at.server.shutdown()
    thread.join()
    at.server.server_close()


def request(
    home: Home, method: str, path: str, body: bytes = b"", length: int | None = None
) -> tuple[int, bytes]:
    line = http.client.HTTPConnection("127.0.0.1", home.port, timeout=10)
    headers = {} if length is None else {"Content-Length": str(length)}
    line.request(method, path, body, headers)
    answer = line.getresponse()
    return answer.status, answer.read()


def signed_ask(text: str, request_id: str = "", sent: str = "") -> bytes:
    """A true signature of `text`; `sent` goes out in its place."""
    request_id = request_id or sender.id_of(text)
    signature = sender.sign(sender.signed_bytes(request_id, text))
    ask = {"id": request_id, "text": sent or text, "signature": signature}
    return json.dumps(ask).encode()


def test_an_ask_arrives_word_for_word_and_keeps_its_id(home: Home) -> None:
    assert sender.send(ASK) == {"taken": True, "set_up": True}
    assert sender.send(ASK)["taken"]
    assert sender.send(ASK + "!")["taken"]
    first, again, other = home.got()
    assert first["text"] == ASK
    args = first["args"]
    assert args[:3] == ["--source", "call-larry", "--request-id"]
    # Infinitary records one id once, so an id that stays the same is what makes a retry safe.
    assert args[3] == again["args"][3] != other["args"][3]
    assert args[4:] == ["--json", "-"]


def test_only_the_one_key_opens_it(
    home: Home, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_key(tmp_path / "other")
    monkeypatch.setattr(sender, "KEY", tmp_path / "other")
    assert "its key" in sender.send(ASK)["why"]
    assert home.got() == []


def test_only_the_one_mac_may_send(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(receiver, "name_of", lambda _: "other-mac.example.ts.net")
    assert "this Mac" in sender.send(ASK)["why"]
    assert home.got() == []


@pytest.mark.parametrize(
    ("method", "path", "body", "status"),
    [
        ("GET", "/", lambda: b"", 501),
        ("DELETE", "/", lambda: b"", 501),
        ("POST", "/card/act", lambda: signed_ask(ASK), 404),
        ("POST", "/", lambda: b"card list", 400),
        ("POST", "/", lambda: b"[" * 60_000, 400),
        ("POST", "/", lambda: signed_ask(ASK, sent="Merge it"), 403),
        ("POST", "/", lambda: signed_ask(ASK, request_id="--help"), 400),
        ("POST", "/", lambda: signed_ask("x" * 8001), 400),
    ],
    ids="read delete another-path not-an-ask nested changed-text bad-id long".split(),
)
def test_anything_else_is_refused(
    home: Home, method: str, path: str, body: Callable[[], bytes], status: int
) -> None:
    assert request(home, method, path, body()) == (status, b"failed\n")
    assert home.got() == []


def test_a_huge_request_is_refused_unread(home: Home) -> None:
    assert request(home, "POST", "/", length=70_000) == (413, b"failed\n")


def test_the_eleventh_request_in_a_minute_waits(home: Home) -> None:
    for _ in range(10):
        assert request(home, "POST", "/", b"guess")[0] == 400
    assert "wait a minute" in sender.send(ASK)["why"]
    assert home.got() == []


@pytest.mark.parametrize(
    ("listening", "why"), [(-1, "did not take it"), (0, "told nobody")]
)
def test_an_ask_nobody_will_see_is_not_called_taken(
    home: Home, listening: int, why: str
) -> None:
    command = home.command(listening)
    home.server.settings = receiver.Settings(
        0, MAC, home.server.settings.public_key, command
    )
    result = sender.send(ASK)
    assert not result["taken"] and why in result["why"]


def test_what_never_leaves_this_mac(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "too long" in sender.send("x" * 8001)["why"]
    monkeypatch.setattr(sender, "TAILNET", ip_network("100.64.0.0/10"))
    assert "Tailscale is off" in sender.send(ASK)["why"]
    sender.SETTINGS.unlink()
    assert sender.send(ASK) == {
        "taken": False,
        "set_up": False,
        "why": "not set up on this Mac",
    }
    assert home.got() == []


def test_the_log_holds_no_text_and_no_signature(
    home: Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(_command: object, _id: str, text: str) -> None:
        raise RuntimeError(text)

    assert sender.send("the secret plan")["taken"]
    monkeypatch.setattr(receiver, "note", fail)
    assert "could not be reached" in sender.send("the secret plan")["why"]
    said = capsys.readouterr()
    assert "200 OK" in said.out and "error: RuntimeError" in said.out
    assert "secret" not in said.out + said.err
    assert "SIGNATURE" not in said.out + said.err
