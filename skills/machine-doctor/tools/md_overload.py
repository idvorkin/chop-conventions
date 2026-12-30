"""Overload emergencies on a Mac whose virtual machine is Infinitary's home.

`watch` calls OverloadMonitor.tick() once a sample. An emergency starts when the
processor has been fully busy for a while and the Infinitary app answers slowly or
not at all. It ends when the processor has had room for as long. In between, the
test, simulator, browser and build programs that coding agents started run at
background priority, which macOS lets a user set and undo without administrator
rights. (`nice` can't do this: only an administrator may lower a nice value again.)

Nothing here stops, kills or suspends a program.
"""

import fcntl
import http.client
import os
import pwd
import re
import sqlite3
import ssl
import subprocess
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import TextIO

import md_crash
import md_store as store
from md_probe import ProcSample

SETTINGS = Path("~/.config/machine-doctor/overload.toml").expanduser()

# Idle below this is "fully busy": the kernel's own rounding and a stray idle core
# keep a saturated Mac at 1 to 3 percent.
FULL_IDLE_PCT = 5
ANSWER_TIMEOUT_S = 5
WINDOW = Path(__file__).resolve().parent / "mac_overload_window.js"
WINDOW_S = 120
# The person is told once per emergency, and Infinitary's Inbox too, each at most once
# in this many seconds.
TELL_AGAIN_S = 900
# An event nobody could take for this long is old news. A person can be away all night.
EVENT_KEEP_S = 3600
NOTICE_KEEP_S = 12 * 3600

# <sys/resource.h>. Setting 0 undoes only what another program set from outside, so
# a program that chose background priority itself keeps it.
PRIO_DARWIN_PROCESS = 4
PRIO_DARWIN_BG = 0x1000


@dataclass(frozen=True)
class Settings:
    home_url: str  # an address the Infinitary app itself answers, any status
    busy_for_seconds: float = 120
    slow_after_seconds: float = 1.0
    event_command: str = ""  # gets the event on stdin; {id} is the same on a retry


def load_settings(path: Path = SETTINGS) -> Settings | None:
    """None when the file is not there: the monitor is off. ValueError on a mistake."""
    try:
        raw = tomllib.loads(path.read_text())
    except FileNotFoundError:
        return None
    if unknown := raw.keys() - {f.name for f in fields(Settings)}:
        raise ValueError(f"{path}: unknown {', '.join(sorted(unknown))}")
    if not str(raw.get("home_url", "")).startswith(("http://", "https://")):
        raise ValueError(f"{path}: home_url must be an http or https address")
    for key in ("busy_for_seconds", "slow_after_seconds"):
        if key in raw and not (isinstance(raw[key], int | float) and raw[key] > 0):
            raise ValueError(f"{path}: {key} must be a number above 0")
    return Settings(**raw)


def only_one(path: Path) -> TextIO | None:
    """Keep the result: it is the lock, and it goes when the process ends in any way.
    None when another `watch` has it: two of them would undo each other's work."""
    lock = path.open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


def monitor_name() -> str:
    """Says whose it is and what it does; every notification carries it."""
    user = pwd.getpwuid(os.getuid())
    owner = (user.pw_gecos.split(",")[0].split() or [user.pw_name])[0]
    return f"{owner}'s Mac overload monitor"


# ---------------------------------------------------------------------------
# Decisions: values in, values out
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Load:
    busy_s: float = 0.0  # fully busy without a break
    free_s: float = 0.0  # not fully busy without a break
    started: int | None = None  # of the emergency going on


def step(
    load: Load,
    settings: Settings,
    *,
    idle_pct: int | None,
    dt_s: float,
    answer_s: float | None,
    now: int,
) -> tuple[Load, str | None]:
    """One sample: (load, "start" | "end" | None). answer_s None means no answer.

    A quick answer does not end an emergency: lowering the programs is what made it
    quick, and putting them back then would start the next one."""
    if idle_pct is None:
        return load, None
    if idle_pct < FULL_IDLE_PCT:
        load = replace(load, busy_s=load.busy_s + dt_s, free_s=0.0)
    else:
        load = replace(load, busy_s=0.0, free_s=load.free_s + dt_s)
    if load.started is not None:
        if load.free_s >= settings.busy_for_seconds:
            return replace(load, started=None), "end"
        return load, None
    slow = answer_s is None or answer_s > settings.slow_after_seconds
    if slow and load.busy_s >= settings.busy_for_seconds:
        return replace(load, started=now), "start"
    return load, None


