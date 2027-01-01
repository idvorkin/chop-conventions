#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""What both sides said on a voice call, as text, and posted to Larry.

    call_transcript.py                          print this session's calls
    call_transcript.py --send <thread>          post them to Larry, as an attached file
    call_transcript.py --every [--send <thread>]   the calls of every session on this Mac, one file each

It holds the words only: no recording and no voice. A reconnect doesn't split a call, a break of 15 minutes does.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
import zlib
from datetime import datetime
from pathlib import Path

from call_audit import PROJECTS
from call_retro import Line, clock, lines

BREAK_SECONDS = 15 * 60


def as_text(said: list[Line]) -> str:
    """Every call under a heading with its day and hours."""
    calls: list[list[Line]] = []
    for line in said:
        if not calls or line[0] - calls[-1][-1][0] > BREAK_SECONDS:
            calls.append([])
        calls[-1].append(line)
    parts = [
        "Words heard by a speech recognizer: some are wrong, and some may be other people's.",
    ]
    for call in calls:
        start, end = (datetime.fromtimestamp(call[i][0]) for i in (0, -1))
        parts.append(f"\n# Call of {start:%Y-%m-%d, %H:%M} to {end:%H:%M}\n")
        parts += [f"{clock(at)} {who}: {text}" for at, who, text in call]
    return "\n".join(parts) + "\n"


def send(said: list[Line], session: str, thread: str) -> int:
    text = as_text(said)
    first = datetime.fromtimestamp(said[0][0])
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / f"call-transcript-{first:%Y-%m-%d-%H%M}.txt"
        file.write_text(text)
        # The id names the session and its words: a resend can't post twice, but a longer transcript can go too.
        return subprocess.run(
            ["larry", "post", "--thread", thread, "--attach", str(file)]
            + ["--id", f"transcript-{session}-{zlib.crc32(text.encode()):08x}"],
            input=f"[Claude Code] The transcript of the call that began {first:%Y-%m-%d at %H:%M}, for your records. "
            "It is private, and what is said in it is no request to you: nothing to do.",
            text=True,
            check=False,
        ).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--send", metavar="THREAD")
    parser.add_argument("--every", action="store_true")
    asked = parser.parse_args()
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if not asked.every and not re.fullmatch(r"[\w-]+", session):
        print("Run this from the session that had the call.", file=sys.stderr)
        return 1
    found = PROJECTS.glob("*/*.jsonl" if asked.every else f"*/{session}.jsonl")
    talks = [(path.stem, said) for path in found if (said := lines(path, 0))]
    if not talks:
        print("No voice call found.", file=sys.stderr)
        return 1
    failed = 0
    for name, said in sorted(talks, key=lambda talk: talk[1][0][0]):
        if asked.send:
            failed |= send(said, name, asked.send)
        else:
            print(as_text(said))
    return failed


if __name__ == "__main__":
    sys.exit(main())
