"""Overload emergencies: when one starts, who is told, what is lowered and put back.

Intent (owner's ask, December 2026, after agents' builds and tests had filled the Mac
Infinitary lives on for half an hour): notice that the processor is full while
Infinitary answers slowly or not at all; tell the person once, and Infinitary's Inbox
once it answers; give way to Infinitary and to the person's own programs by lowering
what agents started, undo all of it afterwards, and never stop a program.

The readings and the programs are from that half hour. No test changes the priority of
a real program, shows anything or runs a command.

Run from this directory: python3 -m unittest
"""

import contextlib
import dataclasses
import http.server
import io
import json
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import machine_doctor as md
import md_overload
import md_store as store
from md_overload import OverloadMonitor, Settings, agent_work, load_settings
from md_probe import ProcSample, mac_app_name

try:
    from typer.testing import CliRunner
except ImportError:  # system python3; `just test` runs with typer
    CliRunner = None

RECORDED = json.loads(
    (Path(__file__).parent / "testdata" / "overload-recorded.json").read_text()
)
# A whole hour in the past, so that the `overload` command finds it.
T0 = int(time.time()) // 3600 * 3600 - 3 * 3600
MINUTE = 60


def clock(ts: int) -> str:
    return time.strftime("%I:%M %p", time.localtime(ts)).lstrip("0")


# What agents started, by its pid in the recorded tree.
JUST_TEST = {16738, 874, 4394, 11659, 11840, 5459, 32679, 34061}
XCODEBUILD = {18502, 19595}
PYTEST = {19326, 19507}
SWIFT_TEST = {31605, 34147}
BROWSER = {34212}
SIM_UNDER_TEST = {11531, 11588, 56433, 72888}  # xcodebuild names this device
OTHER_SIM = {96136, 96215}
WORK = JUST_TEST | XCODEBUILD | PYTEST | SWIFT_TEST | BROWSER | SIM_UNDER_TEST


@dataclasses.dataclass
class Program:
    ppid: int
    started: int
    comm: str
    line: str
    lowered: bool = False


class FakeMac:
    """The recorded programs. As on macOS, one starts at its parent's priority."""

    def __init__(self) -> None:
        self.now = T0
        self.programs = {
            pid: Program(ppid, T0 - age, comm, line)
            for pid, ppid, age, comm, line in RECORDED["programs"]
        }

    def set_priority(self, which: int, pid: int, value: int) -> None:
        assert which == 4 and value in (0, 0x1000), (which, value)  # sys/resource.h
        if pid not in self.programs:
            raise ProcessLookupError(pid)
        self.programs[pid].lowered = value == 0x1000

    def start(self, pid: int, parent: int, comm: str) -> None:
        lowered = self.programs[parent].lowered
        self.programs[pid] = Program(parent, self.now, comm, comm, lowered)

    def quit(self, pid: int) -> None:
        del self.programs[pid]
        for p in self.programs.values():
            if p.ppid == pid:
                p.ppid = 1

    def lowered(self) -> set[int]:
        return {pid for pid, p in self.programs.items() if p.lowered}

    def listed(self) -> list[ProcSample]:
        return [
            ProcSample(
                pid,
                p.ppid,
                p.comm,
                None,
                0,
                self.now - p.started,
                mac_app_name(p.line, p.comm),
            )
            for pid, p in self.programs.items()
        ]

    def lines(self, pids: list[int]) -> dict[int, str]:
        return {pid: self.programs[pid].line for pid in pids if pid in self.programs}


class MonitorTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.db = str(self.dir / "samples.db")
        self.conn = store.connect(self.db)
        self.addCleanup(self.conn.close)
        self.mac = FakeMac()
        self.answer_s: float | None = 0.037
        self.inbox: list[tuple[str, str]] = []
        self.inbox_open = True
        self.screen_on = True
        self.settings = Settings("https://home.test/", event_command="note --id {id}")
        self.log = io.StringIO()
        user = mock.Mock(pw_gecos="Sam Doe,,,", pw_name="sam")
        for patch in (
            mock.patch.object(md_overload.os, "setpriority", self.mac.set_priority),
            mock.patch.object(md_overload.pwd, "getpwuid", lambda uid: user),
            mock.patch.object(md_overload, "measure_answer", lambda url: self.answer_s),
            mock.patch.object(md_overload, "can_be_seen", lambda: self.screen_on),
            contextlib.redirect_stdout(self.log),
        ):
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)
        self.popen = self.patch(md_overload.subprocess, "Popen")
        self.kills = [self.patch(md_overload.os, n) for n in ("kill", "killpg")]
        self.monitor = self.new_monitor()

    def patch(self, owner: object, name: str) -> mock.Mock:
        patcher = mock.patch.object(owner, name)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def new_monitor(self) -> OverloadMonitor:
        return OverloadMonitor(
            self.conn, self.settings, "homemac", cmdlines=self.mac.lines, send=self.send
        )

    def send(self, command: str, text: str) -> bool:
        self.inbox.append((command, text))
        return self.inbox_open

    def tick(
        self,
        idle_pct: int,
        *,
        after: int = MINUTE,
        procs: list[ProcSample] | None = None,
    ) -> None:
        self.mac.now += after
        self.monitor.tick(
            idle_pct=idle_pct,
            dt_s=after,
            procs=self.mac.listed() if procs is None else procs,
            now=self.mac.now,
        )

    def overload(self) -> None:
        self.answer_s = None
        self.tick(0)
        self.tick(0)

    def windows(self) -> list[list[str]]:
        """Arguments of each window shown: title, text, seconds."""
        calls = [c.args[0] for c in self.popen.call_args_list]
        return [c[4:] for c in calls if "JavaScript" in c]

    def notifications(self) -> list[list[str]]:
        calls = [c.args[0] for c in self.popen.call_args_list]
        return [c[-3:] for c in calls if "JavaScript" not in c]


class TestRecordedOverload(MonitorTest):
    def test_one_emergency_is_told_once_and_undone(self) -> None:
        silent_from, silent_to = RECORDED["no_answer"]
        busiest = [
            ProcSample(90000 + i, 1, comm, cpu, 0, 9999, app)
            for i, (comm, app, cpu) in enumerate(RECORDED["busiest"])
        ]
        most_lowered: set[int] = set()
        before = 0
        for at, idle in RECORDED["samples"]:
            self.answer_s = None if silent_from <= at < silent_to else 0.037
            self.tick(
                idle,
                after=at - before,
                procs=[] if at in RECORDED["no_list"] else self.mac.listed() + busiest,
            )
            most_lowered |= self.mac.lowered()
            before = at

        # It was full from the start, and full again after the end, but answered then.
        (e,) = store.emergencies_since(self.conn, 0)
        self.assertEqual((e.started - T0, (e.ended or 0) - T0), (1260, 3511))
        self.assertIsNone(e.answer_s)
        self.assertEqual(
            e.heaviest, "OrbStack 1.8 cores, Infinitary 1.3, WindowServer 0.6"
        )
        self.assertEqual(most_lowered, WORK | OTHER_SIM)
        self.assertEqual(self.mac.lowered(), set())
        self.assertEqual(store.lowered_in(self.conn, e), (len(WORK | OTHER_SIM), 0))

        text = (
            f"At {clock(T0 + 1260)} the processor was full and Infinitary did not answer. "
            "Heaviest: OrbStack 1.8 cores, Infinitary 1.3, WindowServer 0.6. "
            "It still goes on."
        )
        name = "Sam's Mac overload monitor"
        title = "homemac overloaded"
        self.assertEqual(self.windows(), [[f"{name}: {title}", text, "120"]])
        self.assertEqual(self.notifications(), [[title, name, text]])

        ((command, event),) = self.inbox
        self.assertEqual(command, f"note --id overload-{T0 + 1260}")
        self.assertIn(f"{title}. {text}", event)
        self.assertEqual((e.sent or 0) - T0, 2607)  # the first sample it answered in

        for kill in self.kills:
            kill.assert_not_called()


