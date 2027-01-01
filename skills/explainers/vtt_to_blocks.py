#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# dependencies = []
# ///
"""YouTube VTT captions -> timestamped ~30 s blocks for a transcript page.

    vtt_to_blocks.py raw/video.en.vtt transcript.md [--block 30]

YouTube auto-subs repeat each line across overlapping cues (the roll-up
effect); this drops a cue whose text is a prefix/suffix of the previous one,
then merges the rest into blocks of ~N seconds, each starting "[mm:ss] ".
Stdlib only.
"""

import argparse
import html
import re
import sys
from typing import Any

TS = re.compile(r"(\d+):(\d+):(\d+)\.(\d+) --> ")
TAG = re.compile(r"<[^>]+>")


def parse_vtt(path: str) -> list[tuple[int, str]]:
    cues: list[tuple[int, str]] = []
    last = ""
    for block in open(path, encoding="utf-8").read().split("\n\n"):
        m = TS.search(block)
        if not m:
            continue
        t = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        lines = [
            re.sub(r"\s+", " ", html.unescape(TAG.sub("", line))).strip()
            for line in block.split("\n")[1:]
        ]
        lines = [
            line
            for line in lines
            if line
            and "-->" not in line
            and not line.startswith(("WEBVTT", "Kind:", "Language:"))
        ]
        text = " ".join(lines)
        if not text:
            continue
        # Whole words only: "I" is not a repeat inside "It is".
        if last and f"{text} ".startswith(f"{last} "):
            text = text[len(last) :].strip()
        elif f" {last}".endswith(f" {text}"):
            continue
        if not text:
            continue
        cues.append((t, text))
        last = lines[-1] if lines else text
    return cues


def to_blocks(cues: list[tuple[int, str]], span: int) -> list[list[Any]]:
    # Each block is a mutable [start_seconds, text] pair.
    blocks: list[list[Any]] = []
    cur: list[Any] | None = None
    for t, txt in cues:
        if cur is None or t - cur[0] >= span:
            if cur:
                blocks.append(cur)
            cur = [t, txt]
        else:
            cur[1] += " " + txt
    if cur:
        blocks.append(cur)
    return blocks


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("vtt")
    ap.add_argument("out")
    ap.add_argument("--block", type=int, default=30, help="seconds per block")
    a = ap.parse_args()
    cues = parse_vtt(a.vtt)
    blocks = to_blocks(cues, a.block)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write("\n\n".join(f"[{t // 60:02d}:{t % 60:02d}] {txt}" for t, txt in blocks))
    words = sum(len(b[1].split()) for b in blocks)
    print(
        f"{len(cues)} cues -> {len(blocks)} blocks, {words} words -> {a.out}",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
