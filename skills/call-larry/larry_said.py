#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Wait for Larry's next answers in a call's thread, print them and exit. Run it in the background, and again after each.

    larry_said.py <thread> [--minutes 55]

What was already printed for the thread is remembered, so nothing is said twice. It prints nothing when time runs out.
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SEEN = Path.home() / "Library" / "Application Support" / "CallLarry" / "said"


def answers(thread: str) -> list[dict[str, Any]]:
    try:
        done = subprocess.run(
            ["larry", "replies", "--thread", thread],
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        return [m for m in json.loads(done.stdout) if m.get("author") == "larry"]
    except (subprocess.SubprocessError, json.JSONDecodeError):
        return []  # the Cockpit is away for a moment; the next look asks again


def fresh(thread: str) -> list[dict[str, Any]]:
    """Answers not printed before. They count as printed from now on."""
    kept = SEEN / f"{thread}.txt"
    before = set(kept.read_text().split()) if kept.is_file() else set()
    new = [m for m in answers(thread) if m["id"] not in before]
    if new:
        SEEN.mkdir(parents=True, exist_ok=True, mode=0o700)
        kept.write_text("\n".join(before | {m["id"] for m in new}) + "\n")
    return new


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("thread")
    parser.add_argument("--minutes", type=float, default=55)
    args = parser.parse_args()
    until = time.monotonic() + args.minutes * 60
    while time.monotonic() < until:
        if new := fresh(args.thread):
            print("\n\n---\n\n".join(m["text"] for m in new))
            return 0
        time.sleep(4)
    return 0


if __name__ == "__main__":
    sys.exit(main())