class TestLimits(MonitorTest):
    def started(self, answer_s: float | None, busy_s: int) -> bool:
        self.monitor = self.new_monitor()
        self.answer_s = answer_s
        before = len(store.emergencies_since(self.conn, 0))
        self.tick(0, after=busy_s)
        return len(store.emergencies_since(self.conn, 0)) > before

    def test_two_minutes_full_and_an_answer_over_a_second(self) -> None:
        self.assertFalse(self.started(None, 119))
        self.assertFalse(self.started(1.0, 120))
        self.assertTrue(self.started(1.2, 120))
        self.assertIn("Infinitary took 1.2 seconds to answer", self.windows()[0][1])

    def test_both_limits_are_settings(self) -> None:
        self.settings = Settings(
            "https://home.test/", busy_for_seconds=300, slow_after_seconds=3
        )
        self.assertFalse(self.started(None, 299))
        self.assertFalse(self.started(3.0, 300))
        self.assertTrue(self.started(3.1, 300))

    def test_settings_file(self) -> None:
        path = self.dir / "overload.toml"
        self.assertIsNone(load_settings(path))  # off
        path.write_text('home_url = "https://home.test/"\n')
        s = load_settings(path)
        assert s is not None
        self.assertEqual((s.busy_for_seconds, s.slow_after_seconds), (120, 1.0))
        for mistake in (
            "",
            'home_url = "home.test"\n',
            'home_url = "https://home.test/"\nbusy_seconds = 60\n',
            'home_url = "https://home.test/"\nslow_after_seconds = 0\n',
        ):
            path.write_text(mistake)
            with self.assertRaises(ValueError, msg=mistake):
                load_settings(path)


class TestTelling(MonitorTest):
    def test_at_most_every_15_minutes(self) -> None:
        self.overload()
        told = self.mac.now
        self.answer_s = 0.037
        self.tick(50, after=2 * MINUTE)
        self.assertEqual((len(self.windows()), len(self.inbox)), (1, 1))

        self.overload()  # a second one, 4 minutes after the first
        self.answer_s = 0.037
        while self.mac.now < told + 14 * MINUTE:
            self.tick(0)
        self.assertEqual((len(self.windows()), len(self.inbox)), (1, 1))
        self.tick(0, after=2 * MINUTE)
        self.tick(0)
        self.tick(0, after=20 * MINUTE)
        self.assertEqual((len(self.windows()), len(self.notifications())), (2, 2))
        self.assertEqual(len(self.inbox), 2)

    def test_waits_until_the_screen_is_on_and_unlocked(self) -> None:
        self.screen_on = False
        self.overload()
        self.tick(50, after=2 * MINUTE)
        ended = self.mac.now
        self.tick(50, after=8 * 60 * MINUTE)  # a night
        self.assertEqual(self.windows() + self.notifications(), [])
        self.screen_on = True
        self.tick(50)
        self.tick(50, after=20 * MINUTE)
        ((_, text, _),) = self.windows()
        self.assertIn(f"At {clock(T0 + 2 * MINUTE)} the processor was full", text)
        self.assertIn("It ended at " + clock(ended), text)
        self.assertEqual(len(self.notifications()), 1)

    def test_event_waits_for_infinitary_and_keeps_its_id(self) -> None:
        self.overload()
        self.tick(0)
        self.assertEqual(self.inbox, [])
        self.answer_s = 4.0
        self.inbox_open = False
        self.tick(0)
        self.inbox_open = True
        self.tick(50, after=2 * MINUTE)
        self.tick(50)
        commands = [command for command, _ in self.inbox]
        self.assertEqual(commands, [f"note --id overload-{T0 + 2 * MINUTE}"] * 2)
        self.assertIn("It ended at", self.inbox[1][1])


