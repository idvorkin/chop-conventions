#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""A page in large type to look at during a voice call. Reads the whole board as JSON on stdin and shows it at once:

    {"now": "one short line", "you": [{"text": "…", "url": "https://…"}], "running": […], "done": […]}

An item can also have `"image": "/path/to/a/picture.png"`, shown under its text.
`"on"` says which machine works on it, with a small icon: `larry`, `mbp` (the MacBook Pro) or `here` (the Mac the call is on).
`you` and `running` are numbered in one series, so the caller can answer by number. `--open` opens the page.
The last board of each call is kept in the call's folder. `--send <thread>` posts the newest one to Larry; it reads nothing.
"""

import json
import shutil
import subprocess
import sys
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any

FOLDER = Path.home() / "Library" / "Application Support" / "CallLarry" / "board"
PAGE = Path(__file__).resolve().parent / "call_board.html"
PARTS = ("you", "running", "done")
MACHINES = {"here": "📞 This call", "larry": "🦝 Larry", "mbp": "💻 MBP"}


def shown_picture(picture: Path) -> str:
    """Copies a picture beside the page, named by its content so a changed one is loaded again. Returns the name."""
    name = f"{zlib.crc32(picture.read_bytes()):08x}{picture.suffix}"
    FOLDER.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copyfile(picture, FOLDER / name)
    return name


def cleaned(board: dict[str, Any]) -> dict[str, Any]:
    """The board with only what the page shows; a link must be a web address."""
    result: dict[str, Any] = {"now": str(board.get("now", ""))}
    for part in PARTS:
        result[part] = []
        for item in board.get(part, []):
            row = (
                {"text": item} if isinstance(item, str) else {"text": str(item["text"])}
            )
            url = "" if isinstance(item, str) else str(item.get("url", ""))
            if url.startswith(("https://", "http://")):
                row["url"] = url
            if not isinstance(item, str) and item.get("image"):
                row["image"] = shown_picture(Path(item["image"]).expanduser())
            if not isinstance(item, str) and item.get("on"):
                row["on"] = MACHINES[item["on"]]
            result[part].append(row)
    return result


def call_under_way() -> tuple[Path, float] | None:
    """The folder and the start of the call the listener is recording; None when there is none."""
    import call_ear

    calls = sorted(call_ear.CALLS.glob("*/call.json"))
    started = call_ear.call_started(calls[-1].parent) if calls else None
    return (calls[-1].parent, started) if started else None


def last_kept() -> Path | None:
    import call_ear

    kept = sorted(call_ear.CALLS.glob("*/board.json"))
    return kept[-1] if kept else None


def as_text(board: dict[str, Any], call: str) -> str:
    """The board as a message: what is left over comes first, for Larry to merge with earlier calls."""
    titles = {
        "you": "Needs the user",
        "running": "Still running",
        "done": "Done on this call",
    }
    lines = [
        f"[Claude Code] **What the call of {call} left behind.** Please keep it with the earlier calls, merge what is "
        "the same, and drop what is finished since. The next call asks for what is still open."
    ]
    for part, title in titles.items():
        lines += ["", f"**{title}: {len(board[part])}**"]
        for item in board[part]:
            where = f" ({item['on'].split(' ', 1)[1]})" if "on" in item else ""
            link = f" {item['url']}" if "url" in item else ""
            lines.append(f"- {item['text']}{where}{link}")
    return "\n".join(lines)


def send(thread: str) -> int:
    kept = last_kept()
    if kept is None:
        print("no call has a board to send", file=sys.stderr)
        return 1
    # The id names the call and what the board says, so a resend can't post twice but a later board can go too.
    text = as_text(json.loads(kept.read_text()), kept.parent.name)
    return subprocess.run(
        [
            "larry",
            "post",
            "--thread",
            thread,
            "--id",
            f"call-{kept.parent.name}-{zlib.crc32(text.encode()):08x}",
        ],
        input=text,
        text=True,
        check=False,
    ).returncode


def main() -> int:
    if sys.argv[1:2] == ["--send"]:
        return send(sys.argv[2])
    board = cleaned(json.load(sys.stdin))
    now = datetime.now()
    board["machines"] = list(MACHINES.values())
    board["updated"] = now.timestamp()
    call = call_under_way()
    board["started"] = call[1] if call else None
    board["look"] = zlib.crc32(PAGE.read_bytes())
    FOLDER.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copyfile(PAGE, FOLDER / "index.html")
    fresh = FOLDER / "board.js.new"
    fresh.write_text(f"board({json.dumps(board)});\n")
    fresh.replace(FOLDER / "board.js")
    if call:
        (call[0] / "board.json").write_text(
            json.dumps(board, indent=2, ensure_ascii=False)
        )
    if "--open" in sys.argv[1:]:
        subprocess.run(["open", FOLDER / "index.html"], check=True)
    print(FOLDER / "index.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
