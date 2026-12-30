"""Crash reports in the health check and the recorder.

Intent (owner's ask, December 2026): with macOS's crash pop-ups off, the doctor and
the recorder still say which program crashed, from where, how often and when; a
program that keeps crashing stands out; tests' and agents' programs are told apart
from installed ones; nothing private is kept; nobody gets a new notice.

The reports are real ones from a busy Mac, cut to the fields that are read, plus a
few longer fields that must never be kept. No test reads the real report folders.

Run from this directory: python3 -m unittest
"""

import contextlib
import dataclasses
import io
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import machine_doctor as md
import md_crash
import md_store as store
from md_crash import APP, TEST, CrashGroup, CrashReader, group, parse_report
from profiles import PROFILES, HostFacts

try:
    from typer.testing import CliRunner
except ImportError:  # system python3; `just test` runs with typer
    CliRunner = None

ITERM = ("iTerm2", "com.googlecode.iterm2")
AGENTS = ("Infinitary Background", "com.getinfinitary.infinitary.work")
SIM = (
    "SimulatorTrampoline",
    "com.apple.CoreSimulator.SimDevice.350CD880-75C6-4C25-B815-78EA2720B344",
)
XCTEST = (
    "/Applications/Xcode.app/Contents/Developer/Platforms/MacOSX.platform/Developer"
    "/Library/Xcode/Agents/xctest"
)
CHROME = (
    "/Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Framework.framework"
    "/Versions/159.0.8154.113/Helpers/Google Chrome Helper.app/Contents/MacOS/Google Chrome Helper"
)
INFINITARY = "/Users/USER/Library/Application Support/infinitary/*/"
EZA = "/opt/homebrew/*/eza"
LOST_LIBRARY = {
    "namespace": "DYLD",
    "indicator": "Library missing",
    "reasons": [
        "Library not loaded: /opt/homebrew/*/libllhttp.9.4.dylib",
        "Referenced from: <ACAFFC77> /opt/homebrew/*/libgit2.1.9.7.dylib",
    ],
}
PRIVATE = "private words the program wrote"


def stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M:%S.%f %z")


def report(
    path: str,
    by: tuple[str | None, str] = ITERM,
    *,
    parent: str = "Exited process",
    platform: int = 1,
    version: str = "",
    ts: float = 1798250959.9995,
    termination: dict | None = None,
) -> str:
    """The text of an .ips file: one line about the report, then the report."""
    name = path.rsplit("/", 1)[-1]
    head = {
        "app_name": name,
        "timestamp": stamp(ts),
        "app_version": version,
        "platform": platform,
        "bug_type": "309",
    }
    body = {
        "captureTime": stamp(ts),
        "procLaunch": stamp(ts - 0.055),
        "procName": name,
        "procPath": path,
        "parentProc": parent,
        "responsibleProc": by[0],
        "coalitionName": by[1],
        "exception": {"type": "EXC_CRASH", "signal": "SIGABRT"},
        "termination": termination or {"indicator": "Abort trap: 6"},
        "asi": {"libsystem_c.dylib": [PRIVATE]},
        "threads": [{"threadState": {"x": [{"value": 1, "description": PRIVATE}]}}],
    }
    return json.dumps(head) + "\n" + json.dumps(body, indent=2)


def origin(text: str, installed: frozenset[str] = frozenset()) -> str:
    crash = parse_report(text, installed)
    assert crash
    return crash.origin


