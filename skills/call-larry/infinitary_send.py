#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# dependencies = []
# ///
"""Send one ask from a call to Infinitary. The text comes on standard input:

    infinitary_send.py <<'END_OF_ASK'
    <the user's exact words>

    <the time, and one line of context>
    END_OF_ASK

Prints one JSON object: `taken`, `set_up`, and `why` when it wasn't taken. Exit 0 when taken, 1 when not. The same text
always gets the same request id, so sending it again never makes a second event. infinitary.md says how to set it up.
"""

import hashlib
import http.client
import json
import subprocess
import sys
import tomllib
from http import HTTPStatus
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Any

from call_usage import Parser

FOLDER = Path.home() / ".config" / "call-larry"
SETTINGS = FOLDER / "infinitary.toml"
KEY = FOLDER / "infinitary_key"
# The name in the Inbox, and what a signature is for: one made for anything else is refused.
SOURCE = "call-larry"
MAX_CHARS = 8000
# Every Tailscale address. Outside it the text would travel unencrypted.
TAILNET = ip_network("100.64.0.0/10")
CONNECT_SECONDS = 10
ANSWER_SECONDS = 60  # longer than the receiver waits for Infinitary

WHY: dict[int, str] = {
    HTTPStatus.FORBIDDEN: "the receiver refused it: this Mac or its key is not the one it knows",
    HTTPStatus.TOO_MANY_REQUESTS: "too many asks in one minute; wait a minute",
    HTTPStatus.BAD_GATEWAY: "the receiver has it, but Infinitary did not take it",
    HTTPStatus.SERVICE_UNAVAILABLE: "Infinitary saved it but told nobody: the rule on its Inbox is off",
    HTTPStatus.GATEWAY_TIMEOUT: "Infinitary did not answer in time, so it may have it; the same text can be sent again",
}


def id_of(text: str) -> str:
    return "call-" + hashlib.sha256(text.encode()).hexdigest()[:32]


def signed_bytes(request_id: str, text: str) -> bytes:
    """What the signature covers. An id holds no newline, so no other id and text give the same bytes."""
    return f"{request_id}\n{text}".encode()


def settings(part: str) -> dict[str, Any] | None:
    """One table of the settings file: `send` on the Mac with the calls, `receive` on the other. None: not set up."""
    try:
        return tomllib.loads(SETTINGS.read_text()).get(part)
    except FileNotFoundError:
        return None


def sign(message: bytes) -> str:
    done = subprocess.run(
        ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(KEY), "-n", SOURCE],
        input=message,
        capture_output=True,
        timeout=10,
        check=False,
    )
    if done.returncode:
        raise OSError("the key could not sign it")
    return done.stdout.decode()


def post(host: str, port: int, body: bytes) -> int:
    line = http.client.HTTPConnection(host, port, timeout=CONNECT_SECONDS)
    try:
        line.connect()
        for end in (line.sock.getsockname(), line.sock.getpeername()):
            if ip_address(end[0]) not in TAILNET:
                raise OSError("Tailscale is off, or the address is not a Tailscale one")
        line.sock.settimeout(ANSWER_SECONDS)
        line.request("POST", "/", body)
        return line.getresponse().status
    finally:
        line.close()


def send(text: str) -> dict[str, Any]:
    to = settings("send")
    if to is None:
        return {"taken": False, "set_up": False, "why": "not set up on this Mac"}
    failed = {"taken": False, "set_up": True}
    if not text:
        return failed | {"why": "there is no text"}
    if len(text) > MAX_CHARS:
        return failed | {
            "why": f"{len(text)} characters is too long; the limit is {MAX_CHARS}"
        }
    ask = {"id": id_of(text), "text": text}
    try:
        ask["signature"] = sign(signed_bytes(ask["id"], text))
        status = post(to["host"], to["port"], json.dumps(ask).encode())
    except TimeoutError:
        return failed | {
            "why": "no answer in time, so it may have arrived; the same text can be sent again"
        }
    except (OSError, http.client.HTTPException, subprocess.TimeoutExpired) as error:
        return failed | {"why": f"the receiver could not be reached: {error}"}
    if status == HTTPStatus.OK:
        return {"taken": True, "set_up": True}
    return failed | {"why": WHY.get(status, f"the receiver answered {status}")}


def main() -> int:
    Parser(__doc__).parse_args()
    result = send(sys.stdin.buffer.read().decode(errors="replace").strip())
    print(json.dumps(result))
    return 0 if result["taken"] else 1


if __name__ == "__main__":
    sys.exit(main())
