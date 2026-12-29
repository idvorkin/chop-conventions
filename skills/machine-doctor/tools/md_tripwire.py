"""Tripwire: what changed on this machine since the list a person accepted?

Records four areas (what starts by itself, ways in, open ports, protection
settings) and compares them with the accepted list. Read-only: it writes nothing
but its own state file. A check that could not run lands in `unread`, never in
"fine". Keys are kept as fingerprints, files as hashes; contents never leave
this module.
"""

import base64
import binascii
import hashlib
import ipaddress
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from md_probe import app_name, redact
from md_stale import LOGIN_ITEMS_JXA, launch_programs

STARTS, WAYS_IN, PORTS, PROTECTION = AREAS = (
    "starts by itself",
    "way in",
    "open port",
    "protection",
)
NOT_REVIEWED = "not reviewed"
KEEP = 168  # snapshots remembered per item: a week of hourly ones
NO_PROGRAM = "program not readable"
# OrbStack opens a port on the Mac under the number that Linux picked in one of its
# machines, and holds it with two programs of the app. The range is what those
# machines use; it starts below the Mac's own.
ORBSTACK, ORBSTACK_NUMBERS = "/OrbStack.app/", range(32768, 65536)
# Two checks, so that when only lsof works, another user's port is unknown while
# one of your own can still be gone.
ALL_PORTS, OWN_PORTS = "open ports", "open ports of your own programs"
APP_ITEMS = "background items that apps register themselves"  # unread on every Mac
MISSING, TIMED_OUT = 127, 124  # exit codes _run reports, as a shell would

SYSTEMD_DIRS = (
    "/etc/systemd/system",
    "/etc/systemd/user",
    "/usr/local/lib/systemd",
    "~/.config/systemd/user",
    "~/.local/share/systemd/user",
)
LAUNCHD_DIRS = (
    "/Library/LaunchAgents",
    "/Library/LaunchDaemons",
    "~/Library/LaunchAgents",
)
CRON_PATHS = ("/etc/crontab", "/etc/anacrontab", "/etc/cron.d") + tuple(
    f"/etc/cron.{every}" for every in ("hourly", "daily", "weekly", "monthly")
)
OTHER_START_PATHS = (
    "/etc/rc.local",
    "/etc/init.d",
    *(f"/etc/rc{level}.d" for level in "0123456S"),
    "/etc/ld.so.preload",
    "/etc/xdg/autostart",
    "~/.config/autostart",
)
SHELL_FILES = (
    *("/etc/profile", "/etc/profile.d", "/etc/bash.bashrc", "/etc/bashrc"),
    *("/etc/zshenv", "/etc/zprofile", "/etc/zshrc", "/etc/zlogin", "/etc/zsh"),
    *("~/.profile", "~/.bash_profile", "~/.bash_login", "~/.bashrc", "~/.bash_logout"),
    *("~/.zshenv", "~/.zprofile", "~/.zshrc", "~/.zlogin", "~/.zlogout"),
    *("~/.config/fish/config.fish", "~/.config/fish/conf.d", "~/.ssh/rc"),
)
# Links into these are the package manager's: note where they point, not the
# contents, or every upgrade is a change.
PACKAGE_LINKS = ("/usr/lib/", "/lib/", "../init.d/")
NO_LOGIN = ("nologin", "false", "sync", "shutdown", "halt")
# docker, lxd and incus members can become root.
ADMIN_GROUPS = frozenset({"admin", "docker", "incus-admin", "lxd", "sudo", "wheel"})
TAILNET = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
)
KEY_RE = re.compile(
    r"""^(?:(?P<options>(?:[^\s"]|"(?:\\"|\\(?!")|[^"\\])*")+)\s+)?"""
    r"(?P<type>(?:ssh|ecdsa|sk-ssh|sk-ecdsa)-\S+)\s+(?P<blob>[A-Za-z0-9+/=]+)"
    r"(?:\s+(?P<comment>.*))?$"
)

Run = Callable[[list[str]], tuple[int, str]]


def _run(cmd: list[str]) -> tuple[int, str]:
    """(exit code, stdout and stderr). md_stale's runner drops the exit code, and
    here "failed" and "nothing there" must not look alike."""
    try:
        r = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=20,
            env={**os.environ, "LC_ALL": "C"},
        )
    except FileNotFoundError:
        return MISSING, ""
    except (subprocess.SubprocessError, OSError):
        return TIMED_OUT, ""
    return r.returncode, r.stdout


