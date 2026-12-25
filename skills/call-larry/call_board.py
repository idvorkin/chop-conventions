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


def call_started() -> float | None:
    """The start of the call the listener is recording, for the page's clock; None when there is none."""
    import call_ear

    calls = sorted(call_ear.CALLS.glob("*/call.json"))
    return call_ear.call_started(calls[-1].parent) if calls else None


def main() -> int:
    board = cleaned(json.load(sys.stdin))
    now = datetime.now()
    board["machines"] = list(MACHINES.values())
    board["updated"] = now.timestamp()
    board["started"] = call_started()
    board["look"] = zlib.crc32(PAGE.read_bytes())
    FOLDER.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copyfile(PAGE, FOLDER / "index.html")
    fresh = FOLDER / "board.js.new"
    fresh.write_text(f"board({json.dumps(board)});\n")
    fresh.replace(FOLDER / "board.js")
    if "--open" in sys.argv[1:]:
        subprocess.run(["open", FOLDER / "index.html"], check=True)
    print(FOLDER / "index.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