class TestWhoIsLowered(unittest.TestCase):
    def work(self, mac: FakeMac) -> set[int]:
        procs = mac.listed()
        return {p.pid for p in agent_work(procs, mac.lines([p.pid for p in procs]))}

    def test_agents_work_and_nothing_else(self) -> None:
        # Not in it: the agents, their shells, Infinitary, its virtual machine, the
        # person's apps, and programs launchd started.
        self.assertEqual(self.work(FakeMac()), WORK | OTHER_SIM)

    def test_a_simulator_the_person_may_be_using_is_left_alone(self) -> None:
        mac = FakeMac()
        mac.start(700, 1, "Simulator")
        self.assertEqual(self.work(mac), WORK)

    def test_ways_into_the_mac_are_left_alone(self) -> None:
        mac = FakeMac()
        for pid, name in enumerate(("tmux", "sshd", "tailscaled", "etterminal"), 700):
            mac.start(pid, 16738, name)  # below an agent's `just test`
        self.assertEqual(self.work(mac), WORK | OTHER_SIM)


class TestPuttingBack(MonitorTest):
    def test_programs_a_lowered_one_started_come_back_too(self) -> None:
        self.overload()
        self.mac.start(701, 16738, "helper")
        self.tick(0)
        self.mac.start(702, 701, "tmux")  # never lowered by name, but born so
        self.mac.start(703, 16738, "helper")
        self.mac.quit(16738)
        listed = self.mac.listed()
        self.mac.start(704, 703, "helper")  # after macOS listed the programs
        self.assertLessEqual({701, 702, 703, 704}, self.mac.lowered())
        self.tick(50, after=2 * MINUTE, procs=listed)
        self.assertEqual(self.mac.lowered(), {704})
        self.tick(50)
        self.assertEqual(self.mac.lowered(), set())

    def test_waits_for_a_list_of_the_programs(self) -> None:
        self.overload()
        self.tick(50, after=2 * MINUTE, procs=[])
        self.tick(50)
        self.assertEqual(self.mac.lowered(), set())

    def test_after_the_recorder_was_killed(self) -> None:
        self.overload()
        self.assertTrue(self.mac.lowered())
        self.monitor = self.new_monitor()
        self.tick(50)
        self.assertEqual(self.mac.lowered(), set())
        (e,) = store.emergencies_since(self.conn, 0)
        self.assertIsNotNone(e.ended)


class TestScreen(unittest.TestCase):
    def seen(self, answer: object) -> bool:
        with mock.patch.object(md_overload.subprocess, "run", side_effect=[answer]):
            return md_overload.can_be_seen()

    def test_only_a_plain_no_or_a_mac_too_busy_to_say_waits(self) -> None:
        self.assertTrue(self.seen(mock.Mock(stdout="true\n")))
        self.assertFalse(self.seen(mock.Mock(stdout="false\n")))
        self.assertTrue(self.seen(mock.Mock(stdout="")))  # the script failed
        self.assertFalse(self.seen(subprocess.TimeoutExpired("osascript", 15)))


