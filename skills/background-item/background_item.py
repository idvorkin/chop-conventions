#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# dependencies = []
# ///
"""Run a background item (a launch agent) under its own small signed app, so that macOS shows its real name.

    background_item.py install --name "Cockpit Mate" job.plist    start it now and at each login; `-` reads the plist
                                                                  from standard input
    background_item.py status [LABEL ...]                         JSON: what each item starts, and what is wrong
    background_item.py uninstall LABEL                            stop it, and remove its plist and app

job.plist is an ordinary launch agent plist whose ProgramArguments are the real command, uv or a script included.
SKILL.md says why it works this way.
"""

import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from xml.parsers.expat import ExpatError

LAUNCHER = Path(__file__).resolve().parent / "launcher.c"
APPS = Path.home() / "Applications" / "Background items"
AGENTS = Path.home() / "Library" / "LaunchAgents"
LAUNCH_SERVICES = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks"
    "/LaunchServices.framework/Support"
)
# Names that say what runs the item, not what it is.
RUNNERS = re.compile(r"(uvx?|python[\d.]*|node|sh|bash|zsh|env)", re.IGNORECASE)
LABEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
NAME = re.compile(r"[^\s./:][^/:\x00-\x1f]*")


class Refused(Exception):
    """Why an item was not installed or removed, in words for the person who asked."""


