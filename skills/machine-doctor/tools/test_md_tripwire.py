"""md_tripwire on a made-up machine: a temp directory as `/` and canned command
output. What matters: a new way in is noticed, no key text is kept, and a check
that could not run is never reported as fine.

Run from this directory: python3 -m unittest
"""

import base64
import contextlib
import json
import os
import plistlib
import stat
import tempfile
import unittest
from collections.abc import Generator
from pathlib import Path
from unittest import mock

import md_tripwire as tw

BLOB = base64.b64encode(b"\0\0\0\x0bssh-ed25519 made-up key").decode()
BLOB2 = base64.b64encode(b"\0\0\0\x0bssh-ed25519 another one").decode()

SS = """\
LISTEN 0 128 127.0.0.1:8080 0.0.0.0:* users:(("python3",pid=10,fd=3))
LISTEN 0 128 [::1]:8080 [::]:* users:(("python3",pid=10,fd=4))
LISTEN 0 128 0.0.0.0:22 0.0.0.0:*
LISTEN 0 128 100.64.0.1:443 0.0.0.0:* users:(("webd",pid=11,fd=5),("webd",pid=12,fd=5))
LISTEN 0 128 192.0.2.7%eth0:53 0.0.0.0:*
"""
NETSTAT = """\
Active Internet connections (including servers)
Proto Recv-Q Send-Q  Local Address  Foreign Address  (state)  rxbytes txbytes rhiwat shiwat process:pid state options
tcp4  0 0  127.0.0.1.8080   *.*           LISTEN       0 0 131072 131072 My Server 2:10 00100 00000006
tcp46 0 0  *.22             *.*           LISTEN       0 0 131072 131072 launchd:1 00180 00000006
tcp4  0 0  192.0.2.7.50000  192.0.2.9.443 ESTABLISHED  9 9 131072 131072 other:77 00102 00000008
"""
NETSTAT_OLD = """\
Proto Recv-Q Send-Q  Local Address  Foreign Address  (state)  rhiwat shiwat pid epid state options
tcp4  0 0  *.5900  *.*  LISTEN  131072 131072 321 0 0x0100 0x00000006
"""
# Made-up `lsof -nP -iTCP -sTCP:LISTEN` output.
LSOF = """\
COMMAND     PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME
My\\x20Serv  10   me    3u  IPv4 0x1a2b      0t0  TCP 127.0.0.1:8080 (LISTEN)
My\\x20Serv  10   me    4u  IPv6 0x1a2c      0t0  TCP [::1]:8080 (LISTEN)
My\\x20Serv  10   me    5u  IPv4 0x1a2d      0t0  TCP *:9000 (LISTEN)
"""
# Readings from macOS 27.3.1 with OrbStack, December 28, 2026; only the user name is
# changed. A program in a Linux machine had port 35983, and 37245 after a restart.
LSOF_ORBSTACK = """\
COMMAND     PID     USER   FD   TYPE             DEVICE SIZE/OFF NODE NAME
OrbStack  61512 me  136u  IPv4 0x30862ddc058ae25e      0t0  TCP 127.0.0.1:32222 (LISTEN)
OrbStack  61512 me  138u  IPv6 0xc7be71f36942e58b      0t0  TCP [::1]:32222 (LISTEN)
OrbStack  61512 me  227u  IPv4 0x6a677de3eda4e4fe      0t0  TCP 127.0.0.1:35983 (LISTEN)
OrbStack  61514 me   10u  IPv4 0x30862ddc058ae25e      0t0  TCP 127.0.0.1:32222 (LISTEN)
OrbStack  61514 me   11u  IPv6 0xc7be71f36942e58b      0t0  TCP [::1]:32222 (LISTEN)
OrbStack  61514 me   39u  IPv4 0x6a677de3eda4e4fe      0t0  TCP 127.0.0.1:35983 (LISTEN)
"""
ORB = "/Applications/OrbStack.app/Contents/Frameworks/OrbStack Helper.app/Contents"
ORB_HELPER = f"{ORB}/MacOS/OrbStack Helper"
ORB_NETWORK = f"{ORB}/Frameworks/OrbStack Network Helper.app/Contents/MacOS/OrbStack Network Helper"
PS_ORBSTACK = f"61512 {ORB_HELPER}\n61514 {ORB_NETWORK}\n"
# The same Mac, read under Homebrew's Python, where netstat printed nothing. launchd and
# Tailscale's extension run as root, so lsof leaves them out; nettop names one holder
# of each OrbStack port. Rows are left out, none is changed but for the user name.
NETTOP_27 = """\
,state,
kernel_task.0,,
tcp4 127.0.0.1:50807<->127.0.0.1:50762,Established,
launchd.1,,
tcp6 ::1.8021<->*.*,Listen,
tcp4 127.0.0.1:8021<->*:*,Listen,
io.tailscale.ip.1513,,
tcp4 127.0.0.1:49166<->*:*,Listen,
tcp4 127.0.0.1:49166<->127.0.0.1:49171,Established,
tcp4 *:55989<->*:*,Listen,
tcp6 *.59801<->*.*,Listen,
AirPlay Receive.1855,,
tcp4 *:7000<->*:*,Listen,
tcp6 *.7000<->*.*,Listen,
OrbStack Networ.61514,,
tcp4 127.0.0.1:32222<->*:*,Listen,
tcp6 ::1.32222<->*.*,Listen,
tcp4 127.0.0.1:47047<->*:*,Listen,
"""
LSOF_27 = """\
COMMAND     PID     USER   FD   TYPE             DEVICE SIZE/OFF NODE NAME
AirPlay    1855 me    6u  IPv4 0x7a894e4d63c9d4e0      0t0  TCP *:7000 (LISTEN)
AirPlay    1855 me    7u  IPv6 0xcc3f39c62306f35d      0t0  TCP *:7000 (LISTEN)
OrbStack  61512 me   53u  IPv4  0x17af5063020b1d2      0t0  TCP 127.0.0.1:47047 (LISTEN)
OrbStack  61512 me  136u  IPv4 0x30862ddc058ae25e      0t0  TCP 127.0.0.1:32222 (LISTEN)
OrbStack  61512 me  138u  IPv6 0xc7be71f36942e58b      0t0  TCP [::1]:32222 (LISTEN)
OrbStack  61514 me   10u  IPv4 0x30862ddc058ae25e      0t0  TCP 127.0.0.1:32222 (LISTEN)
OrbStack  61514 me   11u  IPv6 0xc7be71f36942e58b      0t0  TCP [::1]:32222 (LISTEN)
OrbStack  61514 me   21u  IPv4  0x17af5063020b1d2      0t0  TCP 127.0.0.1:47047 (LISTEN)
"""
AIRPLAY = (
    "/System/Library/CoreServices/AirPlay Receiver.app/Contents/MacOS/AirPlay Receiver"
)
TAILSCALE = (
    "/Library/SystemExtensions/1422BC31-74AD-4E26-A502-A6FD223B4E4D"
    "/io.tailscale.ipn.macsys.network-extension.systemextension/Contents/MacOS"
    "/io.tailscale.ipn.macsys.network-extension"
)
PS_27 = f"    1 /sbin/launchd\n 1513 {TAILSCALE}\n 1855 {AIRPLAY}\n{PS_ORBSTACK}"
# The same Mac: a server on a port the system picked, held by a parent and its child,
# then by the child alone. OrbStack's 32222 stands for the ports that stay.
ROW_32222 = LSOF_ORBSTACK.splitlines(keepends=True)[1]
ROW_PARENT = "Python    27216 me    3u  IPv4 0xaefd9b3b0adc0bf7      0t0  TCP 127.0.0.1:62819 (LISTEN)\n"
ROW_CHILD = ROW_PARENT.replace("27216", "27246")
PYTHON = (
    "/opt/homebrew/Cellar/python@3.15/3.15.3/Frameworks/Python.framework/Versions"
    "/3.15/Resources/Python.app/Contents/MacOS/Python"
)