def heaviest(procs: list[ProcSample], n: int = 3) -> str:
    """'OrbStack 5.0 cores, Xcode 3.1, claude 0.9', or "" when nothing was measured."""
    cores: dict[str, float] = {}
    for p in procs:
        name = p.app or p.comm
        cores[name] = cores.get(name, 0.0) + (p.cpu_pct or 0.0) / 100
    top = [k for k in sorted(cores, key=lambda k: -cores[k])[:n] if cores[k] >= 0.05]
    return ", ".join(
        f"{k} {cores[k]:.1f}{' cores' if i == 0 else ''}" for i, k in enumerate(top)
    )


AGENTS = md_crash.AGENTS | {"no-mistakes"}
AGENT_APPS = frozenset({"Infinitary"})
# Never touched, whoever started them: ways into the Mac, and Infinitary's home.
LIFELINES = ("tmux", "sshd", "tailscaled", "etserver", "etterminal")
LIFELINE_APPS = frozenset({"OrbStack"})
# A test, browser or build program, by any word of its command line. Everything it
# starts belongs to it, so shells and helpers below it need no entry.
WORK = re.compile(
    r"(?:^|[\s/'\"])(?:xcodebuild|xctest|simctl|swift[ -](?:build|test|driver|frontend)"
    r"|swiftc|clang|cargo|rustc|gradlew?|make|ninja|go (?:build|test)|tsc|just|npm|pnpm"
    r"|bun (?:run|test)|pytest|vitest|jest|playwright|chromium|chrome-headless-shell"
    r"|Google Chrome for Testing)(?=$|[\s/;'\".])",
    re.IGNORECASE,
)
_SIM_DEVICE = re.compile(r"/Devices/([0-9A-F-]{36})/")


def agent_work(procs: list[ProcSample], cmdlines: dict[int, str]) -> list[ProcSample]:
    """The test, simulator, browser and build programs coding agents started, found
    through their parents. The agents themselves are not among them.

    macOS starts every simulator itself, so a simulator has no agent as a parent. It
    counts when an agent's program names it, or when the Simulator app is closed:
    then nobody is looking at one."""
    by_pid = {p.pid: p for p in procs}
    work: list[ProcSample] = []
    sims: dict[int, list[ProcSample]] = {}
    agent_lines: list[str] = []
    is_work_line = {
        p.pid: bool(WORK.search(cmdlines.get(p.pid) or p.comm)) for p in procs
    }
    for p in procs:
        is_work = under_agent = False
        cur: ProcSample | None = p
        seen: set[int] = set()
        while cur and cur.pid not in seen:
            seen.add(cur.pid)
            if cur.comm == "launchd_sim":
                sims.setdefault(cur.pid, []).append(p)
                break
            if cur.comm in AGENTS or cur.app in AGENT_APPS:
                under_agent = cur is not p
                break
            is_work = is_work or is_work_line[cur.pid]
            cur = by_pid.get(cur.ppid)
        if under_agent:
            agent_lines.append(cmdlines.get(p.pid, ""))
            if is_work:
                work.append(p)
    watched = any(p.comm == "Simulator" for p in procs)
    for root, members in sims.items():
        device = _SIM_DEVICE.search(cmdlines.get(root, ""))
        named = device and any(device[1] in line for line in agent_lines)
        if named or not watched:
            work += members
    return [
        p
        for p in work
        if not p.comm.startswith(LIFELINES) and p.app not in LIFELINE_APPS
    ]


# ---------------------------------------------------------------------------
# The Mac
# ---------------------------------------------------------------------------


