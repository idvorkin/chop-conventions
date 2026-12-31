#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = [
#     "typer>=0.12",
# ]
# ///
"""
Machine doctor — historical resource forensics: who was hot, and when?

Point-in-time tools (`ps aux --sort=-%cpu`) cannot answer "why was the box slow
twenty minutes ago" — the evidence expires before anyone looks. This tool
records history while it runs and answers retroactively:

    machine_doctor.py watch                    # sample every 30s; spike -> full tree dump
    machine_doctor.py report --since 6h        # who has been hot, ranked by comm
    machine_doctor.py at 07:16                 # what was running then
    machine_doctor.py snapshot                 # right now + generic leak checks
    machine_doctor.py mem                      # RSS grouped by app, with a TOTAL row
    machine_doctor.py snapshot --profile gascity   # + Gas City leak hunt
    machine_doctor.py sleeps --since 24h       # macOS: why it slept; who forced it
    machine_doctor.py crashes --since 7d       # macOS: programs that crashed, how often
    machine_doctor.py overload                 # macOS: overload emergencies and what was done
    machine_doctor.py names                    # macOS: background items shown as uv, python, sh
    machine_doctor.py tripwire snapshot        # what changed that looks fishy? (read-only)

Linux reads /proc; macOS reads ps/top/sysctl/vm_stat and one Mach call, and
ranks memory by footprint (compressed pages included), not RSS.

On-demand only: no daemon, zero idle cost. An incident nobody was watching
leaves no history — `report` and `at` say so plainly rather than implying the
box was quiet.

All cpu%% figures are measured over the sampling interval (never ps-style
lifetime averages). Every printed or persisted command line is redacted first.

Exit codes: 0 ok; 1 findings/no-data; 2 bad arguments (or `sleeps` off macOS).
"""

import ctypes
import dataclasses
import ctypes.util
import getpass
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import md_crash
import md_names
import md_overload
import md_sims
import md_stale
import md_store as store
import md_tripwire
from md_probe import (
    CpuTotals,
    DevServer,
    fmt_age,
    parse_lsof_fields,
    parse_lsof_listeners,
    parse_ss_listeners,
    parse_status_mem,
    MemInfo,
    ProcSample,
    mem_by_app,
    SleepEvent,
    SpikeConfig,
    SpikeState,
    cpu_totals_from_ticks,
    detect_spike,
    etime_s,
    idle_pct_between,
    AlertState,
    alert_sent,
    alert_step,
    app_labels,
    app_totals,
    hazards,
    interval_cpu_pct,
    mac_app_name,
    parse_cpu_totals,
    parse_catcher_log,
    parse_df,
    parse_duration,
    parse_loadavg,
    parse_meminfo,
    parse_pid_stat,
    parse_pmset_sleeps,
    parse_ps_rows,
    parse_pswpout,
    parse_speed_limit,
    parse_swapusage,
    parse_thermal_pressure,
    parse_top_mem,
    parse_vm_stat,
    pressure_name,
    redact,
    render_tree,
    resolve_at,
    select_mounts,
    swap_out_kb_s,
    thermal_name,
    top_n,
)
from profiles import (
    PROFILES,
    USER_SOCKETS,
    Finding,
    HostFacts,
    crash_findings,
    dev_server_findings,
    fold_wrappers,
    is_deleted_cwd,
    server_kind,
    server_target,
)

if TYPE_CHECKING:  # typer stays lazy at runtime
    import typer

OK = "✓"
WARN = "⚠"
BAD = "✗"
NOTE = "·"

IS_DARWIN = sys.platform == "darwin"
HERTZ = os.sysconf("SC_CLK_TCK")
PAGE_KB = os.sysconf("SC_PAGE_SIZE") // 1024
SELF_PID = os.getpid()
# On macOS the per-process memory column is the footprint (compressed pages
# included), not RSS: label it so nobody compares it with a Linux RSS.
MEM_LABEL = "MEM" if IS_DARWIN else "RSS"

# While a spike persists, at most one full dump per this many seconds — a
# one-hour build must not flush all 50 retained dumps.
DUMP_THROTTLE_S = 600
# watch keeps every app at or above this, so averages stay exact for any app
# big enough to matter; the rest fold into "(everything else)".
APP_MIN_KB = 50 * 1024  # ~40 apps per sample on a busy Mac: ~1M rows a week

# While an alert condition persists, re-alert at most this often.
ALERT_THROTTLE_S = 1800

DEFAULT_DB = str(store.DEFAULT_STATE_DIR / "samples.db")
DEFAULT_STATE = str(store.DEFAULT_STATE_DIR)
TRIPWIRE_FILE = "tripwire.json"

# The sampler must not appear in its own rankings. Exclusion is by pid at
# insert time (the comm is just "python3.x", which would over-match).
REPORT_EXCLUDE = frozenset({"machine_doctor"})

# How far back snapshot looks for forced/thermal sleeps.
SLEEP_LOOKBACK = timedelta(hours=24)
# The window for crashes in snapshot and in watch's log.
CRASH_LOOKBACK_S = 24 * 3600
CATCHER = Path(__file__).resolve().parent / "sleep-catcher.sh"
CATCHER_LOG = Path("~/Library/Logs/sleep-catcher/sleep-catcher.log").expanduser()


# ---------------------------------------------------------------------------
# Collection (all I/O lives here). Linux reads /proc; macOS has no /proc, so
# the same facts come from ps/top/sysctl/vm_stat and one Mach call.
# ---------------------------------------------------------------------------


def _read(path: str) -> str:
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def _run(cmd: list[str], timeout: int = 20) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout
    except (subprocess.SubprocessError, OSError):
        return ""


def _sysctl_int(name: str) -> int | None:
    out = _run(["sysctl", "-n", name]).strip()
    return int(out) if out.lstrip("-").isdigit() else None


def _pids_named(name: str) -> list[int]:
    out = _run(["pgrep", "-x", name])
    return [int(p) for p in out.split() if p.isdigit()]


def _cmdline(pid: int) -> str:
    if IS_DARWIN:
        return _run(["ps", "-o", "command=", "-p", str(pid)]).strip()
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()


def _cmdlines(pids: list[int]) -> dict[int, str]:
    """Batch form for spike dumps: one ps call on macOS, not one per process."""
    if not IS_DARWIN:
        return {pid: _cmdline(pid) for pid in pids}
    want = set(pids)
    out: dict[int, str] = {}
    for line in _run(["ps", "-Ao", "pid=,command="]).splitlines():
        pid_s, _, cmd = line.strip().partition(" ")
        if pid_s.isdigit() and int(pid_s) in want:
            out[int(pid_s)] = cmd.strip()
    return out


def _cwd(pid: int) -> str:
    if IS_DARWIN:
        out = _run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"])
        return next((ln[1:] for ln in out.splitlines() if ln.startswith("n")), "")
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


def _uptime_s() -> float:
    text = _read("/proc/uptime")
    return float(text.split()[0]) if text else 0.0


if IS_DARWIN:
    _LIBC = ctypes.CDLL(ctypes.util.find_library("c"))
    _LIBC.mach_host_self.restype = ctypes.c_uint
    _MACH_HOST = _LIBC.mach_host_self()


def _darwin_cpu_totals() -> CpuTotals:
    """host_statistics(HOST_CPU_LOAD_INFO): cumulative user/system/idle/nice
    ticks, the Mach twin of /proc/stat's `cpu ` line. Includes kernel time,
    which matters: memory compression and swap show up as system CPU."""
    ticks = (ctypes.c_uint * 4)()
    count = ctypes.c_uint(4)  # HOST_CPU_LOAD_INFO_COUNT
    kr = _LIBC.host_statistics(_MACH_HOST, 3, ticks, ctypes.byref(count))
    if kr != 0:
        raise OSError(f"host_statistics failed: kern_return={kr}")
    user, system, idle, nice = ticks
    return cpu_totals_from_ticks(user, system, idle, nice)


def read_cpu_totals() -> CpuTotals:
    return _darwin_cpu_totals() if IS_DARWIN else parse_cpu_totals(_read("/proc/stat"))


