"""The names macOS gives background items (asked for so that none is called "uv").

RECORDED pairs real launch items of a Mac on macOS 27.3.1 with the name macOS's own log
gave each (`backgroundtaskmanagementd`, "registerLaunchItem … name=uv"), home folder
renamed. The codesign answers are recorded too, with a made-up team.

Run from this directory: python3 -m unittest
"""

import json
import os
import plistlib
import shlex
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path

import md_names
from md_names import PoorName
from profiles import HostFacts, generic_findings

DOCTOR = "$HOME/gits/chop-conventions/skills/machine-doctor/tools/machine_doctor.py"
RECORDED = (
    # (label, ProgramArguments, macOS's name for it, what it really runs)
    (
        "com.cockpit.mate",
        "/opt/homebrew/bin/uv run --script /Users/me/.local/share/cockpit-mate/mate.py run".split(),
        "uv",
        "/Users/me/.local/share/cockpit-mate/mate.py",
    ),
    (
        "com.idvorkin.machine-doctor",
        [
            "/bin/sh",
            "-c",
            'alert="$HOME/.config/machine-doctor/alert"\n'
            '[ -x "$alert" ] && set -- --alert-cmd "\'$alert\'"\n'
            f'exec "{DOCTOR}" watch --interval 60 "$@" >>"$HOME/Library/Logs/machine-doctor.log" 2>&1',
        ],
        "sh",
        DOCTOR,
    ),
    (
        "com.idvorkin.ota-watch.bugkit",
        [
            "/bin/bash",
            "-c",
            'set -a; . "$HOME/.config/bug-kit/ota-watch.env"; set +a; '
            'cd "$HOME/gits/bug-kit" && exec scripts/ota-watch.sh "$HOME/gits/voice-keyboard"',
        ],
        "bash",
        "scripts/ota-watch.sh",
    ),
    (
        "com.idvorkin.top-four.sender",
        "/usr/bin/python3 /Users/me/.local/share/top-four/top-four-sender.py tick".split(),
        "python3",
        "/Users/me/.local/share/top-four/top-four-sender.py",
    ),
    (
        "com.idvorkin.pipeline-keep-awake",
        "/Users/me/gits/context-grabber/scripts/native/keep-awake.sh watch".split(),
        "keep-awake.sh",
        "/Users/me/gits/context-grabber/scripts/native/keep-awake.sh",
    ),
)
# Names that say what the item is: these must stay out of the list.
RECORDED_FINE = (
    ("com.asmvik.yabai", ["/opt/homebrew/bin/yabai"]),
    ("com.idvorkin.bug-listener", ["/Users/me/gits/bug-kit/listener/bug-listener"]),
    (
        "com.microsoft.EdgeUpdater.wake",
        ["/Users/me/Library/EdgeUpdater.app/Contents/MacOS/EdgeUpdater", "--wake-all"],
    ),
)
APP_ID, APP = "com.example.mate", "/Applications/Cockpit Mate.app"
SIGNED = """Executable=/Applications/Cockpit Mate.app/Contents/MacOS/mate.sh
Format=app bundle with Mach-O thin (arm64)
Signature size=4781
TeamIdentifier=ABCDE12345
Sealed Resources version=2 rules=13 files=12
"""
AD_HOC = """Executable=/opt/homebrew/Cellar/uv/0.13.10/bin/uv
CodeDirectory v=20400 size=249736 flags=0x20002(adhoc,linker-signed) hashes=7801+0
Signature=adhoc
TeamIdentifier=not set
"""
UNSIGNED = "/Users/me/mate.sh: code object is not signed at all\n"


class NamesTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def plist(self, label: str, args: Sequence[str], **more: object) -> str:
        path = self.dir / f"{label}.plist"
        body = {"Label": label, "ProgramArguments": args, **more}
        path.write_bytes(plistlib.dumps(body))
        return str(path)

    def names(
        self, signatures: dict[str, str] | None = None, app: str | None = APP
    ) -> list[PoorName]:
        def run(cmd: list[str]) -> str:
            if cmd[0] == "osascript":
                return json.dumps({APP_ID: app})
            return (signatures or {})[cmd[-1]]

        return md_names.read_names(run, (self.dir,))

    def test_items_carry_the_name_macos_recorded_and_say_what_they_run(self) -> None:
        for label, args, *_ in (*RECORDED, *RECORDED_FINE):
            self.plist(label, args)
        self.assertEqual(
            {i.label: (i.shown, i.runs) for i in self.names()},
            {label: (shown, runs) for label, _, shown, runs in RECORDED},
        )

    def test_an_app_of_the_same_team_gives_the_item_its_name(self) -> None:
        # (signature of the first program, where the app is, still flagged?)
        for program, app, flagged in (
            (SIGNED, APP, False),
            (UNSIGNED, APP, True),
            (AD_HOC, APP, True),
            (SIGNED.replace("ABCDE12345", "ZZZZZ99999"), APP, True),
            (SIGNED, None, True),  # not installed
        ):
            with self.subTest(program=program, app=app):
                self.plist(
                    "mate", ["/Users/me/mate.sh"], AssociatedBundleIdentifiers=APP_ID
                )
                found = self.names({"/Users/me/mate.sh": program, APP: SIGNED}, app)
                self.assertEqual([i.ignored_app for i in found], [APP_ID] * flagged)

    def test_uv_naming_an_app_it_does_not_belong_to_is_still_flagged(self) -> None:
        uv = "/opt/homebrew/bin/uv"
        self.plist(
            "mate", [uv, "run", "mate"], AssociatedBundleIdentifiers=["x", APP_ID]
        )
        [item] = self.names({uv: AD_HOC, APP: SIGNED})
        self.assertIn(
            "same team",
            md_names.one_line(item),
            "it must say why the key has no effect",
        )

    def test_what_a_launcher_runs(self) -> None:
        for command, runs in (
            ("/usr/bin/env -S uv run --script /x/doctor.py watch", "/x/doctor.py"),
            ("/usr/bin/env PORT=1 node server.js", "server.js"),
            ("python3.13 -m http.server 8000", "http.server"),
            ("uv run --with requests mate.py", "mate.py"),
            ("uv run mate --config /x/mate.json", "mate"),
            ("nice -n 19 /x/job", "/x/job"),
            ("uv run --with requests", ""),
            ("uv", ""),
        ):
            self.assertEqual(md_names.behind_launcher(command.split()), runs, command)
        for line, runs in (
            ("cd /x && ./job --now >/tmp/x.log 2>&1", "./job"),
            ("curl https://me:secret@example.com/ping", ""),
            ("while true; do /x/job; done", ""),
            ("echo it's", ""),
        ):
            for start in (["/bin/sh", "-c"], ["/usr/bin/env", "bash", "-lc"]):
                self.assertEqual(md_names.behind_launcher([*start, line]), runs, line)

    def test_an_item_that_does_not_tell_what_it_runs_points_to_its_plist(self) -> None:
        plist = self.plist("vague", ["/bin/sh", "-c", "while true; do x; done"])
        [item] = self.names()
        self.assertIn(plist, md_names.one_line(item))

    def test_the_fix_is_a_command_that_background_item_takes(self) -> None:
        """Asked for: the fix names the skill and its install command, not steps in words."""
        [line] = [x for x in md_names.HOW_TO.splitlines() if " install " in x]
        program, *args, _ = shlex.split(line)
        # Refused for its missing command, after the name and the plist were taken and
        # before anything is built or loaded.
        job = self.plist("mate", [])
        done = subprocess.run(
            [sys.executable, program, *args, job],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "HOME": str(self.dir)},
        )
        self.assertIn("put the whole command in ProgramArguments", done.stderr)

    def test_snapshot_warns_of_launchers_and_only_notes_script_names(self) -> None:
        for label, args, *_ in RECORDED:
            self.plist(label, args)
        found = generic_findings(HostFacts(poor_names=self.names()))
        self.assertEqual([f.severity for f in found], ["warn", "note"])
        warning, note = (f.message for f in found)
        self.assertIn("4 background items", warning)
        self.assertIn("uv: com.cockpit.mate", warning)
        self.assertIn("keep-awake.sh: com.idvorkin.pipeline-keep-awake", note)


if __name__ == "__main__":
    unittest.main()