def measure_answer(url: str) -> float | None:
    """Seconds until the Infinitary app answered, or None. Any status is an answer:
    the app has to be running to refuse a request. A ping is not, because the
    virtual machine answers it while the app hangs."""
    # The app shows its own certificate, and nothing private is sent.
    tls = ssl.create_default_context()
    tls.check_hostname = False
    tls.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=tls)
    )
    t0 = time.monotonic()
    try:
        opener.open(url, timeout=ANSWER_TIMEOUT_S).close()
    except urllib.error.HTTPError as e:
        e.close()
    except (OSError, http.client.HTTPException):
        return None
    return time.monotonic() - t0


def can_be_seen() -> bool:
    """Whether the screen is on and unlocked. Yes when macOS can't say: a window on a
    dark screen is better than none."""
    script = (
        'ObjC.import("CoreGraphics");'
        "const session = ObjC.deepUnwrap("
        "ObjC.castRefToObject($.CGSessionCopyCurrentDictionary())) || {};"
        "!session.CGSSessionScreenIsLocked && !$.CGDisplayIsAsleep($.CGMainDisplayID())"
    )
    cmd = ["/usr/bin/osascript", "-l", "JavaScript", "-e", script]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        return False  # too busy to draw a window either; the next sample asks again
    except OSError:
        return True
    return r.stdout.strip() != "false"


def tell_person(title: str, text: str) -> None:
    """One notification, and one window of its own that stays WINDOW_S: a Focus holds
    notifications back without a word to the sender. Neither is waited for."""
    # The words are arguments, never script source.
    script = (
        "on run argv",
        "display notification (item 3 of argv) with title (item 1 of argv) "
        "subtitle (item 2 of argv)",
        "end run",
    )
    notification = ["/usr/bin/osascript"]
    for line in script:
        notification += ["-e", line]
    name = monitor_name()
    window = ["/usr/bin/osascript", "-l", "JavaScript", str(WINDOW)]
    for cmd in (
        [*window, f"{name}: {title}", text, str(WINDOW_S)],
        [*notification, title, name, text],
    ):
        try:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            print(f"could not tell anyone about the overload: {e}", flush=True)


def _set_priority(pid: int, value: int) -> bool:
    try:
        os.setpriority(PRIO_DARWIN_PROCESS, pid, value)
    except OSError:  # gone, or another user's
        return False
    return True


def put_back(pids: set[int], since: int, procs: list[ProcSample], now: int) -> int:
    """How many of the lowered `pids` are still there and are back. A program starts at
    its parent's priority, so those that began after `since` are undone too; that
    changes nothing for one that was never lowered."""
    back = 0
    for p in procs:
        if p.pid in pids or now - p.etime_s >= since:
            back += _set_priority(p.pid, 0) and p.pid in pids
    return back


# ---------------------------------------------------------------------------
# What watch runs
# ---------------------------------------------------------------------------


def _clock(ts: int) -> str:
    return time.strftime("%-I:%M %p", time.localtime(ts))


def answer_words(answer_s: float | None) -> str:
    if answer_s is None:
        return "Infinitary did not answer"
    return f"Infinitary took {answer_s:.1f} seconds to answer"


def account(e: store.Emergency) -> str:
    return (
        f"At {_clock(e.started)} the processor was full and "
        f"{answer_words(e.answer_s)}. "
        f"Heaviest: {e.heaviest or 'not known'}. "
        + (f"It ended at {_clock(e.ended)}." if e.ended else "It still goes on.")
    )