def read_swapout() -> tuple[int | None, int]:
    """(cumulative pages swapped out, page size in KB)."""
    if IS_DARWIN:
        vm = parse_vm_stat(_run(["vm_stat"]))
        return vm.get("swapouts"), vm["page_kb"]
    return parse_pswpout(_read("/proc/vmstat")), PAGE_KB


def read_mem() -> MemInfo:
    if not IS_DARWIN:
        return parse_meminfo(_read("/proc/meminfo"))
    total_kb = (_sysctl_int("hw.memsize") or 0) // 1024
    # kern.memorystatus_level is the kernel's "memory free percentage" — the
    # figure `memory_pressure` prints; vm_stat's free pages are misleadingly low.
    free_pct = _sysctl_int("kern.memorystatus_level")
    swap_total, swap_free = parse_swapusage(_run(["sysctl", "vm.swapusage"]))
    return MemInfo(
        mem_total_kb=total_kb,
        mem_avail_kb=total_kb * free_pct // 100 if free_pct is not None else 0,
        swap_total_kb=swap_total,
        swap_free_kb=swap_free,
        pressure=pressure_name(_sysctl_int("kern.memorystatus_vm_pressure_level")),
    )


def read_thermal() -> int | None:
    """macOS thermal pressure 0..4; None off-mac or when unreadable."""
    if not IS_DARWIN:
        return None
    return parse_thermal_pressure(
        _run(["notifyutil", "-g", "com.apple.system.thermalpressurelevel"])
    )


# The volume that fills: on macOS `/` is the sealed system snapshot.
DATA_MOUNT = "/System/Volumes/Data" if IS_DARWIN else "/"


def read_disk_free_gb() -> float | None:
    try:
        return shutil.disk_usage(DATA_MOUNT).free / 1e9
    except OSError:
        return None


