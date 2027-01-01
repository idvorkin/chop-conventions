#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# dependencies = []
# ///
"""Bring this skill and the apps a call uses up to date: the skill, the `larry` command and Live Control.

Prints one JSON object: `skill`, `larry` and `live_control`, each with a `state` (`current`, `updated`, or `behind` with
a `why`), and `ok`. Exit 0 when all are up to date, 1 when one is not. A checkout moves only forward, on its default
branch and with no changes of its own; Live Control is built and installed only when its code changed and nobody is
sharing the screen or the camera.
"""

import json
import os
import plistlib
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from call_usage import Parser

APP = Path("/Applications/Live Control.app")
LIVE_CONTROL = str(APP / "Contents" / "Helpers" / "live-control")
LIVE_CONTROL_REPO = Path(
    os.environ.get("LIVE_CONTROL_REPO", Path.home() / "gits" / "live-control")
)
# What Live Control is built from: a change to its docs is no reason to build it again.
BUILT_FROM = ["Sources", "Support", "Package.swift", "Package.resolved", "justfile"]

State = dict[str, str]


def run(args: list[str], timeout: int = 60) -> tuple[bool, str]:
    try:
        done = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except FileNotFoundError:
        return False, f"{args[0]} is not installed"
    except subprocess.TimeoutExpired:
        return False, f"{args[0]} did not finish in {timeout} seconds"
    ok = done.returncode == 0
    return ok, (done.stdout if ok else done.stderr or done.stdout).strip()


def behind(why: str) -> State:
    return {"state": "behind", "why": why}


def pull(inside: Path) -> State:
    """Fast-forward the checkout that holds `inside`."""
    git = ["git", "-C", str(inside)]
    # A fetch alone leaves origin/HEAD on the old name when the default branch is renamed.
    for step in (
        ["fetch", "--quiet", "origin"],
        ["remote", "set-head", "origin", "-a"],
    ):
        ok, why = run([*git, *step])
        if not ok:
            return behind(f"could not check: {why}")
    _, branch = run([*git, "branch", "--show-current"])
    _, default = run([*git, "rev-parse", "--abbrev-ref", "origin/HEAD"])
    if f"origin/{branch}" != default:
        return behind(f"{inside} is on {branch or 'no branch'}, not {default}")
    _, changes = run([*git, "status", "--porcelain", "--untracked-files=no"])
    if changes:
        return behind(f"{inside} has uncommitted changes")
    _, before = run([*git, "rev-parse", "HEAD"])
    ok, why = run([*git, "merge", "--ff-only", "--quiet", default])
    if not ok:
        return behind(why)
    _, after = run([*git, "rev-parse", "HEAD"])
    _, tip = run([*git, "rev-parse", default])
    if after != tip:
        return behind(f"{inside} has commits that are not on {default}")
    return {"state": "current" if before == after else "updated"}


def larry() -> State:
    command = shutil.which("larry")
    return (
        pull(Path(command).resolve().parent)
        if command
        else behind("larry is not installed")
    )


def installed_commit() -> str:
    try:
        with (APP / "Contents" / "Info.plist").open("rb") as f:
            return str(plistlib.load(f).get("BugKitCommit", ""))
    except OSError:
        return ""


def in_use() -> bool:
    """Someone shares the screen or the camera. An app that isn't running, or doesn't answer, is not in use."""
    return any(
        ok and not said.lower().startswith("off")
        for ok, said in (run([LIVE_CONTROL, "status"]), run([LIVE_CONTROL, "camera"]))
    )


def live_control() -> State:
    repo = LIVE_CONTROL_REPO
    if not repo.is_dir():
        return behind(f"no checkout at {repo}")
    pulled = pull(repo)
    if pulled["state"] == "behind":
        return pulled
    commit = installed_commit()
    same, _ = run(
        ["git", "-C", str(repo), "diff", "--quiet", commit, "HEAD", "--", *BUILT_FROM]
    )
    if commit and same:
        return {"state": "current"}
    # The build takes minutes, so sharing can start during it: ask before it and again before the app is replaced.
    # `install` builds too, but by then there is nothing left to compile.
    for recipe in ("app", "install"):
        if in_use():
            return behind("the screen or the camera is shared; run this again after")
        ok, why = run(["just", "-f", str(repo / "justfile"), recipe], timeout=900)
        if not ok:
            return behind(f"`just {recipe}` failed: {why[-400:]}")
    # The old app goes on running until it is opened again. -g keeps it out of the user's way.
    quit_app = str(repo / "scripts" / "quit-app.swift")
    for step in (["swift", quit_app, str(APP)], ["open", "-g", str(APP)]):
        ok, why = run(step)
        if not ok:
            return behind(f"installed, but the old one may still be running: {why}")
    return {"state": "updated"}


def main() -> int:
    Parser(__doc__).parse_args()
    with ThreadPoolExecutor() as pool:
        parts = {
            "skill": pool.submit(pull, Path(__file__).resolve().parent),
            "larry": pool.submit(larry),
            "live_control": pool.submit(live_control),
        }
        result: dict[str, object] = {
            name: part.result() for name, part in parts.items()
        }
    ok = all(part.result()["state"] != "behind" for part in parts.values())
    print(json.dumps({**result, "ok": ok}, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
