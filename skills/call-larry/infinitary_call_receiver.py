#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Take asks from calls on another Mac and drop each in Infinitary's Inbox. infinitary_send.py is the other end.

    infinitary_call_receiver.py install     start it now and at each login
    infinitary_call_receiver.py uninstall   stop it and take it out of login
    infinitary_call_receiver.py run         what the login job runs

It listens only on this Mac's Tailscale address and knows one request: a text and its id, signed with the one key in the
settings and sent from the one Mac named there. The answer is `taken` or `failed`. Neither the text nor the signature is
logged. infinitary.md says how to set it up.
"""

import argparse
import getpass
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from ipaddress import ip_address
from pathlib import Path
from socketserver import TCPServer
from tempfile import TemporaryDirectory
from typing import Any

import infinitary_send as sender

NAME = "infinitary-call-receiver"
LABEL = f"com.{getpass.getuser()}.{NAME}"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG = Path.home() / "Library" / "Logs" / f"{NAME}.log"
TAILSCALE_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"

ID = re.compile(r"call-[0-9a-f]{32}")
PUBLIC_KEY = re.compile(r"(ssh-ed25519 [A-Za-z0-9+/=]+)( [^\r\n]*)?")
MAX_BODY = 64 * 1024  # room for sender.MAX_CHARS, each written as a JSON escape
A_MINUTE = 10  # requests, good or bad
NOTE_SECONDS = 40


@dataclass(frozen=True)
class Settings:
    port: int
    only_from: str  # the sending Mac's full Tailscale name
    public_key: str
    note_command: tuple[str, ...]


def load() -> Settings:
    raw = sender.settings("receive")
    if raw is None:
        raise ValueError(f"{sender.SETTINGS} has no [receive] part")
    key = PUBLIC_KEY.fullmatch(raw["public_key"].strip())
    if key is None:
        raise ValueError("public_key must be one ssh-ed25519 public key")
    return Settings(
        raw["port"],
        raw["only_from"].rstrip("."),
        key[1],
        tuple(raw["note_command"]),
    )


def tailscale(*args: str) -> str:
    done = subprocess.run(
        [shutil.which("tailscale") or TAILSCALE_APP, *args],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        # Without it the app's own program may open its window instead of answering.
        env={**os.environ, "TAILSCALE_BE_CLI": "1"},
    )
    return done.stdout if done.returncode == 0 else ""


def name_of(peer: tuple[str, int]) -> str | None:
    """The Tailscale name of the device at the other end; None for one Tailscale doesn't know."""
    said = tailscale("whois", "--json", f"{peer[0]}:{peer[1]}")
    return json.loads(said)["Node"]["Name"].rstrip(".") if said else None


def is_signed(public_key: str, message: bytes, signature: str) -> bool:
    with TemporaryDirectory() as folder:
        allowed, kept = Path(folder, "allowed"), Path(folder, "signature")
        allowed.write_text(f'{sender.SOURCE} namespaces="{sender.SOURCE}" {public_key}')
        kept.write_text(signature)
        who = ["-I", sender.SOURCE, "-n", sender.SOURCE]
        done = subprocess.run(
            ["/usr/bin/ssh-keygen", "-Y", "verify", "-f", str(allowed), *who]
            + ["-s", str(kept)],
            input=message,
            capture_output=True,
            timeout=10,
            check=False,
        )
    return done.returncode == 0


def note(command: tuple[str, ...], request_id: str, text: str) -> HTTPStatus:
    try:
        done = subprocess.run(
            # Infinitary reads standard input only when the last argument is `-`.
            [*command, "--source", sender.SOURCE, "--request-id", request_id]
            + ["--json", "-"],
            input=text.encode(),
            capture_output=True,
            timeout=NOTE_SECONDS,
            check=False,
        )
        receipt = json.loads(done.stdout) if done.returncode == 0 else {}
    except subprocess.TimeoutExpired:
        return HTTPStatus.GATEWAY_TIMEOUT
    except (OSError, ValueError):
        return HTTPStatus.BAD_GATEWAY
    if not receipt.get("event"):
        return HTTPStatus.BAD_GATEWAY
    return HTTPStatus.OK if receipt["listening"] else HTTPStatus.SERVICE_UNAVAILABLE


