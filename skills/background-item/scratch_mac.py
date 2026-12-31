"""A Mac for tests of an installer: a home folder of its own, and stand-ins for what would change the real one.

`launchctl`, `lsregister` and `security` are stand-ins. `codesign` signs without an identity, so no keychain is opened,
and says a made-up team did it.
"""

import os
import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Any

IDENTITY = "0123456789ABCDEF0123456789ABCDEF01234567"
COMMANDS = {
    "launchctl": """
loaded="$HOME/loaded"; mkdir -p "$loaded"
case $1 in
bootstrap) touch "$loaded/$(basename "$3" .plist)" ;;
bootout) rm "$loaded/$(basename "$2")" ;;
print) test -e "$loaded/$(basename "$2")" ;;
esac""",
    "lsregister": "",
    "security": 'cat "$HOME/identities"',
    "codesign": """
case $1 in
--force) exec /usr/bin/codesign --force --sign - "$4" ;;
-dv) echo TeamIdentifier=ABCDE12345 >&2 ;;
*) exec /usr/bin/codesign "$@" ;;
esac""",
    # What a script's first line starts: `uv run --script <script> ...`.
    "uv": f'shift 2; exec "{sys.executable}" "$@"',
}


class ScratchMac:
    def __init__(self, folder: Path) -> None:
        self.home = folder / "home"
        commands = folder / "commands"
        self.home.mkdir()
        commands.mkdir()
        for name, body in COMMANDS.items():
            path = commands / name
            path.write_text(f'#!/bin/sh\necho "{name} $*" >> "$HOME/calls"\n{body}\n')
            path.chmod(0o755)
        (self.home / "calls").touch()
        (self.home / "identities").write_text(
            f'  1) {IDENTITY} "Apple Development: Sam Example (ABCDE12345)"\n'
        )
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "CFFIXED_USER_HOME": str(self.home),  # Foundation doesn't read HOME
            "PATH": f"{commands}:{os.environ['PATH']}",
        }
        self.apps = self.home / "Applications" / "Background items"
        self.agents = self.home / "Library" / "LaunchAgents"

    def run(
        self, *args: str | Path, text: str = ""
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            args, input=text, env=self.env, capture_output=True, text=True, check=False
        )

    def calls(self, command: str) -> list[str]:
        lines = (self.home / "calls").read_text().splitlines()
        return [line for line in lines if line.startswith(command)]

    def loaded(self) -> list[str]:
        return sorted(path.name for path in (self.home / "loaded").glob("*"))

    def job(self, label: str) -> dict[str, Any]:
        return plistlib.loads((self.agents / f"{label}.plist").read_bytes())

    def bundle_id(self, name: str) -> str:
        info = self.apps / f"{name}.app" / "Contents" / "Info.plist"
        return plistlib.loads(info.read_bytes())["CFBundleIdentifier"]
