#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# dependencies = []
# ///
"""The raw material for a call's retro: each time the user may have been frustrated, corrected the call, repeated
themselves or didn't follow, with what the voice had just said, and how long questions waited. Prints JSON.

The words it looks for are hints: read the transcript around each one, and look for the ones it misses.
Nothing leaves this Mac.
"""

import json
import os
import re
import statistics
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from call_audit import PROJECTS
from call_usage import Parser

FRICTION = re.compile(
    r"\b(hold on|wait|sorry|say that again|what did i (tell|say)|i (already|did that)|never|stop|annoying|"
    r"are you sure|still|not what|that's not|i don't want|didn't i|did(n't| not) you)\b"
    r"|^(\w+, )?no\b",
    re.IGNORECASE,
)
# A reply that only fills the wait: the question is still open after it.
FILLER = re.compile(
    r"^(okay|ok|on it|got it|sure|great|noted|let me|i'll|adding|still|i'm (here|listening)|go (on|ahead)|take your)\b",
    re.IGNORECASE,
)
FILLER_WORDS = 8

Line = tuple[float, str, str]  # when, "User" or "Claude", the words


def lines(transcript: Path, since: float) -> list[Line]:
    """What both sides said from `since` on, oldest first."""
    found: dict[tuple[float, str], str] = {}
    for raw in transcript.read_text().splitlines():
        if '"voice_call_talk"' not in raw:
            continue
        entry = json.loads(raw)
        if entry.get("subtype") != "voice_call_talk":
            continue
        said = re.search(r"(User|Claude) \(voice\): (.*)", entry["content"], re.DOTALL)
        at = datetime.fromisoformat(entry["origin"]["saidAt"]).timestamp()
        if said and at >= since:
            found[at, said[1]] = said[2].strip()
    # At the same moment, the user's words come before the reply to them.
    return sorted(
        ((at, who, text) for (at, who), text in found.items()),
        key=lambda line: (line[0], line[1] == "Claude"),
    )


def is_filler(text: str) -> bool:
    return len(text.split()) <= FILLER_WORDS and bool(FILLER.match(text))


def clock(at: float) -> str:
    return f"{datetime.fromtimestamp(at):%H:%M:%S}"


def retro(said: list[Line]) -> dict[str, Any]:
    friction: list[dict[str, str]] = []
    waits: list[dict[str, Any]] = []
    voice = ""
    for i, (at, who, text) in enumerate(said):
        if who == "Claude":
            voice = text
            continue
        if FRICTION.search(text):
            friction.append({"at": clock(at), "user": text, "voice_before": voice})
        if text.endswith("?"):
            for later, speaker, reply in said[i + 1 :]:
                if speaker == "Claude" and not is_filler(reply):
                    waits.append(
                        {"at": clock(at), "seconds": round(later - at), "asked": text}
                    )
                    break
    replies = [text for _, who, text in said if who == "Claude"]
    return {
        "friction": friction,
        "questions": len(waits),
        "median_wait_seconds": round(statistics.median(w["seconds"] for w in waits))
        if waits
        else 0,
        "longest_waits": sorted(waits, key=lambda w: -w["seconds"])[:5],
        "replies": len(replies),
        "only_filler": sum(is_filler(text) for text in replies),
    }


def main() -> int:
    import call_ear

    Parser(__doc__).parse_args()
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    transcripts = list(PROJECTS.glob(f"*/{session}.jsonl")) if session else []
    if not transcripts:
        print(
            "No transcript: run this from the Claude Code session that had the call.",
            file=sys.stderr,
        )
        return 1
    # The folder is named by the call's start, in local time.
    since = datetime.strptime(call_ear.newest().name, "%Y-%m-%d-%H%M%S").timestamp()
    print(json.dumps(retro(lines(transcripts[0], since)), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