def clean(text: str) -> str:
    """One printable line: a file name or key comment with escape codes in it
    must not be able to rewrite the report."""
    return "".join(
        c if c.isprintable() else c.encode("unicode_escape").decode()
        for c in text.encode("utf-8", "backslashreplace").decode()
    )


def digest(data: str | bytes) -> str:
    raw = data.encode("utf-8", "surrogateescape") if isinstance(data, str) else data
    return f"sha256 {hashlib.sha256(raw).hexdigest()[:16]}"


@dataclass(frozen=True)
class Found:
    area: str
    what: str
    value: str
    # The name of the check that found it: while that check is unread, a missing
    # item is unknown, not gone.
    check: str


@dataclass
class Scan:
    """One reading of the machine. root, home and run are swapped out in tests."""

    root: Path = Path("/")
    home: Path = field(default_factory=Path.home)
    run: Run = _run
    items: dict[str, Found] = field(default_factory=dict)
    unread: dict[str, str] = field(default_factory=dict)
    # Port numbers the system hands out, new ones at each start of a program.
    handed_out: range = range(0)

    def real(self, path: str) -> Path:
        if path.startswith("~/"):
            return self.home / path[2:]
        return self.root / path.lstrip("/")

    def name(self, real: Path) -> str:
        if real.is_relative_to(self.home):
            return f"~/{real.relative_to(self.home)}"
        return f"/{real.relative_to(self.root)}"

    def add(self, item_id: str, area: str, what: str, value: str, check: str) -> None:
        self.items[clean(item_id)] = Found(area, clean(what), clean(value), check)

    def read(self, path: str, check: str) -> str | None:
        """None when there is no such file, or (noted) when it can't be read."""
        try:
            return self.real(path).read_text(errors="surrogateescape")
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError as e:
            self.unread[check] = e.strerror or "read error"
            return None

    def file(self, real: Path, area: str, what: str, check: str) -> None:
        name = self.name(real)
        try:
            info = real.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return
        except OSError as e:
            self.unread[check] = e.strerror or "read error"
            return
        parts = []
        try:
            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(real)
                parts.append(f"-> {target}")
                if target.startswith(PACKAGE_LINKS):
                    self.add(f"file:{name}", area, what, parts[0], check)
                    return
            # Never open a pipe or device: the read could hang.
            if stat.S_ISREG(real.stat().st_mode):
                parts.append(digest(real.read_bytes()))
        except (FileNotFoundError, NotADirectoryError):
            parts.append("(target missing)")
        except OSError as e:
            self.unread[f"contents of {clean(name)}"] = e.strerror or "read error"
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(info.st_mtime))
            parts.append(f"contents not readable; {info.st_size} bytes, {when} UTC")
        value = " ".join(parts) or "not a regular file"
        self.add(f"file:{name}", area, what, value, check)

    def tree(self, path: str, area: str, what: str, check: str = "") -> None:
        """A file, or every file below a directory. Links are never followed down."""
        real, check = self.real(path), check or path

        def failed(e: OSError) -> None:
            if not isinstance(e, FileNotFoundError):
                self.unread[check] = e.strerror or "read error"

        try:
            is_dir = stat.S_ISDIR(real.stat().st_mode)
        except OSError:
            is_dir = False  # file() says whether it is missing or unreadable
        if not is_dir:
            self.file(real, area, what, check)
            return
        for top, dirs, files in os.walk(real, onerror=failed):
            links = [d for d in dirs if os.path.islink(os.path.join(top, d))]
            for name in sorted(files + links):
                if name != ".placeholder":
                    self.file(Path(top, name), area, what, check)


# --- what starts by itself -------------------------------------------------


def starts_common(s: Scan) -> None:
    for path in CRON_PATHS:
        s.tree(path, STARTS, "cron file")
    for path in OTHER_START_PATHS:
        s.tree(path, STARTS, "start-up file")
    for path in SHELL_FILES:
        s.tree(path, STARTS, "shell start file")
    code, out = s.run(["crontab", "-l"])
    if code == 0:
        jobs = [ln for ln in out.splitlines() if ln.strip() and ln[0] != "#"]
        what = f"your crontab, {len(jobs)} lines"
        s.add("cron:me", STARTS, what, digest(out), "your crontab")
    elif code != MISSING and "no crontab" not in out:
        s.unread["your crontab"] = f"crontab -l failed ({code})"