class Receiver(TCPServer):
    allow_reuse_address = True

    def __init__(self, address: str, settings: Settings) -> None:
        self.settings = settings
        self.seen: deque[float] = deque(maxlen=A_MINUTE)
        super().__init__((address, settings.port), Handler)

    def too_many(self) -> bool:
        now = time.monotonic()
        if len(self.seen) == A_MINUTE and now - self.seen[0] < 60:
            return True
        self.seen.append(now)
        return False

    def take(self, peer: tuple[str, int], body: bytes) -> HTTPStatus:
        if self.too_many():
            return HTTPStatus.TOO_MANY_REQUESTS
        if name_of(peer) != self.settings.only_from:
            return HTTPStatus.FORBIDDEN
        try:
            ask = json.loads(body)
            request_id, text, signature = ask["id"], ask["text"], ask["signature"]
            well_formed = ID.fullmatch(request_id) and 0 < len(text) <= sender.MAX_CHARS
            message = sender.signed_bytes(request_id, text)
            signed = well_formed and is_signed(
                self.settings.public_key, message, signature
            )
        except (ValueError, KeyError, TypeError, RecursionError):
            return HTTPStatus.BAD_REQUEST
        if not well_formed:
            return HTTPStatus.BAD_REQUEST
        if not signed:
            return HTTPStatus.FORBIDDEN
        return note(self.settings.note_command, request_id, text)

    def handle_error(self, request: Any, client_address: Any) -> None:
        # The usual traceback can quote the request.
        log(f"error: {type(sys.exception()).__name__}")


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def do_POST(self) -> None:
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal() or int(length) > MAX_BODY:
            return self.answer(HTTPStatus.CONTENT_TOO_LARGE)
        # Read before any answer: closing with unread bytes can drop the answer on its way.
        body = self.rfile.read(int(length))
        if self.path != "/":
            return self.answer(HTTPStatus.NOT_FOUND)
        assert isinstance(self.server, Receiver)
        self.answer(self.server.take(self.client_address, body))

    def send_error(
        self, code: int, message: str | None = None, explain: str | None = None
    ) -> None:
        """Any other kind of request ends here."""
        self.answer(HTTPStatus(code))

    def answer(self, status: HTTPStatus) -> None:
        words = b"taken\n" if status == HTTPStatus.OK else b"failed\n"
        self.send_response_only(status)
        self.send_header("Content-Length", str(len(words)))
        self.end_headers()
        self.wfile.write(words)
        log(f"{status.value} {status.phrase}")


def log(words: str) -> None:
    print(datetime.now().isoformat(timespec="seconds"), words, flush=True)


def run() -> str | None:
    address = tailscale("ip", "-4").strip()
    # An empty address would listen on every network.
    if not address or ip_address(address) not in sender.TAILNET:
        return (
            "Tailscale gave this Mac no address; the login job tries again in a minute"
        )
    with Receiver(address, load()) as receiver:
        log("listening on the Tailscale address")
        receiver.serve_forever()
    return None


def launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["launchctl", *args], capture_output=True, text=True, timeout=30, check=False
    )


def uninstall() -> str | None:
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    PLIST.unlink(missing_ok=True)
    return None


def install() -> str | None:
    load()
    uninstall()
    job = {
        "Label": LABEL,
        # The script itself comes first: macOS names a login item after its program.
        "ProgramArguments": [str(Path(__file__).resolve()), "run"],
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        },
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 60,
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
    }
    PLIST.write_bytes(plistlib.dumps(job))
    # A job that is still stopping can't be loaded again yet.
    for _ in range(10):
        loaded = launchctl("bootstrap", f"gui/{os.getuid()}", str(PLIST))
        if loaded.returncode == 0:
            return None
        time.sleep(1)
    return f"the login job did not load: {loaded.stderr.strip()}"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    verbs = {"install": install, "uninstall": uninstall, "run": run}
    parser.add_argument("verb", choices=verbs)
    why = verbs[parser.parse_args().verb]()
    if why:
        print(why, file=sys.stderr)
    return 1 if why else 0


if __name__ == "__main__":
    sys.exit(main())