class OverloadMonitor:
    """Everything it has to remember across a restart is in the history."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        settings: Settings,
        host: str,
        *,
        cmdlines: Callable[[list[int]], dict[int, str]],
        send: Callable[[str, str], bool],
    ) -> None:
        self.conn, self.settings, self.host = conn, settings, host
        self.cmdlines, self.send = cmdlines, send
        self.load = Load()
        self.groups = ""  # from the last sample that could list the programs
        self.recheck: int | None = None  # see put_back()
        # A `watch` that was killed mid-emergency could not end it.
        store.end_emergency(conn, int(time.time()))

    def _say(self, text: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {text}", flush=True)

    def tick(
        self, *, idle_pct: int | None, dt_s: float, procs: list[ProcSample], now: int
    ) -> None:
        self.groups = heaviest(procs) or self.groups
        full = idle_pct is not None and idle_pct < FULL_IDLE_PCT
        answer_s = None
        if (full and self.load.started is None) or self._unsent(now):
            answer_s = measure_answer(self.settings.home_url)
        self.load, change = step(
            self.load,
            self.settings,
            idle_pct=idle_pct,
            dt_s=dt_s,
            answer_s=answer_s,
            now=now,
        )
        if change == "start":
            store.start_emergency(self.conn, now, answer_s, self.groups)
            self._say(f"OVERLOAD: {answer_words(answer_s)}. Heaviest: {self.groups}")
        elif change == "end":
            store.end_emergency(self.conn, now)
            self._say("overload ended")
        if self.load.started is None:
            self.put_back(procs, now)
        else:
            self._lower(procs, now)
        self._tell_person(now)
        if answer_s is not None:
            self._send_event(now)

    def _lower(self, procs: list[ProcSample], now: int) -> None:
        already, _ = store.still_lowered(self.conn)
        work = [
            p
            for p in agent_work(procs, self.cmdlines([p.pid for p in procs]))
            if p.pid not in already
        ]
        # Written down first: macOS 27 does not tell which programs are lowered, so one
        # lowered by a `watch` that is then killed would stay so.
        store.insert_lowered(self.conn, now, [(p.pid, p.app or p.comm) for p in work])
        gone = [p.pid for p in work if not _set_priority(p.pid, PRIO_DARWIN_BG)]
        store.drop_lowered(self.conn, now, gone)
        if count := len(work) - len(gone):
            self._say(f"lowered the priority of {count} programs agents started")

    def put_back(self, procs: list[ProcSample], now: int) -> None:
        """Runs whenever no emergency is on, so programs lowered by a `watch` that was
        killed, or missed by a sample that could not list programs, come back too.

        It runs on two lists in a row: a lowered program can start another one after
        the first list was made and before its own priority is back."""
        pids, since = store.still_lowered(self.conn)
        starts = [s for s in (since, self.recheck) if s is not None]
        if not starts or not procs:
            return
        count = put_back(pids, min(starts), procs, now)
        self.recheck = since
        if since is not None:
            store.mark_put_back(self.conn, now)
            self._say(f"put {count} programs back to their usual priority")

    def close(self, list_programs: Callable[[], list[ProcSample]]) -> None:
        store.end_emergency(self.conn, int(time.time()))
        for _ in range(2):
            if self.recheck is not None or store.still_lowered(self.conn)[0]:
                procs = list_programs()
                self.put_back(procs, int(time.time()))

    def _owed(
        self, now: int, told: Callable[[store.Emergency], int | None], keep_s: int
    ) -> store.Emergency | None:
        """The newest emergency, while nobody has been told of it."""
        recent = store.emergencies_since(self.conn, now - keep_s)
        if not recent or any(now - (told(e) or 0) < TELL_AGAIN_S for e in recent):
            return None
        return None if told(recent[-1]) else recent[-1]

    def _tell_person(self, now: int) -> None:
        e = self._owed(now, lambda e: e.noticed, NOTICE_KEEP_S)
        if e and can_be_seen():
            tell_person(f"{self.host} overloaded", account(e))
            store.mark_noticed(self.conn, e.started, now)

    def _unsent(self, now: int) -> store.Emergency | None:
        if not self.settings.event_command:
            return None
        return self._owed(now, lambda e: e.sent, EVENT_KEEP_S)

    def _send_event(self, now: int) -> None:
        e = self._unsent(now)
        if e is None:
            return
        text = (
            f"{self.host} overloaded. {account(e)} Pausing work on that Mac relieves it. "
            f"From {monitor_name()}."
        )
        command = self.settings.event_command.replace("{id}", f"overload-{e.started}")
        if self.send(command, text):
            store.mark_sent(self.conn, e.started, now)