class TestOrigin(unittest.TestCase):
    def test_programs_in_use(self) -> None:
        for name, text in {
            "Homebrew tool in a terminal": report(EZA),
            "part of macOS": report("/usr/bin/say", parent="python"),
            "browser": report(CHROME, ("Google Chrome", "com.google.Chrome")),
            "the agent runner itself": report(
                INFINITARY + "Infinitary.app/Contents/MacOS/Infinitary", AGENTS
            ),
            "app opened right after download": report(
                "/private/var/folders/*/Foo.app/Contents/MacOS/Foo", (None, "com.foo")
            ),
        }.items():
            with self.subTest(name):
                self.assertEqual(origin(text), APP)

    def test_programs_of_tests_and_agents(self) -> None:
        for name, text in {
            "simulator": report("/Volumes/VOLUME/*/swcd", SIM, platform=7),
            "simulator tool run in a terminal": report(
                "/Volumes/VOLUME/*/vmmap", platform=7
            ),
            "unit tests": report(XCTEST, parent="swift-test"),
            "test browser": report(INFINITARY + "chrome-headless-shell", AGENTS),
            "installed browser run by an agent": report(CHROME, AGENTS),
            "Homebrew tool run by an agent": report(
                EZA, ("no-mistakes", "com.kunchenguid.no-mistakes.daemon.4d8aa0ed")
            ),
            "shell of an agent in a terminal": report("/bin/zsh", parent="claude"),
            "scratch build": report("/private/tmp/*/a"),
            "test app an agent built": report(
                INFINITARY + "Crash Popup Test.app/Contents/MacOS/Crash Popup Test",
                (None, "com.example.crash-popup-test"),
            ),
        }.items():
            with self.subTest(name):
                self.assertEqual(origin(text), TEST)

    def test_program_under_home_counts_as_in_use_only_when_installed(self) -> None:
        """macOS writes ~/.cargo/bin/x and ~/src/x/build/x alike: /Users/USER/*/x."""
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir, jobs = Path(tmp, "bin"), Path(tmp, "LaunchAgents")
            bin_dir.mkdir()
            jobs.mkdir()
            (bin_dir / "rmux_helper").touch()
            (jobs / "com.example.listener.plist").touch()
            with (
                mock.patch.object(md_crash, "HOME_PROGRAM_DIRS", (bin_dir,)),
                mock.patch.object(md_crash, "LAUNCH_AGENTS", jobs),
            ):
                installed = md_crash.installed_at_home()
        job = (None, "com.example.listener")
        self.assertEqual(origin(report("/Users/USER/*/rmux_helper"), installed), APP)
        self.assertEqual(origin(report("/Users/USER/*/serve", job), installed), APP)
        self.assertEqual(origin(report("/Users/USER/*/mkdraw"), installed), TEST)


class TestReport(unittest.TestCase):
    def test_keeps_only_name_path_version_times_reason_and_origin(self) -> None:
        crash = parse_report(
            report(EZA, version="0.23", termination=LOST_LIBRARY), frozenset()
        )
        assert crash
        self.assertEqual(
            dataclasses.asdict(crash),
            {
                "ts": 1798250959.9995,
                "started": 1798250959.9445,
                "name": "eza",
                "path": "/opt/homebrew/*/eza",
                "version": "0.23",
                "reason": "Library missing: libllhttp.9.4.dylib",
                "origin": APP,
            },
        )