def starts_linux(s: Scan) -> None:
    for path in SYSTEMD_DIRS:
        s.tree(path, STARTS, "systemd unit")
    s.tree("/var/spool/cron", STARTS, "cron job", "other users' cron jobs")


def starts_darwin(s: Scan) -> None:
    for path in LAUNCHD_DIRS:
        s.tree(path, STARTS, "launchd item")
    for plist, _, program in launch_programs(tuple(map(s.real, LAUNCHD_DIRS))):
        key = clean(f"file:{s.name(plist)}")
        if program and (f := s.items.get(key)):
            s.add(key, f.area, f"launchd item, runs {program}", f.value, f.check)
    s.tree("/Library/PrivilegedHelperTools", STARTS, "root helper program")
    s.tree("/var/at/tabs", STARTS, "cron job", "other users' cron jobs")
    _, out = s.run(["osascript", "-l", "JavaScript", "-e", LOGIN_ITEMS_JXA])
    try:
        for name, path in json.loads(out):
            s.add(f"login:{name}", STARTS, "login item", path or "?", "login items")
    except (ValueError, TypeError):
        s.unread["login items"] = "System Events gave no answer (Automation permission)"
    s.unread[APP_ITEMS] = "needs root (sfltool dumpbtm)"


# --- ways in ---------------------------------------------------------------


def key_items(s: Scan, user: str, text: str, check: str) -> None:
    for line in map(str.strip, text.splitlines()):
        if not line or line.startswith("#"):
            continue
        m = KEY_RE.match(line)
        try:
            blob = base64.b64decode(m["blob"], validate=True) if m else b""
        except binascii.Error:
            blob = b""
        if not m or not blob:
            what = f"line in {user}'s authorized_keys that is not a known key format"
            s.add(f"key:{user}:{digest(line)}", WAYS_IN, what, "present", check)
            continue
        raw = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
        # Options limit what a key may do, so losing them matters.
        limits = f"options {digest(m['options'])}" if m["options"] else "no options"
        what = f"{m['type']} key for {user}, comment: {m['comment'] or 'none'}"
        key = f"key:{user}:SHA256:{raw}"
        if (twice := s.items.get(clean(key))) and twice.value != limits:
            limits = " and ".join(sorted({*twice.value.split(" and "), limits}))
        s.add(key, WAYS_IN, what, limits, check)


def user_items(s: Scan, users: list[tuple[str, str, str, str]]) -> None:
    """users: (name, uid, home, shell)."""
    for name, uid, home, shell in users:
        if shell.rsplit("/", 1)[-1] in NO_LOGIN:
            continue
        s.add(
            f"user:{name}", WAYS_IN, "user with a shell", f"uid {uid}, {shell}", "users"
        )
        check = f"ssh keys of {clean(name)}"
        for keys in ("authorized_keys", "authorized_keys2"):
            text = s.read(f"{home}/.ssh/{keys}", check)
            if text is not None:
                key_items(s, name, text, check)


def ways_in_common(s: Scan) -> None:
    s.tree("/etc/sudoers", WAYS_IN, "sudo rules")
    s.tree("/etc/sudoers.d", WAYS_IN, "sudo rules")
    s.tree("/etc/ssh/sshd_config", WAYS_IN, "ssh server settings")
    s.tree("/etc/ssh/sshd_config.d", WAYS_IN, "ssh server settings")


def add_admin(s: Scan, group: str, user: str) -> None:
    s.add(f"admin:{group}:{user}", WAYS_IN, "can become root", "member", "admin groups")


def ways_in_linux(s: Scan) -> None:
    ways_in_common(s)
    rows = [ln.split(":") for ln in (s.read("/etc/passwd", "users") or "").splitlines()]
    rows = [f for f in rows if len(f) == 7]
    if not rows:
        s.unread.setdefault("users", "no users in /etc/passwd")
    # An empty shell field means /bin/sh.
    user_items(s, [(f[0], f[2], f[5], f[6] or "/bin/sh") for f in rows])
    text = s.read("/etc/group", "admin groups")
    if not text:
        s.unread.setdefault("admin groups", "no groups in /etc/group")
    for f in (ln.split(":") for ln in (text or "").splitlines()):
        if len(f) == 4 and f[0] in ADMIN_GROUPS:
            primary = [r[0] for r in rows if r[3] == f[2]]
            for user in {*filter(None, f[3].split(",")), *primary}:
                add_admin(s, f[0], user)
    code, _ = s.run(["pgrep", "-x", "sshd"])
    if code in (0, 1):
        state = "off" if code else "on"
        s.add("remote:ssh", WAYS_IN, "ssh server", state, "ssh server")
    else:
        s.unread["ssh server"] = f"pgrep failed ({code})"