def send_alert(cmd: str, text: str) -> bool:
    """Pipe text to the user's alert command (e.g. `larry post --thread X`).
    True on success. A failing alert is reported, never fatal, and the short
    timeout keeps a hung command from punching a hole in the samples."""
    try:
        # The alert text (with process names in it) goes on stdin, never into
        # the shell command line, so shell=True stays injection-free.
        # Own process group: on timeout kill the whole tree, or a hung child
        # still holding the pipes would block us past the timeout anyway.
        p = subprocess.Popen(
            cmd,
            shell=True,
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as e:
        print(f"[{time.strftime('%H:%M:%S')}] alert-cmd failed: {e}", flush=True)
        return False
    try:
        out, err = p.communicate(text, timeout=15)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:  # already gone between the timeout and the kill
            pass
        p.wait()
        print(
            f"[{time.strftime('%H:%M:%S')}] alert-cmd timed out after 15s", flush=True
        )
        return False
    if p.returncode != 0:
        print(
            f"[{time.strftime('%H:%M:%S')}] alert-cmd exit {p.returncode}: "
            f"{(err or out).strip()[:200]}",
            flush=True,
        )
    return p.returncode == 0


def read_load1() -> float:
    """1-minute load. Never raises: a sysctl that timed out gives "" (see _run),
    and an IndexError here would end `watch`. -1.0 means unreadable."""
    try:
        if IS_DARWIN:
            text = _run(["sysctl", "-n", "vm.loadavg"]).strip("{} \n")
        else:
            text = _read("/proc/loadavg")
        return parse_loadavg(text)[0]
    except (IndexError, ValueError, OSError):
        pass
    try:
        return round(os.getloadavg()[0], 2)
    except OSError:
        return -1.0


def _walk_procs_linux(
    prev_jiffies: dict[int, int], prev_t: float | None
) -> tuple[list[ProcSample], dict[int, int], list[int], float]:
    t_read = time.monotonic()
    dt_s = t_read - prev_t if prev_t is not None else 0.0
    uptime_s = _uptime_s()
    samples: list[ProcSample] = []
    jmap: dict[int, int] = {}
    zombies: list[int] = []
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        text = _read(f"/proc/{pid}/stat")
        if not text:
            continue  # exited between scandir and read
        try:
            st = parse_pid_stat(text, PAGE_KB)
        except (ValueError, IndexError):
            continue
        jmap[pid] = st.cpu_jiffies
        if st.state == "Z":
            zombies.append(pid)
        samples.append(
            ProcSample(
                pid=pid,
                ppid=st.ppid,
                comm=st.comm,
                cpu_pct=interval_cpu_pct(
                    prev_jiffies.get(pid), st.cpu_jiffies, dt_s, HERTZ
                ),
                rss_kb=st.rss_kb,
                etime_s=etime_s(st, uptime_s, HERTZ),
            )
        )
    return samples, jmap, zombies, t_read


def _walk_procs_darwin(
    prev_ticks: dict[int, int], prev_t: float | None
) -> tuple[list[ProcSample], dict[int, int], list[int], float]:
    """ps gives cumulative CPU time (differenced into interval CPU%, as on
    Linux); top gives each process's footprint, which unlike RSS counts
    compressed pages — the only way a VM hogging the compressor shows up.

    top takes ~0.4s, so it runs first and the interval is timed at the ps
    read itself; timing around the whole walk would skew CPU% by that much."""
    footprint = parse_top_mem(_run(["top", "-l", "1", "-stats", "pid,mem"]))
    t_read = time.monotonic()
    dt_s = t_read - prev_t if prev_t is not None else 0.0
    rows = parse_ps_rows(
        _run(["ps", "-Ao", "pid=,ppid=,stat=,time=,etime=,rss=,comm="])
    )
    samples: list[ProcSample] = []
    tmap: dict[int, int] = {}
    zombies: list[int] = []
    for r in rows:
        ticks = round(r.cpu_s * 100)  # centiseconds, so interval_cpu_pct(hertz=100)
        tmap[r.pid] = ticks
        if r.state == "Z":
            zombies.append(r.pid)
        samples.append(
            ProcSample(
                pid=r.pid,
                ppid=r.ppid,
                comm=r.comm,
                cpu_pct=interval_cpu_pct(prev_ticks.get(r.pid), ticks, dt_s, 100),
                rss_kb=footprint.get(r.pid, r.rss_kb),
                etime_s=r.etime_s,
                app=mac_app_name(r.path, r.comm),
            )
        )
    return samples, tmap, zombies, t_read


def _with_app_labels(procs: list[ProcSample]) -> list[ProcSample]:
    """Linux has no .app path: label by command line, as `mem` does, so
    python3:serve.py, pytest (with its xdist workers), jekyll and dolt stay
    distinct apps in history."""
    if IS_DARWIN:
        return procs
    labels = app_labels(procs, _cmdlines([p.pid for p in procs]))
    return [dataclasses.replace(p, app=labels[p.pid]) for p in procs]


def walk_procs(
    prev: dict[int, int], prev_t: float | None
) -> tuple[list[ProcSample], dict[int, int], list[int], float]:
    """One pass over every process. Returns (samples, cpu-counter-by-pid,
    zombies, read-time); feed counters and read-time back in next call for
    interval CPU%. First call: ({}, None), cpu_pct is None for everything."""
    return (
        _walk_procs_darwin(prev, prev_t)
        if IS_DARWIN
        else _walk_procs_linux(prev, prev_t)
    )


def _tmux_socket_dir() -> Path:
    return Path(f"/tmp/tmux-{os.getuid()}")


def _socket_live(name: str) -> bool:
    try:
        r = subprocess.run(
            ["tmux", "-L", name, "ls"], capture_output=True, text=True, timeout=10
        )
        return r.returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


def _orbstack_running() -> bool | None:
    """None off macOS or when the orb CLI is absent, else whether `orb status`
    says Running. Inside an OrbStack Linux machine `orb` reports the host's VM,
    whose cap is this guest's own RAM - not a host-vs-VM comparison.
    `orb status` is the one orb command that never starts the VM — `orb config
    show`, `orb list` and docker under OrbStack can all boot a stopped 12GB VM,
    and a diagnostic must not change what it diagnoses."""
    if not IS_DARWIN or not shutil.which("orb"):
        return None
    return _run(["orb", "status"], timeout=10).strip() == "Running"


def _orbstack_mem_mib() -> dict[str, int]:
    if not _orbstack_running():
        return {}
    m = re.search(
        r"^memory_mib:\s*(\d+)", _run(["orb", "config", "show"], timeout=10), re.M
    )
    return {"OrbStack VM": int(m.group(1))} if m and int(m.group(1)) > 0 else {}


def read_sleeps(since: datetime) -> list[SleepEvent]:
    cutoff = since.strftime("%Y-%m-%d %H:%M:%S")
    return [
        e
        for e in parse_pmset_sleeps(_run(["pmset", "-g", "log"], timeout=60))
        if e.when >= cutoff
    ]


def unified_log_process(pid: int, when: str) -> str:
    """Name a pid from whatever it wrote to the unified log in the 30s before
    `when` — the requester of a forced sleep has exited long before anyone
    asks, but its log lines survive (for days, not forever)."""
    try:
        end = datetime.strptime(when, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return ""
    start = end - timedelta(seconds=30)
    out = _run(
        [
            "/usr/bin/log",
            "show",
            "--style",
            "compact",
            "--start",
            start.strftime("%Y-%m-%d %H:%M:%S"),
            "--end",
            end.strftime("%Y-%m-%d %H:%M:%S"),
            "--predicate",
            f"processID == {pid}",
        ],
        timeout=60,
    )
    for line in out.splitlines()[1:]:
        f = line.split()
        if len(f) > 3 and "[" in f[3]:  # 'bash[40700:117b267]'
            return f[3].split("[", 1)[0]
    return ""


def read_booted_sims() -> list[str]:
    """Names of booted iOS/watchOS simulators. `simctl list` only reads device
    state; it never boots one."""
    if not IS_DARWIN or not shutil.which("xcrun"):
        return []
    out = _run(["xcrun", "simctl", "list", "devices", "booted", "-j"], timeout=20)
    try:
        devices = json.loads(out).get("devices", {})
    except ValueError:
        return []
    return [
        d["name"] for ds in devices.values() for d in ds if d.get("state") == "Booted"
    ]


def read_containers() -> list[str]:
    """One line per running container (name cpu mem). A VM's host process only
    says the VM is busy; this says which container inside it."""
    if not shutil.which("docker"):
        return []
    if _orbstack_running() is False:
        return []  # docker would wake the stopped OrbStack VM
    out = _run(
        [
            "docker",
            "stats",
            "--no-stream",
            "--format",
            "{{.Name}} cpu={{.CPUPerc}} mem={{.MemUsage}}",
        ],
        timeout=15,
    )
    return [ln for ln in out.splitlines() if ln.strip()]


def _listen_ports(pids: list[int]) -> dict[int, list[int]]:
    """{pid: listening TCP ports} for these pids, in one call."""
    if IS_DARWIN:
        csv = ",".join(map(str, pids))
        out = _run(
            ["lsof", "-nP", "-a", "-p", csv, "-iTCP", "-sTCP:LISTEN", "-F", "pn"]
        )
        return parse_lsof_listeners(out)
    # ponytail: no ss (minimal containers) means no ports; /proc/net/tcp plus
    # fd inode matching is the upgrade if that ever matters.
    if not shutil.which("ss"):
        return {}
    return parse_ss_listeners(_run(["ss", "-ltnpH"]))


def _cwds(pids: list[int]) -> dict[int, str]:
    """Batched on macOS (one lsof, not one per process)."""
    if not IS_DARWIN:
        return {pid: _cwd(pid) for pid in pids}
    out = _run(["lsof", "-a", "-p", ",".join(map(str, pids)), "-d", "cwd", "-F", "pn"])
    return {pid: names[0] for pid, names in parse_lsof_fields(out).items() if names}


def _git_where(path: str) -> tuple[str, str]:
    """(toplevel, branch) of the repo holding path; ("", "") outside one."""
    if not path or is_deleted_cwd(path) or not os.path.isdir(path):
        return "", ""
    out = _run(
        ["git", "-C", path, "rev-parse", "--show-toplevel", "--abbrev-ref", "HEAD"],
        timeout=5,
    ).splitlines()
    if len(out) < 2:
        return "", ""
    return out[0], "(detached)" if out[1] == "HEAD" else out[1]


def read_dev_servers(procs: list[ProcSample]) -> list[DevServer]:
    """Jekyll previews, lavish servers and pollers, http.server and serve.py:
    port, age, memory with swap, and the repo/branch each serves. Oldest first."""
    cmdlines = _cmdlines([p.pid for p in procs])
    hits = [
        (p, kind)
        for p in procs
        if p.pid != SELF_PID and (kind := server_kind(p.comm, cmdlines.get(p.pid, "")))
    ]
    if not hits:
        return []
    pids = [p.pid for p, _ in hits]
    ports = _listen_ports(pids)
    cwds = _cwds(pids)
    servers = []
    for p, kind in hits:
        rss, swap = p.rss_kb, 0  # macOS footprint already counts compressed pages
        if not IS_DARWIN:
            st_rss, swap = parse_status_mem(_read(f"/proc/{p.pid}/status"))
            rss = st_rss or rss
        servers.append(
            DevServer(
                pid=p.pid,
                kind=kind,
                etime_s=p.etime_s,
                rss_kb=rss,
                swap_kb=swap,
                ports=tuple(ports.get(p.pid, ())),
                cwd=cwds.get(p.pid, ""),
                cmdline=redact(cmdlines.get(p.pid, "")),
            )
        )
    servers = fold_wrappers(servers, {p.pid: p.ppid for p in procs})
    seen: dict[str, tuple[str, str]] = {}
    out = []
    for s in servers:
        target = server_target(s.kind, s.cmdline, s.cwd)
        if target not in seen:
            seen[target] = _git_where(target)
        repo, branch = seen[target]
        out.append(dataclasses.replace(s, repo=repo, branch=branch))
    return sorted(out, key=lambda s: -s.etime_s)


def render_dev_servers(servers: list[DevServer]) -> list[str]:
    """Summary line plus one row per server, oldest first."""
    if not servers:
        return ["dev servers: none"]
    kinds: dict[str, int] = {}
    for s in servers:
        kinds[s.kind] = kinds.get(s.kind, 0) + 1
    mix = ", ".join(f"{k} {n}" for k, n in sorted(kinds.items(), key=lambda kv: -kv[1]))
    rss = sum(s.rss_kb for s in servers) // 1024
    swap = sum(s.swap_kb for s in servers) // 1024
    swap_s = "" if IS_DARWIN else f" + {swap}MB swap"
    lines = [
        f"dev servers: {len(servers)} ({mix}) — {rss}MB {MEM_LABEL}{swap_s}",
        f"{'KIND':<12} {'PID':>8} {'PORT':>6} {'AGE':>7} {MEM_LABEL:>7} {'SWAP':>7}  "
        "BRANCH  WHERE",
    ]
    home = str(Path.home())
    for s in servers:
        port = str(s.ports[0]) if s.ports else "-"
        loc = s.repo or s.cwd or "?"
        if loc.startswith(home):
            loc = "~" + loc[len(home) :]
        swap_col = "-" if IS_DARWIN else f"{s.swap_kb // 1024}MB"
        lines.append(
            f"{s.kind:<12} {s.pid:>8} {port:>6} {fmt_age(s.etime_s):>7} "
            f"{s.rss_kb // 1024:>5}MB {swap_col:>7}  {s.branch or '-'}  {loc}"
        )
    return lines


def collect_facts(
    procs: list[ProcSample],
    zombies: list[int],
    *,
    load1: float,
    idle_pct: int | None,
    mem: MemInfo,
) -> HostFacts:
    """Fill HostFacts for the profiles: host health plus gc cmdlines, dolt
    cwds and tmux orphans for the gascity profile."""
    facts = HostFacts(
        procs=procs,
        zombies=zombies,
        load1=load1,
        idle_pct=idle_pct,
        mem_total_kb=mem.mem_total_kb,
        mem_avail_kb=mem.mem_avail_kb,
        swap_total_kb=mem.swap_total_kb,
        swap_free_kb=mem.swap_free_kb,
        pressure=mem.pressure,
    )
    facts.disks = select_mounts(parse_df(_run(["df", "-Pkl"])))
    facts.vm_mem_mib = _orbstack_mem_mib()
    if IS_DARWIN:
        facts.compressor_kb = parse_vm_stat(_run(["vm_stat"])).get("compressor_kb")
        facts.speed_limit = parse_speed_limit(_run(["pmset", "-g", "therm"]))
        facts.thermal = read_thermal()
        facts.sleeps = read_sleeps(datetime.now() - SLEEP_LOOKBACK)
        facts.booted_sims = read_booted_sims()
        facts.sim_posters_kb = {
            f"{d.name} ({d.udid[:8]})": d.poster_kb
            for d in md_sims.read_devices()
            if d.poster_kb
        }
        facts.stale_items, facts.stale_unchecked = md_stale.read_stale(_run)
        facts.poor_names = md_names.read_names(_run)
        facts.sim_mem_kb = sum(p.rss_kb for p in procs if p.app == "iOS Simulator")
        reader = md_crash.CrashReader()
        facts.crashes = md_crash.group(reader.read(time.time() - CRASH_LOOKBACK_S))
        facts.crashes_unread = reader.unreadable

    facts.cmdlines = {pid: _cmdline(pid) for pid in _pids_named("gc")}
    for p in procs:
        # Linux only: " (deleted)" is a /proc readlink marker that macOS never
        # reports, and there each _cwd is an lsof run, one per process. An lsof
        # that meets a wedged file system (a hung FSKit DeviceFS, 2026-11) sits
        # in uninterruptible wait forever, so the scan left orphans behind.
        if not IS_DARWIN:
            cwd = _cwd(p.pid)  # unreadable for other users' procs: "" -> skipped
            if is_deleted_cwd(cwd):
                facts.deleted_cwds[p.pid] = cwd
    facts.dev_servers = read_dev_servers(procs)
    facts.dolt_cwds = {pid: _cwd(pid) for pid in _pids_named("dolt")}

    sock_dir = _tmux_socket_dir()
    if sock_dir.is_dir():
        for sock in sorted(p.name for p in sock_dir.iterdir()):
            if sock not in USER_SOCKETS and not _socket_live(sock):
                facts.stale_sockets.append(sock)

    # An orphaned city tmux server: PPID 1, argv names a -L socket that is not
    # the user's own default/ssh socket.
    ppid_of = {p.pid: p.ppid for p in procs}
    for pid in _pids_named("tmux"):
        cl = _cmdline(pid)
        m = re.search(r"-L\s+(\S+)", cl)
        if not m or m.group(1) in USER_SOCKETS:
            continue
        if ppid_of.get(pid) == 1:
            facts.orphan_tmux[pid] = m.group(1)
    return facts


def _sims_running() -> set[str] | None:
    """UDIDs with a live launchd_sim; None when ps gave nothing (refuse to prune)."""
    out = _run(["ps", "-axo", "command="])
    return md_sims.running_udids(out) if out.strip() else None


def _watch_prune_sims(
    root: Path | None = None,
    running: Callable[[], set[str] | None] | None = None,
) -> int:
    """One `watch --prune-sims` pass: print what was cleared; never raise.
    Returns KB freed."""
    # Resolved at call time, not def time, so a test that patches
    # md_sims.DEVICES_ROOT or _sims_running really redirects this delete.
    if root is None:
        root = md_sims.DEVICES_ROOT
    if running is None:
        running = _sims_running
    try:
        done = md_sims.prune_all(root, running)
    except Exception as e:  # a cleanup bug must not stop the watcher
        print(f"[{time.strftime('%H:%M:%S')}] sims prune failed: {e}", flush=True)
        return 0
    cleared = [(d, kb) for d, kb, why in done if not why]
    # A running device is kept every pass by design; anything else (ps failed,
    # delete failed, a symlink) would repeat silently while the caches grow.
    for d, _kb, why in done:
        if why and not why.startswith("state is") and "launchd_sim" not in why:
            print(f"[{time.strftime('%H:%M:%S')}] kept {d.name}: {why}", flush=True)
    if cleared:
        names = ", ".join(f"{d.name} {kb / 1048576:.1f}GB" for d, kb in cleared)
        print(
            f"[{time.strftime('%H:%M:%S')}] cleared simulator wallpaper caches: {names}",
            flush=True,
        )
    return sum(kb for _, kb in cleared)


def _finding_line(f: Finding) -> str:
    return f"{ {'fail': BAD, 'warn': WARN}.get(f.severity, NOTE) } {f.message}"


def _watch_crashes(conn: sqlite3.Connection, reader: md_crash.CrashReader) -> None:
    """One `watch` pass over the crash reports: store the new ones and log them.

    They never go to --alert-cmd. macOS's own crash pop-ups are switched off on
    purpose, and an alert per crash would bring them back."""
    try:
        new = store.insert_crashes(conn, reader.read())
        since = time.time() - CRASH_LOOKBACK_S
        day = md_crash.group(store.crashes_since(conn, since))
    except sqlite3.Error as e:
        reader.forget()
        print(f"[{time.strftime('%H:%M:%S')}] crashes not stored: {e}", flush=True)
        return
    fresh = {(c.origin, c.name, c.path) for c in new if c.ts >= since}
    older = sum(c.ts < since for c in new)
    if older:
        print(
            f"[{time.strftime('%H:%M:%S')}] stored {older} crashes from before "
            "the last 24h",
            flush=True,
        )
    for f in crash_findings([g for g in day if (g.origin, g.name, g.path) in fresh]):
        print(f"[{time.strftime('%H:%M:%S')}] {_finding_line(f)}", flush=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_app() -> "typer.Typer":
    import typer

    app = typer.Typer(
        add_completion=False,
        help="Machine doctor — record resource history; answer 'who was hot at time T'.",
    )

    def _ts_label(ts: int) -> str:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")

    @app.command()
    def watch(
        interval: int = typer.Option(30, "--interval", help="Seconds between samples."),
        spike_cpu: float = typer.Option(
            300.0, "--spike-cpu", help="Per-process cpu%% spike trigger."
        ),
        alert_cmd: str = typer.Option(
            "",
            "--alert-cmd",
            help="Shell command fed the alert text on stdin on heat, critical memory "
            "or low disk: at once when new or worse, every 30 min while it lasts, "
            "and on recovery.",
        ),
        hold: str = typer.Option(
            "3m",
            "--hold",
            help="Heat and critical memory alert only after lasting this long (clear "
            "gaps under 60s don't restart it), and 'recovered' only after all clear "
            "this long. Low disk alerts at once. "
            "<int><s|m|h|d>; 0s disables.",
        ),
        prune_sims: str = typer.Option(
            "0s",
            "--prune-sims",
            help="Every this long, clear the wallpaper (poster) cache of each shut-down "
            "simulator, as `sims --prune` does; booted ones are kept. "
            "<int><s|m|h|d>; 0s (default) never.",
        ),
        db: str = typer.Option(DEFAULT_DB, "--db"),
        state_dir: str = typer.Option(DEFAULT_STATE, "--state-dir"),
    ) -> None:
        """Sample into the store; print only on state transitions."""
        try:
            hold_s = parse_duration(hold)
            prune_sims_s = parse_duration(prune_sims)
            overload_settings = md_overload.load_settings() if IS_DARWIN else None
        except ValueError as e:
            print(e, file=sys.stderr)
            raise typer.Exit(2)
        last_sims_prune = float("-inf")  # first pass on the first tick
        conn = store.connect(db)
        sdir = Path(state_dir)
        store.prune(conn, int(time.time()))
        store.prune_spike_dumps(sdir)
        crash_reader = md_crash.CrashReader() if IS_DARWIN else None
        if crash_reader:
            _watch_crashes(conn, crash_reader)

        cfg = SpikeConfig(cpu_pct=spike_cpu)
        sstate = SpikeState()
        t0 = time.monotonic()
        cpu_prev = read_cpu_totals()
        pswp_prev, _ = read_swapout()
        procs, jmap, _, jt = walk_procs({}, None)
        walk_ms = (time.monotonic() - t0) * 1000
        print(
            f"[{time.strftime('%H:%M:%S')}] watching: interval={interval}s "
            f"nproc={len(procs)} walk={walk_ms:.0f}ms db={db}",
            flush=True,
        )

        in_spike = False
        last_dump_ts = 0
        astate = AlertState()
        host = os.uname().nodename.split(".")[0]
        monitor = None
        overload_lock = (
            md_overload.only_one(Path(f"{db}.overload-lock"))
            if overload_settings
            else None
        )
        if overload_settings and not overload_lock:
            print("overload monitor: another watch runs it", flush=True)
        elif overload_settings:
            monitor = md_overload.OverloadMonitor(
                conn, overload_settings, host, cmdlines=_cmdlines, send=send_alert
            )
            # launchd stops a job with SIGTERM; leave through `finally`, which puts
            # lowered programs back.
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
            print(f"overload monitor on: {overload_settings.home_url}", flush=True)
        last_ts = int(time.time())
        last_mono = time.monotonic()
        try:
            while True:
                time.sleep(interval)
                t0 = time.monotonic()
                dt = t0 - last_mono
                cpu_cur = read_cpu_totals()
                pswp_cur, swap_page_kb = read_swapout()
                mem = read_mem()
                load1 = read_load1()
                thermal = read_thermal()
                disk_free = read_disk_free_gb()
                # An overloaded Mac can't always list its programs in time. Keep the
                # last counters then, or the next sample has no CPU figures either.
                procs, counters, _, read_t = walk_procs(jmap, jt)
                if counters:
                    jmap, jt = counters, read_t
                walk_ms = (time.monotonic() - t0) * 1000

                ts = int(time.time())
                if ts < last_ts:
                    print(
                        f"[{time.strftime('%H:%M:%S')}] clock moved backwards "
                        f"({_ts_label(last_ts)} -> {_ts_label(ts)}); history around this point is suspect",
                        flush=True,
                    )
                # Monotonic time stops while a Mac sleeps; the wall clock does not.
                # A gap means we slept: say so if it was a thermal emergency, since
                # nothing can alert during the sleep itself.
                if IS_DARWIN and ts - last_ts > 3 * interval:
                    hot_sleeps = [
                        e
                        for e in read_sleeps(datetime.fromtimestamp(last_ts))
                        if e.thermal
                    ]
                    if hot_sleeps:
                        msg = (
                            f"🔥 {host}: forced to sleep by heat {len(hot_sleeps)}x while "
                            f"I couldn't watch, last {hot_sleeps[-1].when} "
                            f"({hot_sleeps[-1].reason}). Was it closed with work running?"
                        )
                        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
                        if alert_cmd:
                            send_alert(alert_cmd, msg)
                idle = idle_pct_between(cpu_prev, cpu_cur)
                so = swap_out_kb_s(pswp_prev, pswp_cur, dt, swap_page_kb)
                sstate, reasons = detect_spike(
                    sstate,
                    cfg,
                    idle_pct=idle,
                    mem=mem,
                    swap_out=so,
                    procs=procs,
                    thermal=thermal,
                )
                spiking = bool(reasons)

                stored = [p for p in top_n(procs) if p.pid != SELF_PID]
                try:
                    store.insert_sample(
                        conn,
                        ts,
                        load1=load1,
                        idle_pct=idle,
                        mem_avail_kb=mem.mem_avail_kb,
                        swap_used_kb=max(0, mem.swap_total_kb - mem.swap_free_kb),
                        swap_out=so,
                        nproc=len(procs),
                        is_spike=spiking,
                        procs=stored,
                        thermal=thermal,
                        pressure=mem.pressure,
                        apps=app_totals(
                            _with_app_labels([p for p in procs if p.pid != SELF_PID]),
                            top=None,
                            min_kb=APP_MIN_KB,
                        ),
                    )
                except sqlite3.IntegrityError:
                    print(
                        f"[{time.strftime('%H:%M:%S')}] duplicate sample ts={ts} "
                        "(clock step?) — tick skipped, not overwritten",
                        flush=True,
                    )

                if monitor:
                    monitor.tick(
                        idle_pct=idle,
                        dt_s=dt,
                        procs=[p for p in procs if p.pid != SELF_PID],
                        now=ts,
                    )

                if spiking and (not in_spike or ts - last_dump_ts >= DUMP_THROTTLE_S):
                    cmdlines = _cmdlines([p.pid for p in procs])
                    header = (
                        f"# spike at {_ts_label(ts)}  reasons: {'; '.join(reasons)}\n"
                        f"# load1={load1} idle={idle}% mem_avail={mem.mem_avail_kb // 1024}MB "
                        f"pressure={mem.pressure or '-'} thermal={thermal_name(thermal)} "
                        f"swap_out={so}KB/s nproc={len(procs)} walk={walk_ms:.0f}ms\n\n"
                    )
                    dump = store.write_spike_dump(
                        sdir, ts, header + render_tree(procs, cmdlines)
                    )
                    last_dump_ts = ts
                    if not in_spike:
                        print(
                            f"[{time.strftime('%H:%M:%S')}] SPIKE: {'; '.join(reasons)} "
                            f"(walk={walk_ms:.0f}ms) dump={dump}",
                            flush=True,
                        )
                elif in_spike and not spiking:
                    # idle can be None (unmeasurable tick); never claim a
                    # recovery measurement that was not made.
                    idle_s = "?" if idle is None else f"{idle}%"
                    print(
                        f"[{time.strftime('%H:%M:%S')}] recovered: idle={idle_s} load1={load1}",
                        flush=True,
                    )
                astate, action, cur = alert_step(
                    astate,
                    hazards(cfg, thermal=thermal, mem=mem, disk_free_gb=disk_free),
                    now=ts,
                    hold_s=hold_s,
                    throttle_s=ALERT_THROTTLE_S,
                )
                if alert_cmd and action == "alert":
                    hot = ", ".join(
                        [
                            f"{p.comm} {p.cpu_pct:.0f}%"
                            for p in sorted(procs, key=lambda p: -(p.cpu_pct or 0))
                            if p.pid != SELF_PID and p.cpu_pct
                        ][:3]
                    )
                    if send_alert(
                        alert_cmd,
                        f"⚠ {host}: {'; '.join(h.text for h in cur.values())}. "
                        f"load1={load1:.0f}"
                        + (f", top: {hot}" if hot else "")
                        + (
                            ". Lid open, on a hard surface, and stop the builds"
                            " before it forces a thermal sleep."
                            if "thermal" in cur
                            else ""
                        ),
                    ):
                        astate = alert_sent(astate, action, cur, ts)
                elif alert_cmd and action == "recover":
                    if send_alert(
                        alert_cmd,
                        f"✓ {host}: recovered, thermal={thermal_name(thermal)} "
                        f"memory={mem.pressure or '-'} disk_free="
                        + ("?" if disk_free is None else f"{disk_free:.0f}GB")
                        + ".",
                    ):
                        astate = alert_sent(astate, action, cur, ts)
                if prune_sims_s and t0 - last_sims_prune >= prune_sims_s:
                    last_sims_prune = t0
                    _watch_prune_sims()
                if crash_reader:
                    _watch_crashes(conn, crash_reader)
                in_spike = spiking
                cpu_prev, pswp_prev = cpu_cur, pswp_cur
                last_ts, last_mono = ts, t0
        except KeyboardInterrupt:
            print("watch stopped.", file=sys.stderr)
        finally:
            if monitor:
                monitor.close(lambda: walk_procs({}, None)[0])
            store.prune(conn, int(time.time()))
            store.prune_spike_dumps(sdir)

    @app.command()
    def report(
        since: str = typer.Option(
            "6h", "--since", help="Window: <int><s|m|h|d>, e.g. 30m, 6h, 2d."
        ),
        top: int = typer.Option(10, "--top"),
        by_mem: bool = typer.Option(
            False, "--mem", help="Rank apps by memory (peak, average) instead of CPU."
        ),
        db: str = typer.Option(DEFAULT_DB, "--db"),
        state_dir: str = typer.Option(DEFAULT_STATE, "--state-dir"),
    ) -> None:
        """Who has been hot over the window — grouped by comm, ranked by ΣCPU%;
        with --mem, apps ranked by peak memory."""
        import typer as t

        try:
            seconds = parse_duration(since)
        except ValueError as e:
            print(e, file=sys.stderr)
            raise t.Exit(2)
        conn = store.connect(db)
        since_ts = int(time.time()) - seconds
        n = store.sample_count(conn, since_ts)
        if n == 0:
            print(
                f"no samples in the last {since} — watch was not running; "
                "an empty window is not a quiet box"
            )
            raise t.Exit(1)

        if by_mem:
            print(f"{n} samples in the last {since}; memory summed per app\n")
            print(f"{'APP':<28} {'PEAK':>9} {'AVG':>9}  PEAK AT")
            for r in store.app_report(conn, since_ts, top=top):
                print(
                    f"{r.app[:28]:<28} {r.peak_kb // 1024:>7}MB {r.avg_kb // 1024:>7}MB  "
                    f"{_ts_label(r.peak_ts)[11:]}"
                )
            return
        print(
            f"{n} samples in the last {since} (ΣCPU% ∝ CPU-seconds at a fixed interval)\n"
        )
        print(
            f"{'COMM':<24} {'ΣCPU%':>10} {'PEAK-' + MEM_LABEL:>10} {'SAMPLES':>8}  SPAN"
        )
        for r in store.report(conn, since_ts, top=top, exclude=REPORT_EXCLUDE):
            span = f"{_ts_label(r.first_ts)[11:]} → {_ts_label(r.last_ts)[11:]}"
            print(
                f"{r.comm[:24]:<24} {r.cpu_sum:>10.0f} {r.peak_rss_kb // 1024:>8}MB "
                f"{r.samples:>8}  {span}"
            )
        spikes = store.spike_count(conn, since_ts)
        if spikes:
            print(
                f"\n{spikes} spike sample(s) in window — dumps in {state_dir}/spikes/"
            )
        crashed = crash_findings(md_crash.group(store.crashes_since(conn, since_ts)))
        if crashed:
            print("\ncrashes in window:")
        for f in crashed:
            print(_finding_line(f))

    @app.command()
    def at(
        when: str = typer.Argument(..., help="'07:16', '07:16:38', or ISO-8601."),
        tolerance: int = typer.Option(
            60, "--tolerance", help="Max seconds to the nearest sample."
        ),
        db: str = typer.Option(DEFAULT_DB, "--db"),
        state_dir: str = typer.Option(DEFAULT_STATE, "--state-dir"),
    ) -> None:
        """What was running then — nearest sample, plus the dump if it spiked."""
        import typer as t

        try:
            target = resolve_at(when, datetime.now())
        except ValueError as e:
            print(f"bad time {when!r}: {e}", file=sys.stderr)
            raise t.Exit(2)
        conn = store.connect(db)
        row = store.nearest_sample(conn, int(target.timestamp()), tolerance_s=tolerance)
        if row is None:
            print(
                f"no sample near {target:%Y-%m-%d %H:%M:%S} (tolerance {tolerance}s) — "
                "an empty window is not a quiet box"
            )
            raise t.Exit(1)

        idle = "?" if row.idle_pct is None else f"{row.idle_pct}%"
        spike = "  SPIKE" if row.is_spike else ""
        print(
            f"{_ts_label(row.ts)}  load1={row.load1} idle={idle} "
            f"mem_avail={row.mem_avail_kb // 1024}MB swap_out={row.swap_out}KB/s "
            f"nproc={row.nproc} thermal={thermal_name(row.thermal)} "
            f"pressure={row.pressure or '-'}{spike}\n"
        )
        apps = store.apps_at(conn, row.ts)
        if apps:
            print(f"{'APP':<28} {MEM_LABEL:>9} {'PROCS':>6}")
            for app, kb, n in apps:
                print(f"{app[:28]:<28} {kb // 1024:>7}MB {n:>6}")
            print()
        print(f"{'PID':>8} {'CPU%':>6} {MEM_LABEL:>8} {'ETIME':>8}  COMM")
        for p in store.procs_at(conn, row.ts):
            cpu = "-" if p.cpu_pct is None else f"{p.cpu_pct:.0f}"
            print(
                f"{p.pid:>8} {cpu:>6} {p.rss_kb // 1024:>6}MB {p.etime_s:>7}s  {p.comm}"
            )
        if row.is_spike:
            dump = store.dump_path_for(Path(state_dir), row.ts)
            if dump.exists():
                print(f"\nfull tree at that instant: {dump}")

    @app.command()
    def mem(
        top: int = typer.Option(15, "--top", help="Rows before 'everything else'."),
        as_json: bool = typer.Option(False, "--json"),
    ) -> None:
        """Memory by app (not by PID), with everything-else and TOTAL rows."""
        if IS_DARWIN:
            procs, _, _, _ = walk_procs({}, None)
            rows = app_totals([p for p in procs if p.pid != SELF_PID], top)
            mi = read_mem()
            if as_json:
                print(
                    json.dumps(
                        {
                            "apps": [
                                {"app": a, "mem_kb": kb, "procs": n}
                                for a, kb, n in rows
                            ],
                            "total_kb": sum(kb for _, kb, _ in rows),
                            "pressure": mi.pressure,
                            "swap_used_kb": mi.swap_total_kb - mi.swap_free_kb,
                        },
                        indent=2,
                    )
                )
                return
            print(
                f"pressure={mi.pressure or '-'}  "
                f"swap={(mi.swap_total_kb - mi.swap_free_kb) // 1024}MB used of "
                f"{mi.swap_total_kb // 1024}MB  (footprint: compressed pages included, "
                "shared pages counted per process — a ranking, not a ledger)\n"
            )
            print(f"{'APP':<28} {'MEM':>9} {'PROCS':>6}")
            for app, kb, n in rows:
                print(f"{app[:28]:<28} {kb // 1024:>7}MB {n:>6}")
            total = sum(kb for _, kb, _ in rows)
            print(f"{'TOTAL':<28} {total // 1024:>7}MB")
            return
        procs, _, _, _ = walk_procs({}, None)
        procs = [p for p in procs if p.pid != SELF_PID]
        cmdlines = {p.pid: _cmdline(p.pid) for p in procs}
        rows, rest_kb, total_kb = mem_by_app(procs, cmdlines, top)
        mi = parse_meminfo(_read("/proc/meminfo"))
        used_kb = mi.mem_total_kb - mi.mem_avail_kb
        if as_json:
            print(
                json.dumps(
                    {
                        "apps": [
                            {"app": r.name, "rss_kb": r.rss_kb, "procs": r.count}
                            for r in rows
                        ],
                        "everything_else_kb": rest_kb,
                        "total_rss_kb": total_kb,
                        "mem_total_kb": mi.mem_total_kb,
                        "used_kb": used_kb,
                        "sreclaimable_kb": mi.sreclaimable_kb,
                    },
                    indent=2,
                )
            )
            return
        mb = lambda kb: f"{kb / 1024:,.0f}MB"  # noqa: E731
        print(f"{'APP':<32} {'RSS':>10} {'PROCS':>6}")
        for r in rows:
            print(f"{r.name[:32]:<32} {mb(r.rss_kb):>10} {r.count:>6}")
        print(f"{'everything else':<32} {mb(rest_kb):>10}")
        print(f"{'TOTAL (sum of RSS)':<32} {mb(total_kb):>10}")
        gap_kb = used_kb - total_kb
        print(
            f"\nused (MemTotal-MemAvailable) {mb(used_kb)} of {mb(mi.mem_total_kb)}; "
            f"used minus RSS {mb(gap_kb)}; reclaimable slab {mb(mi.sreclaimable_kb)}."
        )
        if gap_kb > 0:
            print(
                "used beyond RSS is kernel memory (slab, page tables, shmem), not a "
                "process leak; RSS double-counts shared pages."
            )

    @app.command()
    def sims(
        prune: bool = typer.Option(
            False,
            "--prune",
            help="Remove the wallpaper (poster) cache of every shut-down simulator.",
        ),
        below_free_gb: float = typer.Option(
            0.0,
            "--below-free-gb",
            help="With --prune: only prune when the data volume has less free than this.",
        ),
        lock: str = typer.Option(
            "",
            "--lock",
            help="With --prune: hold this flock(2) file while pruning (e.g. a build-lane "
            "lock); give up at once if another process holds it.",
        ),
        root: str = typer.Option(str(md_sims.DEVICES_ROOT), "--root", hidden=True),
    ) -> None:
        """Simulator wallpaper caches: size per device; --prune clears shut-down ones."""
        import fcntl

        import typer as t

        devices_root = Path(root)
        devs = md_sims.read_devices(devices_root)
        if not devs:
            print(f"no simulator devices under {devices_root}")
            return
        gb = lambda kb: f"{kb / 1048576:.1f}GB"  # noqa: E731
        print(f"{'POSTERS':>8}  {'STATE':<12} {'RUNTIME':<14} NAME (UDID)")
        for d in devs:
            print(
                f"{gb(d.poster_kb):>8}  {d.state_name:<12} {d.runtime:<14} {d.name} ({d.udid})"
            )
        print(f"{gb(sum(d.poster_kb for d in devs)):>8}  total")
        if not prune:
            return
        if below_free_gb:
            free = read_disk_free_gb()
            if free is None:
                print("free space unreadable: nothing pruned", file=sys.stderr)
                raise t.Exit(1)
            if free >= below_free_gb:
                print(f"\n{free:.1f}GB free >= {below_free_gb:g}GB: nothing pruned")
                return
        held = None
        if lock:
            try:
                held = open(lock, "a")
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:  # BlockingIOError: someone holds it
                busy = isinstance(e, BlockingIOError)
                why = "is held by another process" if busy else f"unusable ({e})"
                print(f"{lock} {why}: nothing pruned", file=sys.stderr)
                raise t.Exit(1)

        try:
            freed = 0
            print()
            for d, kb, why in md_sims.prune_all(devices_root, _sims_running):
                if why:
                    print(f"{NOTE} kept {d.name}: {why}")
                else:
                    freed += kb
                    print(f"{OK} cleared {d.name}: {gb(kb)}")
            print(f"freed {gb(freed)}")
        finally:
            if held:
                held.close()

    @app.command()
    def stale() -> None:
        """macOS: leftovers of deleted apps, and rogue background programs.
        Read-only. Exit 1 if there are any."""
        import typer as t

        if not IS_DARWIN:
            print("stale: macOS only", file=sys.stderr)
            raise t.Exit(2)
        items, skipped = md_stale.read_stale(_run)
        for i in items:
            mark = NOTE if i.kind in ("privacy denial", "files") else WARN
            print(f"{mark} {i.kind:<15} {i.name} — {i.detail}")
        for name in skipped:
            print(f"{NOTE} {name}: not checked, no permission to read them")
        if any(i.kind not in ("privacy denial", "files") for i in items):
            print("\nfixes: doctor-macos.md §7")
            raise t.Exit(1)
        if not skipped:
            print(f"{OK} no leftovers and no rogue background programs")

    @app.command()
    def names() -> None:
        """macOS: background items shown as uv, python, sh or a script's file name.
        Read-only. Exit 1 if one goes by the name of what starts it."""
        import typer as t

        if not IS_DARWIN:
            print("names: macOS only", file=sys.stderr)
            raise t.Exit(2)
        items = md_names.read_names(_run)
        for i in sorted(items, key=lambda i: not i.launcher):
            print(f"{WARN if i.launcher else NOTE} {md_names.one_line(i)}")
        if not items:
            print(f"{OK} every launch item goes by a name of its own")
            return
        print(f"\n{md_names.HOW_TO}\nMore: doctor-macos.md §10")
        if any(i.launcher for i in items):
            raise t.Exit(1)

    trip = typer.Typer(
        no_args_is_help=True,
        help="What changed since the accepted list: start-up items, ways in, "
        "open ports, protection. Only reads the system; no alerts.",
    )
    app.add_typer(trip, name="tripwire")
    trip_dir = typer.Option(DEFAULT_STATE, "--state-dir")

    def _trip_load(state_dir: str, *, need_snapshot: bool = True) -> md_tripwire.State:
        import typer as t

        path = Path(state_dir) / TRIPWIRE_FILE
        try:
            state = md_tripwire.load(path)
        except (OSError, ValueError) as e:
            print(f"can't use {path}, not starting over: {e}", file=sys.stderr)
            raise t.Exit(2)
        if need_snapshot and not state.snapshots:
            print("no snapshot yet; run: tripwire snapshot", file=sys.stderr)
            raise t.Exit(1)
        return state

    def _trip_report(state: md_tripwire.State) -> None:
        import typer as t

        print("\n".join(md_tripwire.render_changes(state)))
        raise t.Exit(1 if md_tripwire.changes(state) else 0)

    @trip.command("snapshot")
    def trip_snapshot(state_dir: str = trip_dir) -> None:
        """Record the machine now, then show what changed. Exit 1 on a change."""
        state = _trip_load(state_dir, need_snapshot=False)
        first = not state.snapshots
        found = md_tripwire.scan(md_tripwire.Scan(), IS_DARWIN)
        md_tripwire.record(state, found, int(time.time()))
        md_tripwire.save(Path(state_dir) / TRIPWIRE_FILE, state)
        if first:
            print(
                f"{NOTE} first snapshot: {len(state.items)} items accepted as they are, "
                "not reviewed. Anything bad already here is on the list too."
            )
        _trip_report(state)

    @trip.command("diff")
    def trip_diff(state_dir: str = trip_dir) -> None:
        """The last snapshot against the accepted list. Exit 1 on a change."""
        _trip_report(_trip_load(state_dir))

    @trip.command("accept")
    def trip_accept(
        items: list[str] = typer.Argument(help="Item ids, as diff prints them."),
        why: str = typer.Option(..., "--why", help="Why this is expected."),
        by: str = typer.Option("", "--by", help="Who accepts it; default: you."),
        state_dir: str = trip_dir,
    ) -> None:
        """Mark items as expected, as the last snapshot saw them."""
        import typer as t

        if not why.strip():
            print("--why needs a reason", file=sys.stderr)
            raise t.Exit(2)
        state = _trip_load(state_dir)
        try:
            md_tripwire.accept(
                state, items, by or getpass.getuser(), why, int(time.time())
            )
        except KeyError as e:
            print(f"unknown, nothing accepted: {e.args[0]}", file=sys.stderr)
            raise t.Exit(2)
        md_tripwire.save(Path(state_dir) / TRIPWIRE_FILE, state)
        print(f"{OK} accepted {len(items)}")

    @trip.command("status")
    def trip_status(
        every: bool = typer.Option(False, "--all", help="List every item."),
        state_dir: str = trip_dir,
    ) -> None:
        """Counts per area, protection settings, and what couldn't be read."""
        state = _trip_load(state_dir)
        print("\n".join(md_tripwire.render_status(state, every)))

    @app.command()
    def snapshot(
        profile: str = typer.Option("generic", "--profile", help="generic | gascity"),
        as_json: bool = typer.Option(False, "--json"),
    ) -> None:
        """Point-in-time state + known-leak checks. Exit 1 on any failure."""
        import typer as t

        if profile not in PROFILES:
            print(
                f"unknown profile {profile!r}; have: {', '.join(sorted(PROFILES))}",
                file=sys.stderr,
            )
            raise t.Exit(2)

        # Two walks ~1s apart: interval cpu%, not lifetime averages.
        cpu0 = read_cpu_totals()
        _, jmap, _, jt = walk_procs({}, None)
        time.sleep(1.0)
        cpu1 = read_cpu_totals()
        procs, _, zombies, _ = walk_procs(jmap, jt)
        idle = idle_pct_between(cpu0, cpu1)
        mem = read_mem()
        load1 = read_load1()

        facts = collect_facts(procs, zombies, load1=load1, idle_pct=idle, mem=mem)
        containers = read_containers()
        findings = PROFILES[profile](facts)
        failures = sum(1 for f in findings if f.severity == "fail")
        hot = [p for p in top_n(procs, 10) if p.pid != SELF_PID]

        if as_json:
            print(
                json.dumps(
                    {
                        "profile": profile,
                        "load1": load1,
                        "idle_pct": idle,
                        "mem_avail_kb": mem.mem_avail_kb,
                        "mem_total_kb": mem.mem_total_kb,
                        "mem_pressure": mem.pressure,
                        "swap_free_kb": mem.swap_free_kb,
                        "disks": facts.disks,
                        "containers": containers,
                        "dev_servers": [
                            dataclasses.asdict(s) | {"mem_kb": s.mem_kb}
                            for s in facts.dev_servers
                        ],
                        "nproc": len(procs),
                        "top": [
                            {
                                "pid": p.pid,
                                "comm": p.comm,
                                "cpu_pct": p.cpu_pct,
                                "rss_kb": p.rss_kb,
                                "mem_kind": "footprint" if IS_DARWIN else "rss",
                                "cmdline": redact(_cmdline(p.pid))[:200],
                            }
                            for p in hot
                        ],
                        "findings": [
                            {"severity": f.severity, "message": f.message}
                            for f in findings
                        ],
                    },
                    indent=2,
                )
            )
            raise t.Exit(1 if failures else 0)

        print(f"=== Machine Doctor ({profile}) ===")
        idle_s = "?" if idle is None else f"{idle}%"
        pressure = f" pressure={mem.pressure}" if mem.pressure else ""
        print(
            f"load1={load1} idle={idle_s} mem_avail={mem.mem_avail_kb // 1024}MB"
            f"/{mem.mem_total_kb // 1024}MB{pressure} "
            f"swap_free={mem.swap_free_kb // 1024}MB nproc={len(procs)}"
        )
        if facts.disks:
            print(
                "disks: "
                + "  ".join(f"{m}={pct}%" for m, pct in sorted(facts.disks.items()))
            )
        for c in containers:
            print(f"container: {c}")
        print()
        print(f"{'PID':>8} {'CPU%':>6} {MEM_LABEL:>8}  COMMAND")
        for p in hot:
            cpu = "-" if p.cpu_pct is None else f"{p.cpu_pct:.0f}"
            cl = redact(_cmdline(p.pid))[:80] or p.comm
            print(f"{p.pid:>8} {cpu:>6} {p.rss_kb // 1024:>6}MB  {cl}")
        print()
        for line in render_dev_servers(facts.dev_servers):
            print(line)
        print()
        if not findings:
            print(f"{OK} no findings")
        for f in findings:
            print(_finding_line(f))
        raise t.Exit(1 if failures else 0)

    @app.command()
    def servers(as_json: bool = typer.Option(False, "--json")) -> None:
        """Dev servers (jekyll, lavish, http.server, serve.py): port, age,
        memory with swap, branch served. Report only; never stops anything."""
        procs, _, _, _ = walk_procs({}, None)
        found = read_dev_servers(procs)
        findings = dev_server_findings(found, read_mem().mem_total_kb)
        if as_json:
            print(
                json.dumps(
                    {
                        "dev_servers": [
                            dataclasses.asdict(s) | {"mem_kb": s.mem_kb} for s in found
                        ],
                        "findings": [
                            {"severity": f.severity, "message": f.message}
                            for f in findings
                        ],
                    },
                    indent=2,
                )
            )
            return
        for line in render_dev_servers(found):
            print(line)
        for f in findings:
            print(f"{WARN if f.severity == 'warn' else NOTE} {f.message}")

    @app.command()
    def crashes(
        since: str = typer.Option("24h", "--since", help="Window: <int><s|m|h|d>."),
        every: bool = typer.Option(
            False,
            "--all",
            help="Every program tests and agents crashed, not the top 10.",
        ),
        as_json: bool = typer.Option(False, "--json"),
        db: str = typer.Option(DEFAULT_DB, "--db"),
    ) -> None:
        """macOS: programs that crashed, from macOS's own reports and what `watch`
        recorded. Exit 1 if an installed app or tool did."""
        import typer as t

        if not IS_DARWIN:
            print("crashes reads macOS's crash reports: macOS only", file=sys.stderr)
            raise t.Exit(2)
        try:
            since_ts = time.time() - parse_duration(since)
        except ValueError as e:
            print(e, file=sys.stderr)
            raise t.Exit(2)
        conn = store.connect(db)
        reader = md_crash.CrashReader()
        store.insert_crashes(conn, reader.read(since_ts))
        groups = md_crash.group(store.crashes_since(conn, since_ts))
        if as_json:
            print(
                json.dumps(
                    {
                        "crashes": [
                            dataclasses.asdict(g) | {"repeats": g.repeats}
                            for g in groups
                        ],
                        "unreadable": reader.unreadable,
                    },
                    indent=2,
                )
            )
        else:
            print(f"crashes in the last {since}\n")
            print("\n".join(md_crash.render(groups, None if every else 10)))
            for path in reader.unreadable:
                print(f"{NOTE} not read: {path}")
        raise t.Exit(1 if any(g.origin == md_crash.APP for g in groups) else 0)

    @app.command()
    def overload(
        since: str = typer.Option("7d", "--since", help="Window: <int><s|m|h|d>."),
        send_try: bool = typer.Option(
            False,
            "--try",
            help="Also show the window and the notification, and send one event, all "
            "saying they are only a try.",
        ),
        db: str = typer.Option(DEFAULT_DB, "--db"),
    ) -> None:
        """macOS: is the overload monitor on, how fast Infinitary answers, and past
        emergencies with what was done about each."""
        import typer as t

        if not IS_DARWIN:
            print("overload is for a Mac: macOS only", file=sys.stderr)
            raise t.Exit(2)
        try:
            since_ts = int(time.time()) - parse_duration(since)
            settings = md_overload.load_settings()
        except ValueError as e:
            print(e, file=sys.stderr)
            raise t.Exit(2)
        if settings is None:
            print(f"{NOTE} off: no {md_overload.SETTINGS}")
        else:
            answer_s = md_overload.measure_answer(settings.home_url)
            print(
                f"{OK} on: an emergency is a processor that was full for "
                f"{settings.busy_for_seconds:g}s while Infinitary takes over "
                f"{settings.slow_after_seconds:g}s to answer, or doesn't\n"
                f"{NOTE} now: "
                + ("no answer" if answer_s is None else f"answered in {answer_s:.3f}s")
            )
        conn = store.connect(db)
        for e in store.emergencies_since(conn, since_ts):
            lowered, still = store.lowered_in(conn, e)
            end = _ts_label(e.ended) if e.ended else "still going on"
            print(
                f"{BAD} {_ts_label(e.started)} to {end}: "
                f"{md_overload.answer_words(e.answer_s)}; heaviest: "
                f"{e.heaviest or 'not known'}; lowered {lowered} programs"
                + (f", {still} not put back yet" if still else "")
                + ("" if e.noticed else "; no window shown")
                + ("; event sent" if e.sent else "; no event sent")
            )
        if send_try:
            text = "Nothing is wrong. This shows how an overload would be announced."
            if not md_overload.can_be_seen():
                print(f"{NOTE} the screen is off or locked: nobody sees the window")
            md_overload.tell_person("only a try", text)
            if settings and settings.event_command:
                command = settings.event_command.replace(
                    "{id}", f"overload-try-{int(time.time())}"
                )
                sent = send_alert(command, f"Only a try, nothing to do. {text}")
                print(f"{OK if sent else BAD} event {'' if sent else 'not '}sent")

    @app.command()
    def sleeps(
        since: str = typer.Option("24h", "--since", help="Window: <int><s|m|h|d>."),
    ) -> None:
        """Why the Mac slept — every non-maintenance sleep; names who requested one."""
        import typer as t

        if not IS_DARWIN:
            print("sleeps reads pmset's power log: macOS only", file=sys.stderr)
            raise t.Exit(2)
        try:
            seconds = parse_duration(since)
        except ValueError as e:
            print(e, file=sys.stderr)
            raise t.Exit(2)
        events = read_sleeps(datetime.now() - timedelta(seconds=seconds))
        if not events:
            print(
                f"no sleeps in the last {since} (maintenance dark-wake sleeps are not counted)"
            )
            return
        catches = (
            parse_catcher_log(CATCHER_LOG.read_text()) if CATCHER_LOG.exists() else {}
        )
        for e in events:
            mark = WARN if e.thermal else NOTE if e.forced else " "
            print(f"{mark} {e.when}  {e.reason}")
            if e.pid is None:
                continue
            name = unified_log_process(e.pid, e.when)
            print(
                f"      pid {e.pid} was: {name or 'unknown (unified log has rotated past it)'}"
            )
            if e.when in catches:
                print("      caught live by sleep-catcher:")
                for ln in catches[e.when].rstrip().splitlines():
                    print(f"      {ln}")
        forced = [e for e in events if e.forced]
        if forced and not any(e.when in catches for e in forced):
            print(
                "\nThe requester's parent chain died with it. To catch the next one live:\n"
                f"  {CATCHER} install"
            )
        raise t.Exit(1 if any(e.thermal for e in events) else 0)

    return app


if __name__ == "__main__":
    _build_app()()
