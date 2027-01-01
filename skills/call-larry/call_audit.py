#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# dependencies = []
# ///
"""How much the voice said on the newest call, so the next one can be shorter. Prints JSON: how many replies, their
words, how many were over the limit, the habits that make them long, the longest ones, and the ones that mostly repeat an earlier reply.

It reads this session's own transcript, where Claude Code keeps what both sides said. Nothing leaves this Mac.
"""

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from call_usage import Parser

PROJECTS = Path.home() / ".claude" / "projects"
SPOKEN = "Claude (voice):"
LIMIT = 20  # words in one reply: a short sentence and a question
HABITS = {  # what made replies long when 963 of them were scored
    "bundles news": r"\b(also|meanwhile|(two|three|four) (things|updates)|one more thing)\b",
    "says it's under way": r"\b(under way|still (being|checking|looking|pending|working))\b",
    "long acknowledgement": r"^(i'll (take care|add|check|ask)|let me|got it|sure|okay|understood)\b",
}
REPEAT = 0.6  # the share of a reply's longer words that one earlier reply already had


def replies(transcript: Path, since: float) -> list[tuple[float, str]]:
    """What the voice said from `since` on, oldest first."""
    found: dict[float, str] = {}
    for line in transcript.read_text().splitlines():
        if '"voice_call_talk"' not in line:
            continue
        entry = json.loads(line)
        if entry.get("subtype") != "voice_call_talk" or SPOKEN not in entry["content"]:
            continue
        at = datetime.fromisoformat(entry["origin"]["saidAt"]).timestamp()
        if at >= since:
            found[at] = entry["content"].split(SPOKEN, 1)[1].strip()
    return sorted(found.items())


def longer_words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{5,}", text.lower()))


def audit(said: list[tuple[float, str]]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = [
        {
            "at": f"{datetime.fromtimestamp(at):%H:%M:%S}",
            "words": len(text.split()),
            "text": text,
        }
        for at, text in said
    ]
    repeated: list[dict[str, Any]] = []
    for i, row in enumerate(rows):
        words = longer_words(row["text"])
        if len(words) < 6:
            continue
        for earlier in rows[:i]:
            if len(words & longer_words(earlier["text"])) / len(words) >= REPEAT:
                repeated.append(
                    {"at": row["at"], "repeats": earlier["at"], "words": row["words"]}
                )
                break
    total = sum(row["words"] for row in rows)
    return {
        "replies": len(rows),
        "words": total,
        "average": round(total / len(rows)) if rows else 0,
        "over_limit": sum(row["words"] > LIMIT for row in rows),
        "habits": {
            habit: sum(bool(re.search(found, row["text"], re.I)) for row in rows)
            for habit, found in HABITS.items()
        },
        "repeated": repeated,
        "longest": sorted(rows, key=lambda row: -row["words"])[:5],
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
    print(
        json.dumps(audit(replies(transcripts[0], since)), indent=2, ensure_ascii=False)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