def _dscl_list(s: Scan, attribute: str) -> dict[str, str]:
    code, out = s.run(["dscl", ".", "-list", "/Users", attribute])
    if code != 0:
        s.unread["users"] = f"dscl failed ({code})"
        return {}
    pairs = (ln.split(None, 1) for ln in out.splitlines())
    return {p[0]: p[1].strip() for p in pairs if len(p) == 2}


def ways_in_darwin(s: Scan) -> None:
    ways_in_common(s)
    shells = _dscl_list(s, "UserShell")
    uids, homes = _dscl_list(s, "UniqueID"), _dscl_list(s, "NFSHomeDirectory")
    user_items(
        s, [(u, uids.get(u, "?"), homes.get(u, "/?"), sh) for u, sh in shells.items()]
    )
    code, out = s.run(["dscl", ".", "-read", "/Groups/admin", "GroupMembership"])
    if code == 0 and out.startswith("GroupMembership:"):
        for user in out.split()[1:]:
            add_admin(s, "admin", user)
    else:
        s.unread["admin groups"] = f"dscl failed ({code})"
    for key, what, service in (
        ("remote:ssh", "remote login (ssh)", "com.openssh.sshd"),
        ("remote:screen", "screen sharing", "com.apple.screensharing"),
    ):
        code, out = s.run(["launchctl", "print", f"system/{service}"])
        if code == 0:
            s.add(key, WAYS_IN, what, "on", what)
        elif "could not find service" in out.lower():
            s.add(key, WAYS_IN, what, "off", what)
        else:
            s.unread[what] = f"launchctl failed ({code})"


# --- open ports ------------------------------------------------------------


def scope(host: str) -> str:
    """Who can reach a listener on this address. The address itself is not kept."""
    host, _, interface = host.replace("[", "").replace("]", "").partition("%")
    if interface in ("lo", "lo0"):  # `0.0.0.0%lo` is every address, on loopback only
        return "local"
    if host == "*":
        return "everyone"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "one network"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_unspecified:
        return "one network" if interface else "everyone"
    if ip.is_loopback:
        return "local"
    return "tailnet" if any(ip in net for net in TAILNET) else "one network"


def parse_ss(text: str) -> list[tuple[str, str, list[int]]]:
    """`ss -ltnpH` -> (host, port, pids)."""
    out = []
    for f in (ln.split(None, 5) for ln in text.splitlines()):
        if len(f) >= 5 and f[0] == "LISTEN":
            host, _, port = f[3].rpartition(":")
            pids = re.findall(r"pid=(\d+)", f[5]) if len(f) > 5 else []
            out.append((host, port, [int(p) for p in pids]))
    return out


def parse_netstat(text: str) -> list[tuple[str, str, list[int]]]:
    """macOS `netstat -anvW -p tcp` -> (host, port, pids). Unlike lsof it shows
    other users' listeners without root. The pid column moved between releases:
    a `pid` column of its own, later `process:pid`."""
    out, columns = [], []
    for line in text.splitlines():
        if "(state)" in line:
            columns = line.split("(state)")[1].split()
        head, listening, tail = line.partition(" LISTEN ")
        f = head.split()
        if not listening or len(f) < 4:
            continue
        host, _, port = f[3].rpartition(".")
        pids: list[int] = []
        if "process:pid" in columns:
            m = re.match(r"\s*(?:\d+\s+)+\S.*?:(\d+)(?:\s|$)", tail)
            pids = [int(m[1])] if m else []
        elif "pid" in columns:
            pids = [int(v) for v in tail.split()[columns.index("pid") :][:1]]
        out.append((host, port, pids))
    return out


def parse_lsof(text: str) -> list[tuple[str, str, list[int]]]:
    """`lsof -nP -iTCP -sTCP:LISTEN` -> (host, port, pids)."""
    row = re.compile(r"^\S+\s+(\d+)\s.*\sTCP (\S+):(\d+) \(LISTEN\)$", re.M)
    return [(host, port, [int(pid)]) for pid, host, port in row.findall(text)]


