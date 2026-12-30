"""macOS crash reports: which program crashed, from where, why, how often and when.

Read-only. A report also holds stack traces, registers and messages the program
wrote. Only its name, path, version, times and reason leave this module.

macOS hides parts of a path before it writes the report: a program under the home
folder reads /Users/USER/*/name, one from Homebrew /opt/homebrew/*/name.
"""

import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

REPORT_DIRS = (
    Path("~/Library/Logs/DiagnosticReports").expanduser(),
    # Only administrators may read these; no sudo needed for them.
    Path("/Library/Logs/DiagnosticReports"),
)
CRASH_BUG_TYPE = "309"  # the others are hangs, memory kills and CPU or disk limits
SIMULATOR_PLATFORMS = frozenset({7, 8, 9, 12})  # Mach-O: iOS, tvOS, watchOS, visionOS
# This many crashes of one program in the window is a program that keeps crashing.
REPEAT_CRASHES = 3

APP = "app"  # an installed app or tool, or part of macOS
TEST = "test"  # started by a test, a build or a coding agent

# launchd job of a tool that runs coding agents -> that tool's own programs, whose
# crashes are an installed app's. Everything else in the job was started for an agent.
AGENT_RUNNERS = {
    "com.getinfinitary.infinitary": re.compile(r"/Infinitary\.app/"),
    "com.kunchenguid.no-mistakes": re.compile(r"/no-mistakes$"),
}
AGENTS = frozenset({"claude", "codex"})
TEST_STARTERS = frozenset({"Playwright", "pytest", "swift-test", "xcodebuild"})
TEST_PROGRAMS = re.compile(
    r"/(xctest|swiftpm-testing-helper|chrome-headless-shell|[^/]*-Runner)$"
    r"|/Google Chrome for Testing\.app/"
)
# Where builds and agents work. /private/var/folders is not here: macOS also runs a
# freshly downloaded app from there.
WORK_PATHS = re.compile(
    r"^(/private)?/tmp/|/CoreSimulator/|/Developer/Xcode/DerivedData/"
    r"|/Application Support/infinitary/(?!.*/Infinitary\.app/)"
)
VAR_FOLDERS = "/private/var/folders/"
HOME_HIDDEN = "/Users/USER/*/"
_BUNDLE = re.compile(r"/([^/]+\.app)/")
_LOST_LIBRARY = re.compile(r"Library not loaded: (?:.*/)?([^/\n]+)$")

HOME_PROGRAM_DIRS = tuple(
    Path(d).expanduser()
    for d in ("~/bin", "~/.local/bin", "~/.cargo/bin", "~/go/bin", "~/Applications")
)
LAUNCH_AGENTS = Path("~/Library/LaunchAgents").expanduser()


@dataclass(frozen=True)
class Crash:
    ts: float  # unix seconds
    # When the program started. Copies of one program can crash in the same instant;
    # this tells them apart.
    started: float
    name: str
    path: str
    version: str
    reason: str
    origin: str  # APP | TEST


@dataclass(frozen=True)
class CrashGroup:
    name: str
    path: str
    version: str  # of the newest crash
    reason: str  # of the newest crash
    origin: str
    count: int
    first: float
    last: float

    @property
    def repeats(self) -> bool:
        return self.count >= REPEAT_CRASHES


def _when(text: object) -> float:
    try:
        return datetime.strptime(str(text), "%Y-%m-%d %H:%M:%S.%f %z").timestamp()
    except ValueError:
        return 0.0


def installed_at_home() -> frozenset[str]:
    """Programs, apps and launchd jobs installed for this user. Their crash paths
    look like those of a program someone just built."""
    names: set[str] = set()
    for d in HOME_PROGRAM_DIRS:
        if d.is_dir():
            names.update(os.listdir(d))
    if LAUNCH_AGENTS.is_dir():
        names.update(p.stem for p in LAUNCH_AGENTS.glob("*.plist"))
    return frozenset(names)


def origin_of(head: dict, body: dict, installed: frozenset[str]) -> str:
    """APP or TEST. Anything unclear is APP: a crash listed twice costs less than
    a crash of a program in use hidden among the tests."""
    path = str(body.get("procPath") or "")
    job = str(body.get("coalitionName") or "")
    starters = {body.get("parentProc"), body.get("responsibleProc")}
    if head.get("platform") in SIMULATOR_PLATFORMS or "CoreSimulator" in job:
        return TEST
    for prefix, own in AGENT_RUNNERS.items():
        if job.startswith(prefix):
            return APP if own.search(path) else TEST
    if starters & (AGENTS | TEST_STARTERS):
        return TEST
    if TEST_PROGRAMS.search(path) or WORK_PATHS.search(path):
        return TEST
    bundle = _BUNDLE.search(path)
    if path.startswith(VAR_FOLDERS) and not bundle:
        return TEST
    if path.startswith(HOME_HIDDEN):
        known = {bundle[1] if bundle else Path(path).name, job}
        return APP if known & installed else TEST
    return APP


def _reason(body: dict) -> str:
    """macOS's own short words, plus the file name of a library it could not find.
    The longer fields can quote the program's messages."""
    end = body.get("termination") or {}
    exc = body.get("exception") or {}
    words = str(end.get("indicator") or exc.get("signal") or exc.get("type") or "?")
    lost = _LOST_LIBRARY.match(str((end.get("reasons") or [""])[0]))
    return f"{words}: {lost[1]}" if lost and end.get("namespace") == "DYLD" else words