class FolderTest(unittest.TestCase):
    """A report folder and a database that stand in for the real ones."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name, "DiagnosticReports")
        self.dir.mkdir()
        self.db = str(Path(tmp.name, "samples.db"))
        patch = mock.patch.object(md_crash, "REPORT_DIRS", (self.dir,))
        patch.start()
        self.addCleanup(patch.stop)

    def add(self, name: str, text: str) -> Path:
        path = self.dir / f"{name}.ips"
        path.write_text(text)
        return path

    def add_eza(self, count: int) -> None:
        now = time.time()
        for i in range(count):
            text = report(EZA, ts=now - 60 * (i + 1), termination=LOST_LIBRARY)
            self.add(f"eza-{i}", text)


class TestReader(FolderTest):
    def test_each_report_once_and_a_half_written_one_when_it_is_done(self) -> None:
        reader = CrashReader()
        whole = report(EZA)
        self.add("eza", whole)
        half = self.add("xctest", report(XCTEST)[:300])
        self.assertEqual([c.name for c in reader.read()], ["eza"])
        self.assertEqual(reader.unreadable, [str(half)])

        half.write_text(report(XCTEST))
        self.assertEqual([c.name for c in reader.read()], ["xctest"])
        self.assertEqual(reader.read(), [])

    def test_reports_of_programs_that_did_not_crash_are_left_out(self) -> None:
        """Both are filed beside the crashes, and the second even as bug type 309."""
        self.add("JetsamEvent", '{"bug_type":"298"}\n{"build":"macOS 27.3.1"}')
        head, body = report("/usr/libexec/IMDPersistenceAgent").split("\n", 1)
        still_running = json.dumps(json.loads(head) | {"is_simulated": 1})
        self.add("ExcUserFault_IMDPersistenceAgent", f"{still_running}\n{body}")
        reader = CrashReader()
        self.assertEqual((reader.read(), reader.unreadable), ([], []))

    def test_window_leaves_older_crashes_out(self) -> None:
        self.add("old", report(EZA, ts=time.time() - 7200))
        self.add("new", report(XCTEST, ts=time.time() - 60))
        self.assertEqual(
            [c.name for c in CrashReader().read(time.time() - 3600)], ["xctest"]
        )

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_folder_without_permission_is_said_not_skipped(self) -> None:
        self.dir.chmod(0)
        self.addCleanup(self.dir.chmod, 0o700)
        reader = CrashReader()
        self.assertEqual(reader.read(), [])
        self.assertEqual(reader.unreadable, [str(self.dir)])


class TestDoctorAnswer(unittest.TestCase):
    def test_repeats_warn_single_crashes_and_tests_are_notes(self) -> None:
        last = datetime(2026, 12, 25, 18, 9).timestamp()

        def row(name: str, path: str, count: int, origin: str) -> CrashGroup:
            return CrashGroup(name, path, "", "SIGABRT", origin, count, last, last)

        groups = [
            row("eza", EZA, 3, APP),
            row("say", "/usr/bin/say", 2, APP),
            row("xctest", XCTEST, 25, TEST),
            row("swcd", "/Volumes/VOLUME/*/swcd", 1, TEST),
        ]
        self.assertEqual(
            [
                (f.severity, f.message)
                for f in PROFILES["generic"](HostFacts(crashes=groups))
            ],
            [
                (
                    "warn",
                    "keeps crashing: eza crashed 3x, last 12-25 18:09, SIGABRT "
                    "(/opt/homebrew/*/eza)",
                ),
                ("note", "say crashed 2x, last 12-25 18:09, SIGABRT (/usr/bin/say)"),
                (
                    "note",
                    "26 crashes in tests, builds and agents' programs: "
                    "xctest 25x, swcd 1x",
                ),
            ],
        )

    def test_same_program_from_a_test_and_from_a_person_stay_apart(self) -> None:
        texts = [report(EZA), report(EZA, AGENTS), report(EZA, AGENTS)]
        crashes = [c for t in texts if (c := parse_report(t, frozenset()))]
        self.assertEqual(
            [(g.origin, g.count) for g in group(crashes)], [(APP, 1), (TEST, 2)]
        )


class TestSnapshotFacts(FolderTest):
    def test_health_check_reads_the_last_day(self) -> None:
        self.add_eza(3)
        self.add("old", report(XCTEST, ts=time.time() - 2 * 86400))
        with (
            mock.patch.object(md, "IS_DARWIN", True),
            mock.patch.object(md, "_run", lambda cmd, timeout=20: ""),
            mock.patch.object(md.shutil, "which", lambda name: None),
            mock.patch.object(md.md_sims, "read_devices", lambda: []),
            mock.patch.object(md.md_stale, "read_stale", lambda run: ([], [])),
            mock.patch.object(md, "_tmux_socket_dir", lambda: self.dir / "none"),
        ):
            facts = md.collect_facts(
                [], [], load1=0, idle_pct=90, mem=md.MemInfo(1, 1, 0, 0)
            )
        self.assertEqual([(g.name, g.count) for g in facts.crashes], [("eza", 3)])


@unittest.skipIf(CliRunner is None, "typer not installed")
class TestCommands(FolderTest):
    def invoke(self, *args: str, darwin: bool = True) -> tuple[int, str]:
        assert CliRunner is not None  # the class is skipped otherwise
        with mock.patch.object(md, "IS_DARWIN", darwin):
            r = CliRunner().invoke(md._build_app(), [*args, "--db", self.db])
        if r.exception and not isinstance(r.exception, SystemExit):
            raise r.exception
        return r.exit_code, r.output

    def test_crashes_remembers_reports_macos_has_deleted(self) -> None:
        self.add_eza(3)
        self.assertEqual(self.invoke("crashes")[0], 1)
        for path in self.dir.iterdir():
            path.unlink()
        code, out = self.invoke("crashes")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"⚠ +3 .*eza: Library missing: libllhttp\.9\.4\.dylib")
        self.assertIn(EZA, out)

    def test_crashes_of_tests_alone_are_no_problem(self) -> None:
        for i in range(12):
            text = report(f"/private/tmp/*/probe{i}", ts=time.time() - 60)
            self.add(f"probe{i}", text)
        code, out = self.invoke("crashes")
        self.assertEqual(code, 0)
        self.assertIn("macOS itself: no crashes", out)
        self.assertIn("coding agents: 12 crashes", out)
        self.assertIn("and 2 more programs: --all", out)
        self.assertIn("probe11", self.invoke("crashes", "--all")[1])

    def test_crashes_needs_macos(self) -> None:
        self.assertEqual(self.invoke("crashes", darwin=False)[0], 2)

    def test_watch_records_a_new_crash_and_alerts_nobody(self) -> None:
        ticks = iter(range(3))

        def tick(_seconds: float) -> None:
            """The first sample meets three crashes, the second nothing new."""
            n = next(ticks)
            if n == 0:
                self.add_eza(3)
            if n == 2:
                raise KeyboardInterrupt

        with (
            mock.patch.object(md, "read_cpu_totals", lambda: md.CpuTotals(1, 1)),
            mock.patch.object(md, "read_swapout", lambda: (0, 4)),
            mock.patch.object(md, "read_mem", lambda: md.MemInfo(100, 90, 0, 0)),
            mock.patch.object(md, "read_load1", lambda: 1.0),
            mock.patch.object(md, "read_thermal", lambda: 0),
            mock.patch.object(md, "read_disk_free_gb", lambda: 500.0),
            mock.patch.object(md, "walk_procs", lambda prev, t: ([], {}, [], 0.0)),
            mock.patch.object(md, "send_alert") as alert,
            mock.patch.object(md.time, "sleep", tick),
        ):
            code, out = self.invoke("watch", "--alert-cmd", "cat")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("⚠ keeps crashing: eza crashed 3x"), 1, out)
        alert.assert_not_called()
        self.assertIn("eza", self.invoke("report")[1])
        self.assertNotIn(PRIVATE.encode(), Path(self.db).read_bytes())


class TestWatchPass(FolderTest):
    def test_restart_does_not_repeat_the_log(self) -> None:
        self.add_eza(1)
        self.add("old", report(XCTEST, ts=time.time() - 2 * 86400))
        conn = store.connect(self.db)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            md._watch_crashes(conn, CrashReader())
        self.assertIn("stored 1 crashes from before the last 24h", out.getvalue())
        self.assertIn("eza crashed 1x", out.getvalue())
        again = io.StringIO()
        with contextlib.redirect_stdout(again):
            md._watch_crashes(conn, CrashReader())
        self.assertEqual(again.getvalue(), "")

    def test_report_is_offered_again_when_the_database_was_busy(self) -> None:
        self.add_eza(1)
        reader = CrashReader()
        broken = store.connect(":memory:")
        broken.execute("DROP TABLE crash")
        with contextlib.redirect_stdout(io.StringIO()):
            md._watch_crashes(broken, reader)
            conn = store.connect(self.db)
            md._watch_crashes(conn, reader)
        self.assertEqual([c.name for c in store.crashes_since(conn, 0)], ["eza"])


if __name__ == "__main__":
    unittest.main()