def parse_nettop(text: str) -> list[tuple[str, str, list[int]]]:
    """`nettop -L 1 -n -x -m tcp -J state` -> (host, port, pids). A line per program,
    `name.pid,,`, comes before the lines of its sockets."""
    out = []
    pids: list[int] = []
    for line in text.splitlines():
        if m := re.match(r"tcp(4|6) (\S+)<->\S+,Listen,", line):
            host, _, port = m[2].rpartition(":" if m[1] == "4" else ".")
            out.append((host, port, pids))
        elif m := re.fullmatch(r".*\.(\d+),,", line):
            pids = [int(m[1])]
    return out


def read_ports(
    s: Scan, darwin: bool
) -> tuple[list[tuple[str, str, list[int], str]], dict[str, str]]:
    """Every listener as (host, port, pids, check), and what couldn't be read and why."""
    if not darwin:
        code, out = s.run(["ss", "-ltnpH"])
        if code:
            return [], {ALL_PORTS: f"ss failed ({code})"}
        return [(*row, ALL_PORTS) for row in parse_ss(out)], {}
    code, out = s.run(["netstat", "-anvW", "-p", "tcp"])
    if not code and "(state)" in out:
        return [(*row, ALL_PORTS) for row in parse_netstat(out)], {}
    # macOS 27 gives netstat an empty table, exit 0 and not even a header, when one of
    # the programs that started it is signed ad hoc, as Homebrew's and uv's Python are.
    # Apple's nettop still gets every port, but names one program for each. lsof names
    # all of yours that share one, so a list saved from lsof alone keeps matching.
    failed = f"netstat failed ({code})" if code else "netstat listed nothing"
    code, out = s.run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"])
    own, unread = [(*row, OWN_PORTS) for row in parse_lsof(out)], {}
    if not own:  # it exits 1 both for "none" and for an error
        unread[OWN_PORTS] = f"lsof listed nothing ({code})"
    code, out = s.run(["nettop", "-L", "1", "-n", "-x", "-m", "tcp", "-J", "state"])
    every = [] if code else [(*row, ALL_PORTS) for row in parse_nettop(out)]
    if every:
        return own + every, unread
    failed += f"; nettop failed ({code})" if code else "; nettop listed nothing"
    if own:
        failed += "; lsof can't see ports of system programs"
    return own, {**unread, ALL_PORTS: failed}


def _program(path: str, cmdline: str) -> str:
    """The program's path; a bare interpreter also gets its script's name."""
    label = app_name(Path(path).name, redact(cmdline))
    return f"{path} ({label})" if ":" in label else path


def programs_linux(s: Scan, pids: set[int]) -> dict[int, str]:
    out = {}
    for pid in pids:
        proc = s.real(f"/proc/{pid}")
        try:
            path = os.readlink(proc / "exe").removesuffix(" (deleted)")
            raw = (proc / "cmdline").read_bytes()
        except OSError:
            continue
        out[pid] = _program(path, raw.replace(b"\0", b" ").decode("utf-8", "replace"))
    return out


def programs_darwin(s: Scan, pids: set[int]) -> dict[int, str]:
    tables = []
    for column in ("comm=", "args="):
        rows = (
            ln.strip().partition(" ")
            for ln in s.run(["ps", "-Axo", f"pid=,{column}"])[1].splitlines()
        )
        tables.append({int(p): rest.strip() for p, _, rest in rows if p.isdigit()})
    comm, args = tables
    # ps lists a program that ended as <defunct> until its parent collects it.
    alive = {p for p in pids if comm.get(p, "<defunct>") != "<defunct>"}
    return {p: _program(comm[p], args.get(p, "")) for p in alive}


def any_port(program: str, who: str) -> str:
    """The id of a program's ports whose numbers the system picked."""
    return clean(f"port:any:{program}:{who.replace(' ', '-')}")


def handed_out(s: Scan, darwin: bool) -> range:
    if darwin:
        return range(49152, 65536)
    f = (s.read("/proc/sys/net/ipv4/ip_local_port_range", "port range") or "").split()
    return range(int(f[0]), int(f[1]) + 1) if len(f) == 2 else range(0)


def system_picked(numbers: range, port: int, program: str) -> bool:
    """Does this program's port get another number at each start?"""
    if program == NO_PROGRAM:
        return False
    return port in numbers or (ORBSTACK in program and port in ORBSTACK_NUMBERS)


