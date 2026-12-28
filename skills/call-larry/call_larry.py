#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Get ready for a voice call: the right mic, a second listener, the screen shared, and Larry told on a new thread.

Prints one JSON object. Exit 0 when ready, 1 when Larry can't be reached or told (`ready` is false).
Every call gets a thread of its own, as a call placed from Context Grabber does: the last call's is never reused.
"""

import json
import platform
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

MESSAGE = """[Claude Code] **New voice call with Claude Code**, started {when} on {host}, in `{project}`.

Requests from this call come here, in this thread. Please answer with what earlier calls left open and is still not done: a few words and a link each, the most urgent first.
"""


def message(when: datetime, host: str, project: str) -> str:
    return MESSAGE.format(when=when.strftime("%-I:%M %p"), host=host, project=project)


def thread_of(reply: str) -> str | None:
    """The new thread's key in what `larry post` printed."""
    try:
        answer = json.loads(reply)
    except json.JSONDecodeError:
        return None
    thread = answer.get("thread") if isinstance(answer, dict) else None
    return thread if isinstance(thread, str) and thread else None


MIC = Path.home() / ".local" / "bin" / "mic"
EAR = str(Path(__file__).resolve().parent / "call_ear.py")
LIVE_CONTROL = "/Applications/Live Control.app/Contents/Helpers/live-control"


def run(args: list[str], text: str | None = None) -> tuple[bool, str]:
    if shutil.which(args[0]) is None:
        return False, f"{args[0]} is not installed"
    try:
        done = subprocess.run(
            args, input=text, capture_output=True, text=True, timeout=90, check=False
        )
    except subprocess.TimeoutExpired:
        return False, f"{args[0]} did not answer in 90 seconds"
    return done.returncode == 0, (
        done.stdout if done.returncode == 0 else done.stderr or done.stdout
    ).strip()


def switch_mic() -> tuple[bool, str]:
    """Use an external mic if there is one, building the switcher when it is missing or older than its source."""
    source = Path(__file__).resolve().parent / "mic.swift"
    if not MIC.is_file() or MIC.stat().st_mtime < source.stat().st_mtime:
        MIC.parent.mkdir(parents=True, exist_ok=True)
        # Built beside it, then moved: the login job may be running the old one.
        # ponytail: that job keeps the old one until the next login; `mic install` restarts it.
        fresh = MIC.with_name("mic.new")
        built, why = run(["swiftc", "-O", str(source), "-o", str(fresh)])
        if not built:
            return False, why
        fresh.replace(MIC)
    return run([str(MIC)])


def main() -> int:
    result: dict[str, object] = {"ready": False}
    # A problem with the mic, the listener or the screen is worth saying but doesn't stop a call.
    mic_ok, result["mic"] = switch_mic()
    result["mic_ok"] = mic_ok
    result["listener_ok"], result["listener"] = run([EAR, "start"])
    result["screen_ok"], result["screen"] = run([LIVE_CONTROL, "on", "--as", "Claude"])
    reached, answer = run(["larry", "threads", "--limit", "1"])
    result["larry"] = "reachable" if reached else answer
    if reached:
        text = message(datetime.now(), platform.node().split(".")[0], Path.cwd().name)
        told, answer = run(["larry", "post", "--no-queue"], text)
        result["thread"] = thread_of(answer) if told else None
        if not told:
            result["larry"] = answer
        elif result["thread"] is None:
            result["larry"] = "told, but the answer named no thread"
        result["ready"] = told
    print(json.dumps(result, indent=2))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