def tool(*args: str | Path) -> subprocess.CompletedProcess[str]:
    path = f"{os.environ.get('PATH', os.defpath)}:/usr/bin:/bin:{LAUNCH_SERVICES}"
    return subprocess.run(
        [str(arg) for arg in args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={**os.environ, "PATH": path},
    )


def must(*args: str | Path) -> str:
    done = tool(*args)
    if done.returncode:
        why = (done.stderr or done.stdout).strip()
        raise Refused(f"{args[0]} failed: {why}")
    return done.stdout


def plist_of(label: str) -> Path:
    if not LABEL.fullmatch(label):
        raise Refused(f"{label!r} is not a label such as com.example.item")
    return AGENTS / f"{label}.plist"


def program_of(app: Path) -> Path:
    return app / "Contents" / "MacOS" / app.stem


def label_of(app: Path) -> str | None:
    try:
        info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    except (OSError, plistlib.InvalidFileException, ExpatError):
        return None
    return info.get("CFBundleIdentifier")


def apps_of(label: str) -> list[Path]:
    return [app for app in APPS.glob("*.app") if label_of(app) == label]


def make_app(name: str, label: str) -> Path:
    """The item's app, built and signed only when the launcher, the name or the label changed."""
    app = APPS / f"{name}.app"
    if app.exists() and (owner := label_of(app)) != label:
        raise Refused(f"the name {name} is already used by {owner or app}")
    info = plistlib.dumps(
        {
            "CFBundleIdentifier": label,
            "CFBundleName": name,
            "CFBundleDisplayName": name,
            "CFBundleExecutable": name,
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": "1.0",
            "CFBundleVersion": "1",
            "LSMinimumSystemVersion": "14.0",
            "LSUIElement": True,
        }
    )
    stamp = hashlib.sha256(LAUNCHER.read_bytes() + info).hexdigest()
    kept = Path("Contents", "Resources", "source.sha256")
    if (app / kept).is_file() and (app / kept).read_text() == stamp:
        return app
    # No ad hoc signature instead: macOS takes the app's name only when a team signed both it and the program.
    found = must("security", "find-identity", "-v", "-p", "codesigning")
    identity = next(
        (line.split()[1] for line in found.splitlines() if "Apple Development" in line),
        None,
    )
    if identity is None:
        raise Refused(
            "this Mac has no Apple Development signature; build the item on one that has, "
            f"and copy its app to {app}"
        )
    APPS.mkdir(parents=True, exist_ok=True)
    # Built beside the old one and then swapped in, so a failure leaves the old one whole.
    with TemporaryDirectory(dir=APPS, prefix=".building-") as folder:
        fresh = Path(folder, app.name)
        (fresh / kept).parent.mkdir(parents=True)
        program_of(fresh).parent.mkdir()
        (fresh / "Contents" / "Info.plist").write_bytes(info)
        (fresh / kept).write_text(stamp)
        # An app built on a newer macOS must also start on the Mac it is copied to.
        minimum = "-mmacosx-version-min=14.0"
        must("clang", minimum, "-o", program_of(fresh), LAUNCHER)
        must("codesign", "--force", "--sign", identity, fresh)
        if app.exists():
            shutil.rmtree(app)
        fresh.rename(app)
    return app


def install(name: str, job: dict[str, Any]) -> None:
    """Run `job`, a launch agent plist as a dict, under an app called `name`: now and as its keys say."""
    if RUNNERS.fullmatch(name):
        raise Refused(f"{name} is what runs the item; name it after what it does")
    if not NAME.fullmatch(name) or name != name.strip():
        raise Refused(f"{name!r} can't be the name of an app")
    if "Program" in job or not job.get("ProgramArguments"):
        raise Refused("put the whole command in ProgramArguments, without Program")
    label = job.get("Label", "")
    plist = plist_of(label)
    # Everything that can fail comes before the running item is stopped.
    app = make_app(name, label)
    must("lsregister", "-f", app)
    named = {
        **job,
        "ProgramArguments": [str(program_of(app)), *job["ProgramArguments"]],
        "AssociatedBundleIdentifiers": label,
    }
    written = plistlib.dumps(named)
    domain = f"gui/{os.getuid()}"
    tool("launchctl", "bootout", f"{domain}/{label}")
    AGENTS.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(written)
    # An item that is still stopping can't be loaded again yet.
    for _ in range(10):
        loaded = tool("launchctl", "bootstrap", domain, plist)
        if loaded.returncode == 0:
            break
        time.sleep(1)
    else:
        raise Refused(f"{name} did not start: {loaded.stderr.strip()}")
    remove([old for old in apps_of(label) if old != app])


def uninstall(label: str) -> None:
    plist = plist_of(label)
    tool("launchctl", "bootout", f"gui/{os.getuid()}/{label}")
    plist.unlink(missing_ok=True)
    remove(apps_of(label))


def remove(apps: list[Path]) -> None:
    for app in apps:
        tool("lsregister", "-u", app)
        shutil.rmtree(app)


def status(label: str) -> dict[str, Any]:
    plist = plist_of(label)
    problems = []
    try:
        job = plistlib.loads(plist.read_bytes())
    except FileNotFoundError:
        return {"label": label, "starts": None, "problems": ["not installed"]}
    command = job.get("ProgramArguments") or []
    first = Path(job.get("Program") or command[0])
    app = next((app for app in apps_of(label) if program_of(app) == first), None)
    if app is None:
        problems.append("the plist does not start the item's own app")
    else:
        command = command[1:]
        if job.get("AssociatedBundleIdentifiers") not in (label, [label]):
            problems.append("the plist does not name the app's bundle id")
        signed = tool("codesign", "--verify", "--strict", app).returncode == 0
        about = tool("codesign", "-dv", app).stderr
        if not signed or not re.search(r"\bTeamIdentifier=(?!not set)", about):
            problems.append("the app is not signed by a team")
    if tool("launchctl", "print", f"gui/{os.getuid()}/{label}").returncode:
        problems.append("not loaded")
    return {
        "label": label,
        "starts": first.name,
        "command": command,
        "problems": problems,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    verbs = parser.add_subparsers(dest="verb", required=True)
    adding = verbs.add_parser("install")
    adding.add_argument("--name", required=True, help="the name macOS shows")
    adding.add_argument("job", help="a plist, or -")
    verbs.add_parser("status").add_argument("label", nargs="*")
    verbs.add_parser("uninstall").add_argument("label")
    asked = parser.parse_args()
    try:
        if asked.verb == "install":
            piped = asked.job == "-"
            raw = sys.stdin.buffer.read() if piped else Path(asked.job).read_bytes()
            install(asked.name, plistlib.loads(raw))
        elif asked.verb == "uninstall":
            uninstall(asked.label)
        else:
            ours = sorted(filter(None, map(label_of, APPS.glob("*.app"))))
            found = [status(label) for label in asked.label or ours]
            print(json.dumps(found, indent=2))
            return 1 if any(item["problems"] for item in found) else 0
    except (plistlib.InvalidFileException, ExpatError):
        print("that is not a plist", file=sys.stderr)
        return 1
    except (Refused, OSError) as why:
        print(why, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