def ports(s: Scan, darwin: bool) -> None:
    s.handed_out = handed_out(s, darwin)
    # ponytail: TCP only. UDP has no "listening" state, so it would be mostly noise.
    rows, unread = read_ports(s, darwin)
    s.unread |= unread
    named = programs_darwin if darwin else programs_linux
    programs = named(s, {p for _, _, owners, _ in rows for p in owners})
    # A program can end after the port list was read. Only a second list tells whether
    # its port closed too: a child process may still hold it.
    doubtful = {
        (host, port)
        for host, port, owners, _ in rows
        if port.isdigit()
        and int(port) in s.handed_out
        and set(owners) - programs.keys()
    }
    if doubtful:
        again, unread_again = read_ports(s, darwin)
        # A second list that saw less than the first is no proof that a port closed.
        if unread_again.keys() <= unread.keys():
            again = [row for row in again if row[:2] in doubtful]
            rows = [row for row in rows if row[:2] not in doubtful] + again
            programs |= named(s, {p for _, _, owners, _ in again for p in owners})
    seen: dict[tuple[int, str], set[str]] = {}
    # A port that lsof can see was never hidden: the first full list must not accept
    # it along with the ports of system programs.
    own: set[tuple[int, str]] = set()
    for host, port, owners, check in rows:
        if port.isdigit():
            names = {programs.get(p, NO_PROGRAM) for p in owners} or {NO_PROGRAM}
            seen.setdefault((int(port), scope(host)), set()).update(names)
            if check == OWN_PORTS:
                own.add((int(port), scope(host)))
    floating: dict[tuple[str, str], list[str]] = {}
    for (port, who), names in sorted(seen.items()):
        check = OWN_PORTS if (port, who) in own else ALL_PORTS
        if all(system_picked(s.handed_out, port, name) for name in names):
            for name in names:
                floating.setdefault((name, who), []).append(check)
            continue
        what = f"port {port}, reachable by: {who}"
        value = ", ".join(sorted(names))
        s.add(f"port:{port}:{who.replace(' ', '-')}", PORTS, what, value, check)
    for (name, who), checks in floating.items():
        what = (
            f"{len(checks)} ports with a number the system picked, reachable by: {who}"
        )
        check = OWN_PORTS if OWN_PORTS in checks else ALL_PORTS
        s.add(any_port(name, who), PORTS, what, name, check)
    hidden = sum(NO_PROGRAM in names for names in seen.values())
    if hidden:
        s.unread[f"program behind {hidden} open ports"] = "another user's; needs root"


# --- protection ------------------------------------------------------------


def protection_linux(s: Scan) -> None:
    def add(key: str, what: str, value: str) -> None:
        s.add(f"protection:{key}", PROTECTION, what, value, what)

    what = "ufw firewall"
    conf = s.read("/etc/ufw/ufw.conf", what)
    if conf is not None:
        enabled = re.search(r"^ENABLED=yes\s*$", conf, re.M | re.I)
        add("ufw", what, "set to on" if enabled else "off")
    elif what not in s.unread:
        add("ufw", what, "not installed")

    what = "nft firewall rules"
    code, out = s.run(["nft", "-s", "list", "ruleset"])
    if code == MISSING:
        add("nft", what, "nft not installed")
    elif code == 0 and out.strip():
        add("nft", what, digest(out))
    elif code == 0 and os.geteuid() == 0:
        add("nft", what, "no rules")
    else:
        s.unread[what] = "needs root"

    what = "automatic security updates"
    code, out = s.run(["apt-config", "dump", "APT::Periodic::Unattended-Upgrade"])
    if code == 0:
        on = re.search(r'Unattended-Upgrade "(?!0")[^"]+"', out)
        tool = s.real("/usr/bin/unattended-upgrade").exists()
        add("updates", what, "set to on" if on and tool else "off")
    else:
        s.unread[what] = "only apt is known here"