class TestAnswer(unittest.TestCase):
    """The app's own refusal is an answer; a machine that only takes the connection,
    as a virtual machine does while its app hangs, is not."""

    def test_a_refusal_is_an_answer(self) -> None:
        class Refuse(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_error(404)

            def log_message(self, format: str, *args: object) -> None:
                pass

        with http.server.HTTPServer(("127.0.0.1", 0), Refuse) as server:
            threading.Thread(target=server.handle_request, daemon=True).start()
            url = f"http://127.0.0.1:{server.server_port}/"
            self.assertIsNotNone(md_overload.measure_answer(url))

    def test_silence_and_a_closed_door_are_not(self) -> None:
        with (
            socket.create_server(("127.0.0.1", 0)) as silent,
            mock.patch.object(md_overload, "ANSWER_TIMEOUT_S", 0.05),
        ):
            url = f"http://127.0.0.1:{silent.getsockname()[1]}/"
            self.assertIsNone(md_overload.measure_answer(url))
        self.assertIsNone(md_overload.measure_answer(url))


@unittest.skipIf(CliRunner is None, "typer not installed")
class TestCommands(MonitorTest):
    def run_command(self, *args: str) -> tuple[int, str]:
        assert CliRunner is not None  # the class is skipped otherwise
        with (
            mock.patch.object(md, "IS_DARWIN", True),
            mock.patch.object(md_overload, "load_settings", lambda: self.settings),
        ):
            r = CliRunner().invoke(md._build_app(), [*args, "--db", self.db])
        if r.exception and not isinstance(r.exception, SystemExit):
            raise r.exception
        return r.exit_code, r.output

    def invoke(self, *args: str) -> str:
        code, out = self.run_command(*args)
        self.assertEqual(code, 0)
        return out

    def watch_two_samples(self) -> list[set[int]]:
        """What was lowered before each; the processor is full and nothing answers."""
        self.settings = Settings("https://home.test/", busy_for_seconds=1e-9)
        self.answer_s = None
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        signal.signal(signal.SIGTERM, lambda *_: sys.exit("not handled by watch"))
        busy = iter(range(1, 9))
        seen: list[set[int]] = []

        def sleep(_seconds: float) -> None:
            seen.append(self.mac.lowered())
            if len(seen) == 2:
                signal.raise_signal(signal.SIGTERM)

        def cpu_totals() -> md.CpuTotals:
            n = next(busy)
            return md.CpuTotals(n, n)

        with (
            mock.patch.object(md, "read_cpu_totals", cpu_totals),
            mock.patch.object(md, "read_swapout", lambda: (0, 4)),
            mock.patch.object(md, "read_mem", lambda: md.MemInfo(100, 90, 0, 0)),
            mock.patch.object(md, "read_load1", lambda: 486.0),
            mock.patch.object(md, "read_thermal", lambda: 0),
            mock.patch.object(md, "read_disk_free_gb", lambda: 500.0),
            mock.patch.object(md, "_cmdlines", self.mac.lines),
            mock.patch.object(md, "_watch_crashes"),
            mock.patch.object(
                md, "walk_procs", lambda prev, t: (self.mac.listed(), {}, [], 0.0)
            ),
            mock.patch.object(md.time, "sleep", sleep),
        ):
            self.exit_code = self.run_command("watch", "--state-dir", str(self.dir))[0]
        return seen

    def test_watch_lowers_and_puts_back_when_it_is_stopped(self) -> None:
        self.assertEqual(self.watch_two_samples(), [set(), WORK | OTHER_SIM])
        self.assertEqual((self.exit_code, self.mac.lowered()), (0, set()))

    def test_a_second_watch_leaves_the_emergency_to_the_first(self) -> None:
        self.overload()
        with md_overload.only_one(Path(f"{self.db}.overload-lock")) or self.fail():
            self.watch_two_samples()
        self.assertEqual(self.mac.lowered(), WORK | OTHER_SIM)
        (e,) = store.emergencies_since(self.conn, 0)
        self.assertIsNone(e.ended)

    def test_overload_tells_the_history(self) -> None:
        self.overload()
        self.assertIn("still going on", self.invoke("overload"))
        self.answer_s = 0.037
        self.tick(50, after=2 * MINUTE)
        out = self.invoke("overload")
        self.assertIn("answered in 0.037s", out)
        self.assertIn("Infinitary did not answer; heaviest: not known", out)
        self.assertIn(f"lowered {len(WORK | OTHER_SIM)} programs; event sent", out)

    def test_a_try_says_it_is_one(self) -> None:
        with mock.patch.object(md, "send_alert", self.send):
            self.invoke("overload", "--try")
        ((title, text, _),) = self.windows()
        self.assertEqual(title, "Sam's Mac overload monitor: only a try")
        self.assertIn("Nothing is wrong", text)
        ((_, event),) = self.inbox
        self.assertIn("Only a try, nothing to do", event)
        self.assertEqual(store.emergencies_since(self.conn, 0), [])


if __name__ == "__main__":
    unittest.main()