class Machine(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home/me"
        self.replies: dict[str, tuple[int, str]] = {}
        self.write("/etc/passwd", "me:x:1000:1000::/home/me:/bin/zsh\n")
        self.write("/etc/group", "sudo:x:27:me\n")

    def write(self, path: str, text: str) -> Path:
        real = self.root / path.lstrip("/")
        real.parent.mkdir(parents=True, exist_ok=True)
        real.write_text(text)
        return real

    def run_fake(self, cmd: list[str]) -> tuple[int, str]:
        """The longest canned prefix of the command line; else "not installed"."""
        line = " ".join(cmd)
        hits = [k for k in self.replies if line.startswith(k)]
        return self.replies[max(hits, key=len)] if hits else (tw.MISSING, "")

    def scan(self, darwin: bool = False) -> tw.Scan:
        s = tw.Scan(root=self.root, home=self.home, run=self.run_fake)
        return tw.scan(s, darwin)

    @contextlib.contextmanager
    def denied(self, path: str) -> Generator[None]:
        """Reading this file fails, whoever runs the tests (root ignores modes)."""
        real, read_bytes = self.root / path.lstrip("/"), Path.read_bytes
        read_text = Path.read_text

        def guard(p: Path) -> None:
            if p == real:
                raise PermissionError(13, "Permission denied")

        def no_bytes(p: Path) -> bytes:
            guard(p)
            return read_bytes(p)

        def no_text(p: Path, *a: str, **k: str) -> str:
            guard(p)
            return read_text(p, *a, **k)

        with (
            mock.patch.object(Path, "read_bytes", no_bytes),
            mock.patch.object(Path, "read_text", no_text),
        ):
            yield


class TestLinux(Machine):
    def test_start_up_items(self) -> None:
        self.write("/home/me/.config/systemd/user/job.timer", "[Timer]\n")
        self.write("/etc/cron.d/backup", "* * * * * root /x\n")
        self.write("/home/me/.zshrc", "export SECRET=hunter2\n")
        wants = self.root / "etc/systemd/system/multi-user.target.wants"
        wants.mkdir(parents=True)
        (wants / "a.service").symlink_to("/usr/lib/systemd/system/a.service")
        self.replies["crontab -l"] = (0, "# note\n@daily /x\n")
        items = self.scan().items
        self.assertIn("file:~/.config/systemd/user/job.timer", items)
        self.assertIn("file:/etc/cron.d/backup", items)
        self.assertEqual(items["cron:me"].what, "your crontab, 1 lines")
        link = items["file:/etc/systemd/system/multi-user.target.wants/a.service"]
        self.assertEqual(link.value, "-> /usr/lib/systemd/system/a.service")
        self.assertNotIn("hunter2", repr(items))

    def test_link_to_own_file_notices_new_contents(self) -> None:
        target = self.write("/home/me/dotfiles/zshrc", "one")
        (self.home / ".zshrc").symlink_to(target)
        before = self.scan().items["file:~/.zshrc"].value
        target.write_text("two")
        self.assertNotEqual(before, self.scan().items["file:~/.zshrc"].value)

    def test_pipe_and_broken_link_do_not_hang_or_crash(self) -> None:
        self.home.mkdir(parents=True)
        os.mkfifo(self.home / ".zshrc")
        (self.home / ".bashrc").symlink_to("/nowhere")
        items = self.scan().items
        self.assertEqual(items["file:~/.zshrc"].value, "not a regular file")
        self.assertIn("target missing", items["file:~/.bashrc"].value)

    def test_unreadable_file_is_said_not_fine(self) -> None:
        self.write("/etc/sudoers", "secret rule")
        with self.denied("/etc/sudoers"):
            s = self.scan()
        self.assertIn("contents not readable", s.items["file:/etc/sudoers"].value)
        self.assertEqual(s.unread["contents of /etc/sudoers"], "Permission denied")

    def test_users_and_admins(self) -> None:
        self.write(
            "/etc/passwd",
            "me:x:1000:27::/home/me:/bin/zsh\nd:x:2:2::/:/usr/sbin/nologin\n"
            "toor:x:0:0::/r:\n",
        )
        self.write("/etc/group", "sudo:x:27:\ndocker:x:9:toor\nusers:x:5:d\n")
        items = self.scan().items
        self.assertEqual(items["user:toor"].value, "uid 0, /bin/sh")
        self.assertNotIn("user:d", items)
        admins = sorted(i for i in items if i.startswith("admin:"))
        self.assertEqual(admins, ["admin:docker:toor", "admin:sudo:me"])

    def test_no_user_list_is_unread(self) -> None:
        (self.root / "etc/passwd").unlink()
        self.assertIn("users", self.scan().unread)

    def test_ports(self) -> None:
        self.replies["ss -ltnpH"] = (0, SS)
        for pid, exe, args in (
            (10, "/usr/bin/python3", "python3\0-m\0http.server\0"),
            (11, "/opt/webd (deleted)", "webd\0--token=abc\0"),
            (12, "/opt/webd", "webd\0"),
        ):
            self.write(f"/proc/{pid}/cmdline", args)
            (self.root / f"proc/{pid}/exe").symlink_to(exe)
        s = self.scan()
        got = {k: f.value for k, f in s.items.items() if k.startswith("port:")}
        self.assertEqual(
            got,
            {
                "port:22:everyone": tw.NO_PROGRAM,
                "port:53:one-network": tw.NO_PROGRAM,
                "port:443:tailnet": "/opt/webd",
                "port:8080:local": "/usr/bin/python3 (python3:http.server)",
            },
        )
        self.assertIn("program behind 2 open ports", s.unread)
        self.assertNotIn("192.0.2.7", repr(s.items))

    def test_port_in_the_systems_range_is_named_by_its_program(self) -> None:
        self.write("/proc/sys/net/ipv4/ip_local_port_range", "32768\t60999\n")
        self.write("/proc/10/cmdline", "webd\0")
        (self.root / "proc/10/exe").symlink_to("/opt/webd")
        row = 'LISTEN 0 128 127.0.0.1:{} 0.0.0.0:* users:(("webd",pid=10,fd=3))\n'
        self.replies["ss -ltnpH"] = (
            0,
            "".join(row.format(n) for n in (32767, 32768, 60999, 61000))
            + "LISTEN 0 128 0.0.0.0:40000 0.0.0.0:*\n",
        )
        items = self.scan().items
        self.assertEqual(
            {k: f.value for k, f in items.items() if k.startswith("port:")},
            {
                "port:32767:local": "/opt/webd",
                "port:61000:local": "/opt/webd",
                "port:any:/opt/webd:local": "/opt/webd",
                "port:40000:everyone": tw.NO_PROGRAM,
            },
        )
        self.assertIn("2 ports", items["port:any:/opt/webd:local"].what)

    def test_port_that_closed_during_the_check(self) -> None:
        """Its program ended between ss and the look at its name."""
        self.write("/proc/sys/net/ipv4/ip_local_port_range", "32768\t65535\n")
        # A reading from Ubuntu with this one port; ss then listed nothing, exit 0.
        row = (
            "LISTEN 0      128    127.0.0.1:47107 0.0.0.0:* "
            'users:(("python3",pid=1574,fd=3))\n'
        )
        for second, want in (((0, ""), []), ((1, ""), ["port:47107:local"])):
            with self.subTest(second=second):
                replies = iter(((0, row), second))
                s = tw.Scan(self.root, self.home, run=lambda _, r=replies: next(r))
                tw.ports(s, darwin=False)
                self.assertEqual(list(s.items), want)

    def test_ports_tool_missing_is_unread(self) -> None:
        self.assertIn("open ports", self.scan().unread)

    def test_protection(self) -> None:
        self.write("/etc/ufw/ufw.conf", "ENABLED=yes\n")
        self.write("/usr/bin/unattended-upgrade", "")
        apt = 'APT::Periodic::Unattended-Upgrade "1";\n'
        self.replies["apt-config"] = (0, apt)
        self.replies["nft"] = (1, "Operation not permitted")
        s = self.scan()
        self.assertEqual(s.items["protection:ufw"].value, "set to on")
        self.assertEqual(s.items["protection:updates"].value, "set to on")
        self.assertNotIn("protection:nft", s.items)
        self.assertEqual(s.unread["nft firewall rules"], "needs root")
        self.replies["apt-config"] = (0, apt.replace("1", "0"))
        self.assertEqual(self.scan().items["protection:updates"].value, "off")

    def test_ssh_server(self) -> None:
        for code, value in ((0, "on"), (1, "off")):
            self.replies["pgrep"] = (code, "")
            self.assertEqual(self.scan().items["remote:ssh"].value, value)
        del self.replies["pgrep"]
        self.assertIn("ssh server", self.scan().unread)


class TestKeys(Machine):
    def keys(self, text: str) -> dict[str, tw.Found]:
        self.write("/home/me/.ssh/authorized_keys", text)
        items = self.scan().items
        return {k: f for k, f in items.items() if k.startswith("key:")}

    def test_fingerprint_and_comment_never_the_key(self) -> None:
        got = self.keys(f"# note\n\nssh-ed25519 {BLOB} laptop\n")
        [(key, found)] = got.items()
        self.assertRegex(key, r"^key:me:SHA256:[A-Za-z0-9+/]{43}$")
        self.assertIn("comment: laptop", found.what)
        self.assertNotIn(BLOB, repr(got))

    def test_options(self) -> None:
        decoy = f'command="echo \\"ssh-rsa {BLOB2} x\\"",no-pty ssh-ed25519 {BLOB} a'
        limited, free = self.keys(decoy), self.keys(f"ssh-ed25519 {BLOB} a")
        self.assertEqual(list(limited), list(free))
        [a], [b] = limited.values(), free.values()
        self.assertNotEqual(a.value, b.value)
        self.assertNotIn("echo", repr(limited))
        [both] = self.keys(f"{decoy}\nssh-ed25519 {BLOB} a").values()
        self.assertIn("no options", both.value)
        self.assertIn(a.value, both.value)

    def test_odd_line_is_reported_without_its_text(self) -> None:
        got = self.keys("ssh-ed25519 not*base64 x\n")
        self.assertEqual(len(got), 1)
        self.assertNotIn("not*base64", repr(got))

    def test_escape_codes_are_defused(self) -> None:
        [found] = self.keys(f"ssh-ed25519 {BLOB} \x1b[2Kx").values()
        self.assertNotIn("\x1b", found.what)

    def test_unreadable_keys_of_another_user(self) -> None:
        self.write("/home/me/.ssh/authorized_keys", "x")
        with self.denied("/home/me/.ssh/authorized_keys"):
            self.assertIn("ssh keys of me", self.scan().unread)


class TestDarwin(Machine):
    def setUp(self) -> None:
        super().setUp()
        self.replies |= {
            "dscl . -list /Users UserShell": (0, "me /bin/zsh\n_x /usr/bin/false\n"),
            "dscl . -list /Users UniqueID": (0, "me 501\n_x 99\n"),
            "dscl . -list /Users NFSHomeDirectory": (0, "me /home/me\n_x /\n"),
            "dscl . -read /Groups/admin": (0, "GroupMembership: root me\n"),
            "launchctl print system/com.openssh.sshd": (0, "service = {}"),
            "launchctl print system/com.apple.screensharing": (
                113,
                "Could not find service in domain for system",
            ),
            "osascript": (0, '[["Notes Helper", "/Applications/N.app"]]'),
            "netstat": (0, NETSTAT),
            "ps -Axo pid=,comm=": (0, "    1 /sbin/launchd\n   10 /Apps/My Server\n"),
            "ps -Axo pid=,args=": (0, "    1 /sbin/launchd\n   10 /Apps/My Server\n"),
            "/usr/libexec/ApplicationFirewall/socketfilterfw": (
                0,
                "Firewall is disabled. (State = 0)",
            ),
            "fdesetup": (0, "FileVault is On.\n"),
            "spctl": (0, "assessments enabled\n"),
            "csrutil": (0, "System Integrity Protection status: enabled.\n"),
        }

    def test_everything(self) -> None:
        plist = self.root / "Library/LaunchDaemons/com.example.job.plist"
        plist.parent.mkdir(parents=True)
        plist.write_bytes(plistlib.dumps({"Label": "x", "Program": "/opt/job"}))
        s = self.scan(darwin=True)
        value = {k: f.value for k, f in s.items.items()}
        daemon = s.items["file:/Library/LaunchDaemons/com.example.job.plist"]
        self.assertEqual(daemon.what, "launchd item, runs /opt/job")
        self.assertEqual(value["login:Notes Helper"], "/Applications/N.app")
        self.assertEqual(value["user:me"], "uid 501, /bin/zsh")
        self.assertIn("admin:admin:root", value)
        self.assertEqual(value["remote:ssh"], "on")
        self.assertEqual(value["remote:screen"], "off")
        self.assertEqual(value["port:8080:local"], "/Apps/My Server")
        self.assertEqual(value["port:22:everyone"], "/sbin/launchd")
        self.assertNotIn("port:50000:one-network", value)
        self.assertEqual(value["protection:firewall"], "off")
        for key in ("filevault", "gatekeeper", "sip"):
            self.assertEqual(value[f"protection:{key}"], "on")
        self.assertEqual(
            list(s.unread), ["background items that apps register themselves"]
        )

    def test_nothing_answers(self) -> None:
        self.replies.clear()
        s = self.scan(darwin=True)
        self.assertEqual([k for k in s.items if not k.startswith("file:")], [])
        for check in (
            "login items",
            "users",
            "admin groups",
            "remote login (ssh)",
            "screen sharing",
            "open ports",
            "macOS firewall",
            "FileVault disk encryption",
            "Gatekeeper app checks",
            "System Integrity Protection",
        ):
            self.assertIn(check, s.unread)

    def test_older_netstat_columns(self) -> None:
        self.assertEqual(tw.parse_netstat(NETSTAT_OLD), [("*", "5900", [321])])

    def ports(self, s: tw.Scan) -> dict[str, str]:
        return {k: f.value for k, f in s.items.items() if k.startswith("port:")}

    def test_empty_netstat_is_unread_not_zero_ports(self) -> None:
        for out in ("", "\n", "Active Internet connections\n"):
            self.replies["netstat"] = (0, out)
            s = self.scan(darwin=True)
            self.assertEqual(self.ports(s), {})
            self.assertIn("netstat listed nothing", s.unread[tw.ALL_PORTS])
            self.assertIn(tw.OWN_PORTS, s.unread)

    def test_lsof_fallback_says_what_it_misses(self) -> None:
        self.replies["lsof -nP -iTCP -sTCP:LISTEN"] = (0, LSOF)
        for reply in ((0, ""), (1, "netstat: sysctl failed")):
            self.replies["netstat"] = reply
            s = self.scan(darwin=True)
            self.assertEqual(
                self.ports(s),
                {
                    "port:8080:local": "/Apps/My Server",
                    "port:9000:everyone": "/Apps/My Server",
                },
            )
            self.assertIn("system programs", s.unread[tw.ALL_PORTS])
            self.assertNotIn(tw.OWN_PORTS, s.unread)

    def macos_27(self) -> None:
        self.replies |= {
            "netstat": (0, ""),
            "lsof": (0, LSOF_27),
            "nettop": (0, NETTOP_27),
            "ps -Axo pid=,comm=": (0, PS_27),
            "ps -Axo pid=,args=": (0, PS_27),
        }

    def test_ports_of_system_programs_when_netstat_is_empty(self) -> None:
        """macOS 27 hides them from netstat under Homebrew's or uv's Python, so a new
        one went unreported."""
        self.macos_27()
        s = self.scan(darwin=True)
        self.assertEqual(
            self.ports(s),
            {
                "port:8021:local": "/sbin/launchd",
                f"port:any:{TAILSCALE}:local": TAILSCALE,
                f"port:any:{TAILSCALE}:everyone": TAILSCALE,
                "port:7000:everyone": AIRPLAY,
                "port:32222:local": f"{ORB_NETWORK}, {ORB_HELPER}",
                f"port:any:{ORB_NETWORK}:local": ORB_NETWORK,
                f"port:any:{ORB_HELPER}:local": ORB_HELPER,
            },
        )
        self.assertFalse({tw.ALL_PORTS, tw.OWN_PORTS} & s.unread.keys())

    def test_failed_nettop_is_said(self) -> None:
        self.macos_27()
        for reply in ((0, ",state,\n"), (1, NETTOP_27)):
            self.replies["nettop"] = reply
            s = self.scan(darwin=True)
            self.assertIn("nettop", s.unread[tw.ALL_PORTS])
            self.assertNotIn("port:8021:local", self.ports(s))
            self.assertIn("port:7000:everyone", self.ports(s))

    def test_list_saved_before_system_ports_were_read(self) -> None:
        self.macos_27()
        del self.replies["nettop"]
        rows = LSOF_27.splitlines(keepends=True)
        self.replies["lsof"] = (0, "".join(r for r in rows if "AirPlay" not in r))
        state = tw.State()
        self.snap(state)
        self.replies |= {"nettop": (0, NETTOP_27), "lsof": (0, LSOF_27)}
        # AirPlay's port opened since. lsof could always see it, so it is a change.
        new = {"port:7000:everyone": "new"}
        self.assertEqual(self.snap(state), new)
        said = f"first reading of {tw.ALL_PORTS}: 3 items accepted"
        self.assertIn(said, "\n".join(tw.render_changes(state)))
        # From then on, a port that a system program opens is a change.
        text = NETTOP_27.replace("127.0.0.1:8021", "*:22")
        self.replies["nettop"] = (0, text)
        self.assertEqual(self.snap(state), {**new, "port:22:everyone": "new"})

    def test_empty_lsof_is_unread(self) -> None:
        self.replies |= {"netstat": (0, ""), "lsof": (1, "")}
        self.assertIn(tw.OWN_PORTS, self.scan(darwin=True).unread)

    def snap(self, state: tw.State) -> dict[str, str]:
        tw.record(state, self.scan(darwin=True), 100)
        return {c.id: c.kind for c in tw.changes(state)}

    def test_netstat_going_blind_and_coming_back(self) -> None:
        state = tw.State()
        self.snap(state)
        self.replies |= {"netstat": (0, ""), "lsof": (0, LSOF)}
        # The system's port 22 is unknown now, not gone; port 9000 is new.
        self.assertEqual(self.snap(state), {"port:9000:everyone": "new"})
        # Closing one of your own ports is still noticed.
        self.replies["lsof"] = (0, LSOF.replace("127.0.0.1:8080", "*:9000"))
        self.replies["lsof"] = (0, self.replies["lsof"][1].replace("[::1]:8080", "*:1"))
        self.assertEqual(self.snap(state)["port:8080:local"], "gone")

    def test_list_saved_by_the_faulty_version(self) -> None:
        """It recorded 0 ports, said nothing, and had no `never_read`."""
        self.replies["netstat"] = (0, "")
        state = tw.State()
        self.snap(state)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tripwire.json"
            tw.save(path, state)
            raw = json.loads(path.read_text())
            del raw["never_read"], raw["first_read"]
            del raw["unread"][tw.ALL_PORTS], raw["unread"][tw.OWN_PORTS]
            path.write_text(json.dumps(raw))
            state = tw.load(path)
            self.replies["lsof"] = (0, LSOF)
            self.assertEqual(self.snap(state), {})
            accepted = state.items["port:9000:everyone"].accepted
            assert accepted
            self.assertEqual(accepted.why, tw.NOT_REVIEWED)
            said = [ln for ln in tw.render_changes(state) if "first reading" in ln]
            self.assertEqual(len(said), 1)
            self.assertIn("2 items", said[0])
            # Once read, a port that turns up later is new, also after a reload.
            tw.save(path, state)
            state = tw.load(path)
        self.replies["lsof"] = (0, LSOF.replace("[::1]:8080", "*:9001"))
        self.assertEqual(self.snap(state), {"port:9001:everyone": "new"})
        self.assertNotIn("first reading", "\n".join(tw.render_changes(state)))
        # The day netstat works again, the system's ports are a first reading too.
        self.replies["netstat"] = (0, NETSTAT)
        self.assertNotIn("port:22:everyone", self.snap(state))

    def test_restart_with_another_number_is_no_change(self) -> None:
        self.replies |= {"netstat": (0, ""), "lsof": (0, LSOF.replace("9000", "49152"))}
        state = tw.State()
        self.snap(state)
        self.assertIn("port:any:/Apps/My Server:everyone", state.items)
        self.replies["lsof"] = (0, LSOF.replace("9000", "65535"))
        self.assertEqual(self.snap(state), {})
        # The same program, now reachable by more: noticed.
        text = LSOF.replace("127.0.0.1:8080", "*:8080").replace("9000", "65535")
        self.replies["lsof"] = (0, text)
        self.assertEqual(self.snap(state), {"port:8080:everyone": "new"})

    def test_orbstack_port_numbered_by_linux(self) -> None:
        """Each start of a program in a Linux machine was reported as a new port."""
        self.replies |= {
            "netstat": (0, ""),
            "lsof": (0, LSOF_ORBSTACK),
            "ps -Axo pid=,comm=": (0, PS_ORBSTACK),
            "ps -Axo pid=,args=": (0, PS_ORBSTACK),
        }
        state = tw.State()
        self.snap(state)
        self.assertEqual(
            {k: i.value for k, i in state.items.items() if k.startswith("port:")},
            {
                "port:32222:local": f"{ORB_NETWORK}, {ORB_HELPER}",
                f"port:any:{ORB_HELPER}:local": ORB_HELPER,
                f"port:any:{ORB_NETWORK}:local": ORB_NETWORK,
            },
        )
        self.replies["lsof"] = (0, LSOF_ORBSTACK.replace("35983", "37245"))
        self.assertEqual(self.snap(state), {})
        # Reachable by more than this Mac: noticed.
        self.replies["lsof"] = (0, LSOF_ORBSTACK.replace("127.0.0.1:35983", "*:35983"))
        self.assertEqual(
            {k for k, kind in self.snap(state).items() if kind == "new"},
            {f"port:any:{ORB_HELPER}:everyone", f"port:any:{ORB_NETWORK}:everyone"},
        )
        # Another program under such a number picked it itself: kept by number.
        other = PS_ORBSTACK.replace("/OrbStack.app/", "/Other.app/")
        self.replies |= {
            "lsof": (0, LSOF_ORBSTACK),
            "ps -Axo pid=,comm=": (0, other),
            "ps -Axo pid=,args=": (0, other),
        }
        self.assertEqual(self.snap(state)["port:35983:local"], "new")

    def test_saved_list_with_orbstack_numbers_is_folded(self) -> None:
        """A list from the version before held one item for each of these ports."""
        self.replies |= {
            "netstat": (0, ""),
            "lsof": (0, LSOF_ORBSTACK.replace("35983", "37245")),
            "ps -Axo pid=,comm=": (0, PS_ORBSTACK),
            "ps -Axo pid=,args=": (0, PS_ORBSTACK),
        }
        both = f"{ORB_NETWORK}, {ORB_HELPER}"
        state = self.numbered((32222, both, both), (35983, both, both))
        self.assertEqual(self.port_changes(state), {})

    def ports_read_twice(
        self,
        first: str,
        second: str,
        ps: tuple[str, str],
        nettop: tuple[str, str] = ("", ""),
    ) -> dict[str, str]:
        """The open ports when lsof, nettop and ps answer differently the second time."""
        answers = {
            "netstat": iter(("", "")),
            "lsof": iter((first, second)),
            "nettop": iter(nettop),
            "ps": iter((ps[0], ps[0], ps[1], ps[1])),  # each reading asks ps twice
        }

        def run(cmd: list[str]) -> tuple[int, str]:
            return 0, next(answers[cmd[0]])

        s = tw.Scan(root=self.root, home=self.home, run=run)
        tw.ports(s, darwin=True)
        return self.ports(s)

    def test_port_that_closed_during_the_check(self) -> None:
        """Its program ended between lsof and ps, so the port was reported as new,
        with "program not readable" or, for a while, "<defunct>" as the program."""
        stays = {"port:32222:local": ORB_HELPER}
        for ended in ("", "27216 <defunct>\n"):
            ps = PS_ORBSTACK + ended
            with self.subTest(ended=ended):
                got = self.ports_read_twice(ROW_32222 + ROW_PARENT, ROW_32222, (ps, ps))
                self.assertEqual(got, stays)

    def test_port_still_open_after_its_program_ended_is_kept(self) -> None:
        unnamed = {"port:32222:local": ORB_HELPER, "port:62819:local": tw.NO_PROGRAM}
        opened = ROW_32222 + ROW_PARENT
        for why, second in (("still listed", opened), ("second lsof failed", "")):
            with self.subTest(why):
                got = self.ports_read_twice(opened, second, (PS_ORBSTACK, PS_ORBSTACK))
                self.assertEqual(got, unnamed)
        # Its child holds the port now, and gets named.
        ps = (PS_ORBSTACK, f"{PS_ORBSTACK}27246 {PYTHON}\n")
        self.assertEqual(
            self.ports_read_twice(opened, ROW_32222 + ROW_CHILD, ps),
            {"port:32222:local": ORB_HELPER, f"port:any:{PYTHON}:local": PYTHON},
        )

    def test_second_list_without_system_ports_closes_none(self) -> None:
        """A system program ended during the check. Only another list from nettop can
        tell that its port closed."""
        ps = PS_27.replace(f" 1513 {TAILSCALE}\n", "")
        port = "port:49166:local"
        closed = NETTOP_27.replace("127.0.0.1:49166<->*:*", "127.0.0.1:49170<->*:*")
        for second, kept in (("", True), (closed, False)):
            with self.subTest(kept=kept):
                got = self.ports_read_twice(
                    LSOF_27, LSOF_27, (ps, ps), (NETTOP_27, second)
                )
                self.assertEqual(got.get(port), tw.NO_PROGRAM if kept else None)

    def test_fixed_port_that_closed_during_the_check_is_still_reported(self) -> None:
        """Only numbers that change at each start are noise."""
        ps = f"27216 {PYTHON}\n"
        self.assertEqual(
            self.ports_read_twice(ROW_32222 + ROW_PARENT, ROW_PARENT, (ps, ps)),
            {"port:32222:local": tw.NO_PROGRAM, f"port:any:{PYTHON}:local": PYTHON},
        )

    def numbered(self, *rows: tuple[int, str, str | None]) -> tw.State:
        """A list from before: (port, program, accepted program), all local."""
        state = tw.State(snapshots=[50])
        for port, program, ok in rows:
            state.items[f"port:{port}:local"] = tw.Item(
                *(tw.PORTS, f"port {port}", program, tw.OWN_PORTS, 50, 50, [50]),
                tw.Accepted(ok, "me", f"why {port}", 50) if ok else None,
            )
        return state

    def port_changes(self, state: tw.State) -> dict[str, str]:
        return {k: v for k, v in self.snap(state).items() if k.startswith("port:")}

    def test_saved_list_with_numbers_shows_no_change(self) -> None:
        text = LSOF.replace("127.0.0.1:8080", "127.0.0.1:50009")
        self.replies |= {"netstat": (0, ""), "lsof": (0, text)}
        app = "/Apps/My Server"
        state = self.numbered((8080, app, app), (50001, app, app), (50002, app, None))
        self.assertEqual(self.port_changes(state), {"port:9000:everyone": "new"})
        item = state.items[f"port:any:{app}:local"]
        self.assertEqual((item.first, item.seen), (50, [50, 100]))
        assert item.accepted
        self.assertEqual((item.accepted.value, item.accepted.why), (app, "why 50001"))
        self.assertNotIn("port:50001:local", state.items)

    def test_folding_a_saved_list_hides_no_waiting_change(self) -> None:
        self.replies |= {
            "netstat": (0, ""),
            "lsof": (0, LSOF.replace("::1]:8080", "::1]:50001")),
        }
        app = "/Apps/My Server"
        state = self.numbered((8080, app, app), (50001, app, "/Apps/Other"))
        got = self.port_changes(state)
        self.assertEqual(got[f"port:any:{app}:local"], "new")
        self.assertEqual(got["port:any:/Apps/Other:local"], "gone")

    def test_saved_port_shared_by_two_programs(self) -> None:
        self.replies |= {"netstat": (0, ""), "lsof": (0, LSOF)}
        self.replies["lsof"] = (0, LSOF.replace("[::1]:8080", "[::1]:50001"))
        app = "/Apps/My Server"
        both = f"/Apps/B, {app}"
        got = self.port_changes(self.numbered((8080, app, app), (50001, both, both)))
        self.assertEqual(
            got, {"port:9000:everyone": "new", "port:any:/Apps/B:local": "gone"}
        )

    def test_old_list_with_ports_or_from_linux_is_left_alone(self) -> None:
        mac = {tw.APP_ITEMS: "needs root"}
        port = tw.Item(tw.PORTS, "port 22", "x", tw.ALL_PORTS, 1, 1)
        for unread, items, want in (
            (mac, {}, [tw.ALL_PORTS, tw.OWN_PORTS]),
            (mac, {"port:22:everyone": port}, []),
            ({}, {}, []),  # Linux: ss works, so 0 ports was a real reading
        ):
            self.assertEqual(tw.never_read_before(unread, items), want)


class TestScope(unittest.TestCase):
    def test_scope(self) -> None:
        for host, want in (
            ("127.0.0.53%lo", "local"),
            ("[::ffff:127.0.0.1]", "local"),
            ("[::]", "everyone"),
            ("*", "everyone"),
            ("fd7a:115c:a1e0::1", "tailnet"),
            ("fe80::1%lo0", "local"),
            ("fe80::1%en0", "one network"),
            ("0.0.0.0%lo", "local"),
            ("[::]%eth0", "one network"),
            ("garbled", "one network"),
        ):
            self.assertEqual(tw.scope(host), want, host)


def found(value: str = "a", check: str = "c") -> tw.Found:
    return tw.Found(tw.WAYS_IN, "thing", value, check)


class TestAcceptedList(unittest.TestCase):
    def setUp(self) -> None:
        self.state = tw.State()
        self.snap({"x": found()}, now=100)

    def snap(
        self,
        items: dict[str, tw.Found],
        now: int = 0,
        unread: dict[str, str] | None = None,
    ) -> None:
        tw.record(self.state, tw.Scan(items=items, unread=unread or {}), now)

    def kinds(self) -> dict[str, str]:
        return {c.id: c.kind for c in tw.changes(self.state)}

    def test_first_snapshot_is_accepted_but_not_reviewed(self) -> None:
        self.assertEqual(self.kinds(), {})
        accepted = self.state.items["x"].accepted
        assert accepted
        self.assertEqual(accepted.why, tw.NOT_REVIEWED)

    def test_new_changed_gone(self) -> None:
        self.snap({"x": found("b"), "y": found()})
        self.assertEqual(self.kinds(), {"x": "changed", "y": "new"})
        self.assertIn("a  =>  b", "\n".join(tw.render_changes(self.state)))
        self.snap({})
        self.assertEqual(self.kinds(), {"x": "gone", "y": "came and went"})

    def test_unread_check_is_not_gone(self) -> None:
        self.snap({}, unread={"c": "Permission denied"})
        self.assertEqual(self.kinds(), {})
        self.assertIn(
            "· couldn't read c: Permission denied", tw.render_changes(self.state)
        )

    def test_first_reading_of_a_check_that_never_worked(self) -> None:
        self.state = tw.State()
        self.snap({"x": found()}, now=100, unread={"k": "denied", "c": "partly"})
        self.snap({"x": found()}, unread={"k": "denied"})
        self.snap({"x": found(), "y": found(check="k"), "z": found()})
        self.assertEqual(self.kinds(), {"z": "new"})  # c had been read in part
        self.assertIn("first reading of k: 1 items", tw.render_changes(self.state)[-1])

    def test_check_that_worked_once_gets_no_second_first_reading(self) -> None:
        self.snap({"x": found()}, unread={"k": "denied"})
        self.snap({"x": found(), "y": found(check="k")})
        self.assertEqual(self.kinds(), {"y": "new"})

    def test_accept(self) -> None:
        self.snap({"x": found("b"), "y": found()})
        with self.assertRaises(KeyError):
            tw.accept(self.state, ["y", "typo"], "me", "mine", 1)
        self.assertEqual(self.kinds(), {"x": "changed", "y": "new"})
        tw.accept(self.state, ["x", "y"], "me", "mine", 1)
        self.assertEqual(self.kinds(), {})
        self.snap({"y": found()})
        tw.accept(self.state, ["x"], "me", "removed it", 2)
        self.assertEqual(self.kinds(), {})
        self.snap({"x": found(), "y": found()})
        self.assertEqual(self.kinds(), {"x": "new"})

    def test_seen_count_and_forgetting(self) -> None:
        self.snap({"x": found(), "brief": found()})
        self.snap({"x": found()})
        self.assertIn(
            "in 1 of the last 3 snapshots", "\n".join(tw.render_changes(self.state))
        )
        for _ in range(tw.KEEP):
            self.snap({})
        self.assertEqual(len(self.state.snapshots), tw.KEEP)
        self.assertEqual(self.kinds(), {"x": "gone"})  # accepted: never forgotten

    def test_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "new" / "tripwire.json"
            self.assertEqual(tw.load(path), tw.State())
            tw.save(path, self.state)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            self.assertEqual(tw.load(path), self.state)
            for bad in ("", "[]", json.dumps({"items": {}})):
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    tw.load(path)


if __name__ == "__main__":
    unittest.main()