def protection_darwin(s: Scan) -> None:
    for key, what, cmd, on, off in (
        (
            "firewall",
            "macOS firewall",
            ["/usr/libexec/ApplicationFirewall/socketfilterfw", "--getglobalstate"],
            r"State = [12]",
            r"State = 0",
        ),
        (
            "filevault",
            "FileVault disk encryption",
            ["fdesetup", "status"],
            r"FileVault is On",
            r"FileVault is Off",
        ),
        (
            "gatekeeper",
            "Gatekeeper app checks",
            ["spctl", "--status"],
            r"assessments enabled",
            r"assessments disabled",
        ),
        (
            "sip",
            "System Integrity Protection",
            ["csrutil", "status"],
            r"status: enabled",
            r"status: disabled",
        ),
    ):
        code, out = s.run(cmd)
        if re.search(on, out):
            value = "on"
        elif re.search(off, out):
            value = "off"
        elif "Custom Configuration" in out:  # SIP with some parts switched off
            value = f"partly on, {digest(out)}"
        else:
            s.unread[what] = f"{Path(cmd[0]).name} gave no clear answer ({code})"
            continue
        s.add(f"protection:{key}", PROTECTION, what, value, what)


def scan(s: Scan, darwin: bool) -> Scan:
    starts_common(s)
    (starts_darwin if darwin else starts_linux)(s)
    (ways_in_darwin if darwin else ways_in_linux)(s)
    ports(s, darwin)
    (protection_darwin if darwin else protection_linux)(s)
    return s


# --- the accepted list -----------------------------------------------------


@dataclass
class Accepted:
    value: str
    by: str
    why: str
    at: int


@dataclass
class Item:
    area: str
    what: str
    value: str
    check: str
    first: int
    last: int
    seen: list[int] = field(default_factory=list)
    accepted: Accepted | None = None


@dataclass
class State:
    snapshots: list[int] = field(default_factory=list)
    unread: dict[str, str] = field(default_factory=dict)  # as of the last snapshot
    items: dict[str, Item] = field(default_factory=dict)
    # Checks that failed in every snapshot so far, and what the last snapshot
    # accepted from such checks: items per check.
    never_read: list[str] = field(default_factory=list)
    first_read: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Change:
    kind: str  # new, changed, gone, came and went
    id: str
    item: Item


def never_read_before(unread: dict[str, str], items: dict[str, Item]) -> list[str]:
    """For a list saved before `never_read` existed. That version took a hidden
    port list for "0 ports". No Mac has none, so a Mac's list without a single
    port was never read."""
    if any(i.area == PORTS for i in items.values()):
        return []
    return [ALL_PORTS, OWN_PORTS] if {APP_ITEMS, ALL_PORTS} & unread.keys() else []


def load(path: Path) -> State:
    """An empty State when there is no file. Raises ValueError on a damaged one:
    starting over would accept whatever is there now."""
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return State()
    try:
        items = {key: Item(**item) for key, item in raw["items"].items()}
        for key, item in items.items():
            accepted = raw["items"][key]["accepted"]
            item.accepted = Accepted(**accepted) if accepted else None
        never = raw.get("never_read")
        if never is None:
            never = never_read_before(raw["unread"], items)
        first_read = raw.get("first_read", {})
        return State(raw["snapshots"], raw["unread"], items, never, first_read)
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"unexpected contents: {e!r}") from e


def save(path: Path, state: State) -> None:
    # ponytail: last writer wins; take a lock if snapshots ever overlap.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tripwire-")  # mode 600
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(asdict(state), fh, indent=1)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def fold_numbers(state: State, found: Scan) -> None:
    """Rename the items of a list saved when every port was kept by number."""
    for key, old in list(state.items.items()):
        m = re.fullmatch(r"port:(\d+):(.+)", key)
        if not m:
            continue
        ok = old.accepted

        def programs(value: str) -> list[str]:
            # A path may hold a comma itself.
            whole = any_port(value, m[2]) in found.items
            return [value] if whole else value.split(", ")

        now, before = programs(old.value), programs(ok.value) if ok else []
        number = int(m[1])
        if not all(system_picked(found.handed_out, number, p) for p in now + before):
            continue
        del state.items[key]
        for program in {*now, *before}:
            item = state.items.setdefault(
                any_port(program, m[2]),
                Item(old.area, old.what, program, old.check, old.first, old.last),
            )
            item.first = min(item.first, old.first)
            item.last = max(item.last, old.last)
            item.seen = sorted({*item.seen, *old.seen})
            if ok and program in before:
                # Of several, keep one that a person accepted.
                if not item.accepted or item.accepted.why == NOT_REVIEWED:
                    item.accepted = Accepted(program, ok.by, ok.why, ok.at)