def parse_report(text: str, installed: frozenset[str]) -> Crash | None:
    """None for a report that is not a crash. ValueError for one that is unreadable
    or half written."""
    head_text, _, body_text = text.partition("\n")
    head = json.loads(head_text)
    # A simulated crash (ExcUserFault_*.ips) is a program that reported a fault of its
    # own and kept running. It has the bug type of a crash, but nothing quit.
    if head.get("bug_type") != CRASH_BUG_TYPE or head.get("is_simulated"):
        return None
    body = json.loads(body_text)
    return Crash(
        ts=_when(body.get("captureTime")) or _when(head.get("timestamp")),
        started=_when(body.get("procLaunch")),
        name=str(body.get("procName") or head.get("app_name") or "?"),
        path=str(body.get("procPath") or ""),
        version=str(head.get("app_version") or ""),
        reason=_reason(body),
        origin=origin_of(head, body, installed),
    )


class CrashReader:
    """Reads each report once; `watch` keeps one and asks it every sample."""

    def __init__(self) -> None:
        self.unreadable: list[str] = []  # folders and reports the last read() missed
        self._seen: dict[str, tuple[int, int]] = {}

    def forget(self) -> None:
        """Hand every report out again: the last ones could not be stored."""
        self._seen.clear()

    def read(self, since: float = 0.0) -> list[Crash]:
        """Crashes since then in reports that are new or changed, oldest first."""
        self.unreadable = []
        fresh: list[Path] = []
        for d in REPORT_DIRS:
            try:
                with os.scandir(d) as entries:
                    for e in entries:
                        if not e.name.endswith(".ips"):
                            continue
                        try:
                            st = e.stat()
                        except FileNotFoundError:  # macOS just deleted it
                            continue
                        # A report is written after its crash, so an older file
                        # cannot hold a newer one.
                        stamp = (st.st_mtime_ns, st.st_size)
                        if st.st_mtime < since or self._seen.get(e.path) == stamp:
                            continue
                        self._seen[e.path] = stamp
                        fresh.append(Path(e.path))
            except FileNotFoundError:
                continue
            except OSError:
                self.unreadable.append(str(d))
        installed = installed_at_home() if fresh else frozenset()
        out: list[Crash] = []
        for path in fresh:
            try:
                crash = parse_report(path.read_text(errors="replace"), installed)
            except (OSError, ValueError, AttributeError, TypeError):
                # Half written: its size changes when it is done, and it is read again.
                self.unreadable.append(str(path))
                continue
            if crash and crash.ts >= since:
                out.append(crash)
        return sorted(out, key=lambda c: c.ts)


def group(crashes: Iterable[Crash]) -> list[CrashGroup]:
    """One row per program and origin. Programs in use come first, then the ones
    that crashed most."""
    by: dict[tuple[str, str, str], list[Crash]] = {}
    for c in sorted(crashes, key=lambda c: c.ts):
        by.setdefault((c.origin, c.name, c.path), []).append(c)
    rows = [
        CrashGroup(
            name=name,
            path=path,
            version=cs[-1].version,
            reason=cs[-1].reason,
            origin=origin,
            count=len(cs),
            first=cs[0].ts,
            last=cs[-1].ts,
        )
        for (origin, name, path), cs in by.items()
    ]
    return sorted(rows, key=lambda g: (g.origin != APP, -g.count, -g.last))


def _clock(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")


def one_line(g: CrashGroup) -> str:
    """For a finding or the recorder's log."""
    again = "keeps crashing: " if g.repeats else ""
    version = f" {g.version}" if g.version else ""
    return (
        f"{again}{g.name}{version} crashed {g.count}x, last {_clock(g.last)}, "
        f"{g.reason} ({g.path or 'path unknown'})"
    )


def tests_line(groups: list[CrashGroup], shown: int = 4) -> str:
    """Every TEST group in one line, the worst first."""
    total = sum(g.count for g in groups)
    # Each simulator runs its own copy of a program, under its own path.
    names: dict[str, int] = {}
    for g in groups:
        names[g.name] = names.get(g.name, 0) + g.count
    top = sorted(names.items(), key=lambda kv: -kv[1])
    listed = ", ".join(f"{name} {n}x" for name, n in top[:shown])
    more = f", {len(top) - shown} more" if len(top) > shown else ""
    s = "" if total == 1 else "es"
    return f"{total} crash{s} in tests, builds and agents' programs: {listed}{more}"


def render(groups: list[CrashGroup], tests_shown: int | None = None) -> list[str]:
    """The table `crashes` prints: programs in use, then the rest. A Mac that runs
    simulators has a hundred rows of the rest, so tests_shown can cut them."""
    out: list[str] = []
    for origin, title in (
        (APP, "Installed apps, tools and macOS itself"),
        (TEST, "Started by tests, builds and coding agents"),
    ):
        rows = [g for g in groups if g.origin == origin]
        total = sum(g.count for g in rows)
        out += ["", f"{title}: {total or 'no'} crash{'' if total == 1 else 'es'}"]
        if not rows:
            continue
        out.append(f"  {'TIMES':>5}  {'FIRST':<11}  {'LAST':<11}  PROGRAM")
        cut = tests_shown if origin == TEST else None
        for g in rows[:cut]:
            mark = "⚠" if g.repeats else " "
            version = f" {g.version}" if g.version else ""
            out.append(
                f"{mark} {g.count:>5}  {_clock(g.first):<11}  {_clock(g.last):<11}  "
                f"{g.name}{version}: {g.reason}"
            )
            out.append(f"{'':<35}{g.path or 'path unknown'}")
        if cut is not None and len(rows) > cut:
            out.append(f"{'':<35}and {len(rows) - cut} more programs: --all")
    return out[1:]