def record(state: State, found: Scan, now: int) -> None:
    """Add one snapshot. The first one becomes the accepted list, not reviewed;
    so does the first reading of a check that never worked before."""
    fold_numbers(state, found)
    first = not state.snapshots
    now = now if first else max(now, state.snapshots[-1] + 1)
    state.snapshots = [*state.snapshots, now][-KEEP:]
    state.unread = dict(found.unread)
    state.first_read = {}
    for key, f in found.items.items():
        item = state.items.setdefault(
            key, Item(f.area, f.what, f.value, f.check, first=now, last=now)
        )
        item.what, item.value, item.check, item.last = f.what, f.value, f.check, now
        item.seen.append(now)
        if first:
            item.accepted = Accepted(f.value, "first snapshot", NOT_REVIEWED, now)
        elif f.check in state.never_read and item.first == now:
            item.accepted = Accepted(f.value, "first reading", NOT_REVIEWED, now)
            state.first_read[f.check] = state.first_read.get(f.check, 0) + 1
    # A check that found something was read, if only in part.
    still = found.unread.keys() - {f.check for f in found.items.values()}
    state.never_read = sorted(still if first else still & set(state.never_read))
    for key, item in list(state.items.items()):
        item.seen = [t for t in item.seen if t >= state.snapshots[0]]
        if not item.seen and not item.accepted:
            del state.items[key]


def changes(state: State) -> list[Change]:
    """The last snapshot against the accepted list."""
    out = []
    for key, item in state.items.items():
        here = item.last == state.snapshots[-1]
        unknown = not here and item.check in state.unread
        if item.accepted is None:
            kind = "new" if here or unknown else "came and went"
        elif not here and not unknown:
            kind = "gone"
        elif item.value != item.accepted.value:
            kind = "changed"
        else:
            continue
        out.append(Change(kind, key, item))
    return sorted(out, key=lambda c: (AREAS.index(c.item.area), c.kind, c.id))


def accept(state: State, ids: list[str], by: str, why: str, now: int) -> None:
    """Accept items as the last snapshot saw them; one that is no longer there is
    dropped from the list, so it counts as new if it returns. KeyError, with
    nothing changed, when an id is unknown."""
    unknown = [i for i in ids if i not in state.items]
    if unknown:
        raise KeyError(", ".join(unknown))
    absent = {c.id for c in changes(state) if c.kind in ("gone", "came and went")}
    for key in ids:
        if key in absent:
            state.items.pop(key, None)
        else:
            item = state.items[key]
            item.accepted = Accepted(item.value, clean(by), clean(why), now)


# --- words -----------------------------------------------------------------


def _when(ts: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def render_changes(state: State) -> list[str]:
    lines = []
    for c in changes(state):
        i = c.item
        value = i.value
        if c.kind == "changed" and i.accepted:
            value = f"{i.accepted.value}  =>  {i.value}"
        lines += [
            f"⚠ {c.kind}: {c.id}",
            f"    {i.area}: {i.what}; {value}",
            f"    first seen {_when(i.first)}, last seen {_when(i.last)}, "
            f"in {len(i.seen)} of the last {len(state.snapshots)} snapshots",
        ]
    if not lines:
        lines = ["✓ no change in what could be read"]
    lines += [
        f"· first reading of {check}: {n} items accepted, {NOT_REVIEWED}"
        for check, n in sorted(state.first_read.items())
    ]
    return lines + render_unread(state)


def render_unread(state: State) -> list[str]:
    return [f"· couldn't read {k}: {why}" for k, why in sorted(state.unread.items())]


def render_status(state: State, every: bool) -> list[str]:
    n = len(state.snapshots)
    lines = [f"last snapshot {_when(state.snapshots[-1])}, {n} kept"]
    for area in AREAS:
        items = [i for i in state.items.values() if i.area == area]
        unreviewed = sum(
            i.accepted is not None and i.accepted.why == NOT_REVIEWED for i in items
        )
        lines.append(f"{area}: {len(items)} items, {unreviewed} {NOT_REVIEWED}")
    for key, i in sorted(state.items.items()):
        if every:
            a = i.accepted
            ok = f"accepted by {a.by}: {a.why}" if a else "not accepted"
            lines.append(f"  {key}\n      {i.what}; {i.value}; {ok}; {len(i.seen)}/{n}")
        elif i.area == PROTECTION:
            lines.append(f"  {i.what}: {i.value}")
    lines.append(f"changes waiting: {len(changes(state))}")
    return lines + render_unread(state)
