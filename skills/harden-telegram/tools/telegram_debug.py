#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "typer>=0.12",
# ]
# ///
"""
Telegram MCP diagnostic tool — gathers all logs and system state at once.

Default mode (no subcommand): full human-readable diagnostic report.
    telegram_debug.py                                  # Full report
    telegram_debug.py --json                           # ...as JSON (pipe to jq)
    telegram_debug.py --tail 50                        # More log lines (default 20)

Subcommands (run `telegram_debug.py --help` for the current list):
    doctor                                             # Validate two-process chain (exit 1 on failure)
    paths                                              # Path inventory with existence check
    direct-send "hi" [--chat-id N]                     # EMERGENCY Bot API send (bypasses MCP)
    send-reply "hi" --reply-to N --chat-id N           # Threaded reply
    react 👍 --message-id N --chat-id N                 # Set reaction
    undelivered                                        # Undelivered gate-allowed inbound rows as JSON
"""

import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import typer

# Injectable /proc readers (tests pass fakes).
StatReader = Callable[[int], tuple[str, int] | None]
CmdlineReader = Callable[[int], list[str] | None]
OwnerFinder = Callable[[int], int | None]

# `typer` is imported lazily inside the CLI entry-point so that tests and
# other importers (system Python, pre-commit hooks) don't need it on the
# module path. Only `python3 telegram_debug.py <subcommand>` needs it, and
# the PEP 723 shebang (`uv run --script`) provides it on that path.


def _state_dir() -> Path:
    return Path(
        os.environ.get(
            "TELEGRAM_STATE_DIR", str(Path.home() / ".claude" / "channels" / "telegram")
        )
    ).expanduser()


STATE_DIR = _state_dir()
PLUGIN_DIR = (
    Path(os.environ.get("HOME", "/tmp"))
    / ".claude"
    / "plugins"
    / "cache"
    / "claude-plugins-official"
    / "telegram"
)
LOG_DB = (
    Path(
        os.environ.get("LARRY_TELEGRAM_DIR", str(Path.home() / "larry-telegram"))
    ).expanduser()
    / "telegram_log.db"
)


def run(cmd: list[str], timeout: int = 5) -> str:
    """Run a command and return stdout, or error string."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
        return f"ERROR: {e}"


TELEGRAM_PLUGIN_MARKER = "claude-plugins-official/telegram"

# Identifier that only exists in a server.ts carrying the channel gate (the
# refusal to run outside a `--channels …telegram…` session). Grepping the
# deployed file for it is how the doctor tells a gated deploy from a stale or
# upstream-vanilla one. If server.ts renames the function, rename it here.
CHANNEL_GATE_SENTINEL = "channelGateDecision"


def check_bun_processes() -> list[dict]:
    """Find all bun server.ts processes, distinguishing Telegram bot from other bun."""
    output = run(["bash", "-c", r"\ps -eo pid,ppid,tty,args"])
    if output.startswith("ERROR"):
        output = run(["/usr/bin/ps", "-eo", "pid,ppid,tty,args"])
    processes = []
    for line in output.splitlines():
        if "bun" in line and "server.ts" in line and "grep" not in line:
            parts = line.split(None, 3)  # pid, ppid, tty, cmd
            if len(parts) < 4:
                continue
            pid = parts[0].strip()
            ppid = parts[1].strip()
            tty = parts[2].strip()
            cmd = parts[3].strip()
            # Check /proc/<pid>/cwd to confirm this is the telegram plugin
            cwd = _proc_cwd(pid)
            is_telegram = TELEGRAM_PLUGIN_MARKER in (cwd or "")
            processes.append(
                {
                    "pid": pid,
                    "ppid": ppid,
                    "tty": tty,
                    "cmd": cmd,
                    "cwd": cwd,
                    "is_telegram": is_telegram,
                }
            )
    return processes


def _have_procfs() -> bool:
    """True on hosts with a Linux-style /proc (false on macOS)."""
    return os.path.isdir("/proc/self")


def _tool_path(name: str) -> str | None:
    """Absolute path of a read-only inspection tool, or None.

    Prefers the system locations over $PATH: interactive shells routinely
    alias or shadow `ps` (e.g. with `procs`), whose flags differ.
    """
    import shutil

    for candidate in (f"/bin/{name}", f"/usr/bin/{name}", f"/usr/sbin/{name}"):
        if os.access(candidate, os.X_OK):
            return candidate
    return shutil.which(name)


def _run_inspect(argv: list[str]) -> str | None:
    """Thin wrapper for the read-only `ps` / `lsof` calls used without /proc.

    Never signals anything. Returns stdout, or None on any failure (tool
    missing, non-zero exit — `ps -p` exits 1 for a dead pid — or timeout).
    """
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return r.stdout


def _ps_fields(pid: int | str, fields: str) -> str | None:
    """`ps -ww -o <fields> -p <pid>` for one pid, or None if unavailable."""
    ps = _tool_path("ps")
    if ps is None:
        return None
    try:
        pid_arg = str(int(pid))
    except (TypeError, ValueError):
        return None
    out = _run_inspect([ps, "-ww", "-o", fields, "-p", pid_arg])
    if out is None or not out.strip():
        return None
    return out


def process_introspection_error() -> str | None:
    """Why bridge/session checks cannot run on this host, or None if they can.

    Linux reads /proc. Hosts without it (macOS) fall back to `ps` for
    comm/ppid/argv and `lsof` for cwd. With neither, every ownership check
    would silently see "no bridges" — the doctor must say so instead.
    """
    if _have_procfs():
        return None
    missing = [t for t in ("ps", "lsof") if _tool_path(t) is None]
    if missing:
        return (
            f"bridge checks unsupported on this OS ({sys.platform}): no /proc and "
            f"no {'/'.join(missing)} — bridge ownership and session checks are blind"
        )
    return None


def parse_lsof_cwd(output: str) -> str | None:
    """Extract the cwd path from `lsof -a -p <pid> -d cwd -Fn` output.

    Field output is one item per line: `p<pid>`, `fcwd`, `n<path>`.
    """
    for line in output.splitlines():
        if line.startswith("n") and len(line) > 1:
            return line[1:]
    return None


def _proc_cwd(pid: str) -> str | None:
    """Working directory of a pid: /proc/<pid>/cwd, or `lsof` without /proc."""
    if _have_procfs():
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except (OSError, ValueError):
            return None
    lsof = _tool_path("lsof")
    if lsof is None:
        return None
    try:
        pid_arg = str(int(pid))
    except (TypeError, ValueError):
        return None
    out = _run_inspect([lsof, "-a", "-p", pid_arg, "-d", "cwd", "-Fn"])
    return parse_lsof_cwd(out) if out else None


def parse_proc_stat(data: str) -> tuple[str, int] | None:
    """Parse /proc/<pid>/stat contents into (comm, ppid).

    The comm field is wrapped in parens and can contain spaces or parens
    itself, so we anchor on the *last* ')' rather than splitting whitespace
    naively. Returns None on any malformed input.
    """
    rparen = data.rfind(")")
    lparen = data.find("(")
    if rparen == -1 or lparen == -1 or rparen < lparen:
        return None
    comm = data[lparen + 1 : rparen]
    tail = data[rparen + 1 :].split()
    # tail[0] is state, tail[1] is ppid
    if len(tail) < 2:
        return None
    try:
        ppid = int(tail[1])
    except ValueError:
        return None
    return (comm, ppid)


def parse_ps_stat(output: str) -> tuple[str, int] | None:
    """Parse `ps -o ppid=,comm=` output for one pid into (comm, ppid).

    macOS prints comm as the full executable path (which may contain
    spaces), so take everything after the ppid and keep the basename — that
    matches the short comm /proc/<pid>/stat reports on Linux.
    """
    line = output.strip()
    if not line:
        return None
    parts = line.split(None, 1)
    if len(parts) < 2:
        return None
    try:
        ppid = int(parts[0])
    except ValueError:
        return None
    comm = os.path.basename(parts[1].strip())
    if not comm:
        return None
    return (comm, ppid)


def _read_proc_stat(pid: int) -> tuple[str, int] | None:
    """Return (comm, ppid) for a PID, or None if the process is gone.

    /proc/<pid>/stat on Linux; `ps` on hosts without /proc (macOS).
    """
    if not _have_procfs():
        out = _ps_fields(pid, "ppid=,comm=")
        return parse_ps_stat(out) if out else None
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
    except (OSError, ValueError):
        return None
    return parse_proc_stat(data)


def _pid_alive(pid: int) -> bool:
    """Best-effort liveness probe that works across UIDs."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # Signal denied → the process exists but isn't ours. Still alive.
        return True
    except OSError:
        return False


def _find_owning_claude(
    pid: int,
    *,
    stat_reader: StatReader = _read_proc_stat,
) -> int | None:
    """Walk the ppid chain from `pid` until we hit a process whose comm starts with `claude`.

    Returns the PID of the nearest claude ancestor, or None if the chain
    reaches init without finding one (or breaks because a process went
    away mid-walk). `stat_reader` is injected for tests.

    Matches `claude`, `claude-code`, `claude-1m`, etc. Linux truncates comm
    to TASK_COMM_LEN-1 = 15 chars, so any launcher/shim that starts with
    "claude" fits and still matches here.
    """
    seen: set[int] = set()
    current = pid
    while current and current > 1:
        # Guard against self-loops and pid-reuse cycles.
        if current in seen:
            return None
        seen.add(current)
        info = stat_reader(current)
        if info is None:
            return None
        comm, ppid = info
        if comm.startswith("claude"):
            return current
        current = ppid
    return None


def _read_proc_cmdline(pid: int) -> list[str] | None:
    """Return argv of a PID from /proc/<pid>/cmdline, or None if unreadable.

    The file is null-separated; a trailing null terminates the final arg.

    Without /proc (macOS) the argv comes from `ps -o command=`, split on
    whitespace. That is lossy for arguments containing spaces, which is fine
    for the only consumer — finding a `--channels` flag and its value.
    """
    if not _have_procfs():
        out = _ps_fields(pid, "command=")
        return out.split() if out else None
    try:
        data = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return None
    if not data:
        return None
    parts = data.rstrip(b"\x00").split(b"\x00")
    return [p.decode("utf-8", errors="replace") for p in parts]


def session_subscribed_to_telegram(argv: list[str]) -> bool:
    """Return True iff argv has a `--channels` value mentioning telegram.

    Accepts both `--channels X` and `--channels=X`. A single `--channels`
    flag may carry a comma-separated list (`a,b,c`) — we split and check
    each entry. Values are matched case-insensitively against the literal
    substring 'telegram' to stay tolerant of plugin name variations like
    `plugin:telegram@claude-plugins-official`.
    """
    i = 0
    while i < len(argv):
        arg = argv[i]
        value: str | None = None
        if arg == "--channels":
            if i + 1 < len(argv):
                value = argv[i + 1]
                i += 2
            else:
                i += 1
                continue
        elif arg.startswith("--channels="):
            value = arg[len("--channels=") :]
            i += 1
        else:
            i += 1
            continue
        if value is None:
            continue
        for entry in value.split(","):
            if "telegram" in entry.lower():
                return True
    return False


def classify_bridges(
    pids: list[int],
    our_claude_pid: int | None,
    *,
    stat_reader: StatReader = _read_proc_stat,
    is_alive: Callable[[int], bool] = _pid_alive,
) -> list[dict]:
    """Classify each bun server.ts PID by which Claude session owns it.

    Classifications:
      - "ours":          owning claude == our_claude_pid
      - "other-session": owning claude is alive but not ours
      - "orphaned":      no owning claude found, or it's dead

    Pure function — all I/O is injected via `stat_reader` / `is_alive`
    so tests can drive it without touching /proc.
    """
    bridges: list[dict] = []
    for pid in pids:
        owning = _find_owning_claude(pid, stat_reader=stat_reader)
        if owning is None:
            classification = "orphaned"
        elif owning == our_claude_pid:
            classification = "ours"
        elif is_alive(owning):
            classification = "other-session"
        else:
            classification = "orphaned"
        bridges.append(
            {
                "pid": pid,
                "owning_claude": owning,
                "classification": classification,
            }
        )
    return bridges


def classify_bridge_gating(
    pids: list[int],
    *,
    find_owning_claude: OwnerFinder = _find_owning_claude,
    read_cmdline: CmdlineReader = _read_proc_cmdline,
) -> list[dict]:
    """Decide, per bridge pid, whether its owning session asked for the channel.

    The telegram plugin is enabled user-wide, so every claude on the box used
    to spawn a bridge and every bridge polled the same inbound.db — a Gas City
    role session claimed Igor's message on 2026-09-22. server.ts now refuses to
    start unless its owning claude carries `--channels …telegram…`; this
    function is the doctor's independent check that no ungated bridge survived
    (a pre-gate process, or a stale plugin-cache copy without the gate).

      gated=True   owning claude has --channels telegram — legitimate
      gated=False  owning claude never asked for the channel — it is racing
                   for Igor's inbound rows
      gated=None   ancestry unreadable (claude exited, /proc raced) — unknown

    Pure function — all I/O is injected so tests can drive it without /proc.
    """
    rows: list[dict] = []
    for pid in pids:
        owning = find_owning_claude(pid)
        argv = read_cmdline(owning) if owning is not None else None
        rows.append(
            {
                "pid": pid,
                "owning_claude": owning,
                "gated": None if argv is None else session_subscribed_to_telegram(argv),
            }
        )
    return rows


def parse_bridge_pid(identity: str) -> int | None:
    """Extract the bridge pid from a `hostname:pid:starttime` delivered_to stamp.

    server.ts stamps `inbound.delivered_to` with either the harness session id
    (an opaque uuid, no colons) or `hostname:pid:starttime` (see BRIDGE_ID in
    server.ts). Returns the pid for the latter shape, None otherwise —
    session-id stamps are matched by exact string equality instead.
    """
    parts = identity.split(":")
    if len(parts) != 3:
        return None
    try:
        return int(parts[1])
    except ValueError:
        return None


def parse_iso_ts(ts: str) -> float | None:
    """Parse an inbound.db ISO-8601 `ts` into epoch seconds, or None.

    Rows are written by telegram_bot.py with tz-aware UTC timestamps; a naive
    timestamp is assumed UTC (matches the writer's convention).
    """
    if not ts:
        return None
    import datetime as _dt

    try:
        parsed = _dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_dt.timezone.utc)
    return parsed.timestamp()


def classify_delivered_rows(
    rows: list[dict],
    our_identities: set[str],
    our_bridge_pids: set[int],
    now: float,
    recent_window_s: float = 3600.0,
) -> dict[str, list[dict]]:
    """Classify delivered inbound rows for the doctor's DELIVERY check.

    Each row dict needs `id`, `ts`, `delivered_to`. A row is OURS when its
    delivered_to stamp is in `our_identities` (session-id form) or its
    embedded pid is in `our_bridge_pids` (hostname:pid:starttime form).
    Foreign rows split on age: within `recent_window_s` of `now` they are
    `foreign_recent` (red — messages are actively being lost to another
    session); older ones are `foreign_stale` (informational — e.g. a prior
    session legitimately handled them). Unparseable timestamps count as
    stale so a clock/format glitch can't page the operator. NULL/empty
    delivered_to is `unattributed` — normal for pre-migration rows.

    Pure — all process/DB I/O happens in the caller so tests can drive it
    directly.
    """
    out: dict[str, list[dict]] = {
        "ours": [],
        "unattributed": [],
        "foreign_recent": [],
        "foreign_stale": [],
    }
    for row in rows:
        identity = row.get("delivered_to")
        if not identity:
            out["unattributed"].append(row)
            continue
        pid = parse_bridge_pid(identity)
        if identity in our_identities or (pid is not None and pid in our_bridge_pids):
            out["ours"].append(row)
            continue
        ts_epoch = parse_iso_ts(row.get("ts") or "")
        if ts_epoch is not None and (now - ts_epoch) <= recent_window_s:
            out["foreign_recent"].append(row)
        else:
            out["foreign_stale"].append(row)
    return out


def check_claude_sessions() -> list[dict]:
    """Find all Claude Code sessions."""
    output = run(["bash", "-c", r"\ps -ef | grep -v grep | grep claude.*dangerously"])
    sessions = []
    for line in output.splitlines():
        if not line or "ERROR" in line:
            continue
        parts = line.split()
        sessions.append(
            {
                "pid": parts[1] if len(parts) > 1 else "?",
                "tty": parts[5] if len(parts) > 5 else "?",
                "has_channels": "--channels" in line,
                "cmd": " ".join(parts[7:]) if len(parts) > 7 else line,
            }
        )
    return sessions


def check_pid_file(_name: str, path: Path) -> dict:
    """Check a PID file and whether the process is alive."""
    result = {"file": str(path), "exists": path.exists()}
    if path.exists():
        try:
            pid = int(path.read_text().strip())
            result["pid"] = pid
            try:
                os.kill(pid, 0)
                result["alive"] = True
            except ProcessLookupError:
                result["alive"] = False
            except PermissionError:
                result["alive"] = True
        except (ValueError, OSError):
            result["pid"] = None
            result["alive"] = False
    return result


def check_server_log(n: int = 20) -> list[str]:
    """Read last N lines of server.log."""
    log_file = _base_dir() / "server.log"
    if not log_file.exists():
        return ["(no server.log)"]
    try:
        lines = log_file.read_text().strip().splitlines()
        return lines[-n:]
    except OSError:
        return ["(error reading server.log)"]


def check_inbound_log(n: int = 20) -> list[dict]:
    """Read current queue rows without creating or changing runtime state."""
    db = _base_dir() / "inbound.db"
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM inbound ORDER BY id DESC LIMIT ?", (n,)
                )
            ]
    except sqlite3.Error:
        return []


def check_telegram_db(n: int = 10) -> dict:
    """Check telegram_log.db for recent messages."""
    if not LOG_DB.exists():
        return {"exists": False}
    try:
        conn = sqlite3.connect(str(LOG_DB))
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM messages")
        total = cur.fetchone()[0]
        cur.execute(
            "SELECT count(*) FROM messages WHERE julianday(timestamp) >= julianday('now', '-24 hours')"
        )
        recent = cur.fetchone()[0]
        cur.execute(
            "SELECT timestamp, direction, tool_name, chat_id, substr(text,1,120) "
            "FROM messages ORDER BY timestamp DESC LIMIT ?",
            (n,),
        )
        last_n = [
            {"ts": r[0], "dir": r[1], "tool": r[2], "chat_id": r[3], "text": r[4]}
            for r in cur.fetchall()
        ]
        conn.close()
        return {
            "exists": True,
            "total": total,
            "recent_24h": recent,
            "last_messages": last_n,
        }
    except Exception as e:
        return {"exists": True, "error": str(e)}


def check_access_config() -> dict:
    """Read access.json summary."""
    access_file = STATE_DIR / "access.json"
    if not access_file.exists():
        return {"exists": False}
    try:
        data = json.loads(access_file.read_text())
        return {
            "exists": True,
            "dmPolicy": data.get("dmPolicy", "?"),
            "allowFrom_count": len(data.get("allowFrom", [])),
            "groups_count": len(data.get("groups", {})),
            "pending_count": len(data.get("pending", {})),
        }
    except (json.JSONDecodeError, OSError) as e:
        return {"exists": True, "error": str(e)}


def _source_dir() -> Path | None:
    """Canonical server.ts source directory (for hash-drift check).

    Resolution order:
      1. $TELEGRAM_SOURCE_DIR (explicit override, wins if set).
      2. Sibling `server/` directory of this skill — i.e. the canonical
         source vendored into `skills/harden-telegram/server/` in
         chop-conventions.
      3. None (drift check degrades to a note).

    The sibling-dir fallback makes the common case env-var-free: the skill
    ships the source it diagnoses, so by default the doctor can compare the
    plugin-cache copy against the checked-in canonical tree.
    """
    env = os.environ.get("TELEGRAM_SOURCE_DIR")
    if env:
        return Path(env).expanduser()
    # Fall back to the sibling server/ dir of this skill.
    # __file__ -> .../skills/harden-telegram/tools/telegram_debug.py
    #             .parent.parent == .../skills/harden-telegram/
    sibling = Path(__file__).resolve().parent.parent / "server"
    if (sibling / "server.ts").is_file():
        return sibling
    return None


def _source_server_ts() -> Path | None:
    d = _source_dir()
    return d / "server.ts" if d else None


def _file_hash(path: Path) -> str | None:
    """SHA-256 of a file, or None if unreadable."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    except OSError:
        return None


def check_plugin_deploy() -> dict:
    """Check if our custom server.ts is deployed and matches source."""
    # Find the version dir
    if not PLUGIN_DIR.exists():
        return {"installed": False}
    versions = sorted(
        [d for d in PLUGIN_DIR.iterdir() if d.is_dir() and d.name[0].isdigit()],
        reverse=True,
    )
    if not versions:
        return {"installed": False}
    version_dir = versions[0]  # newest version
    deployed_file = version_dir / "server.ts"
    source_ts = _source_server_ts()
    result: dict = {
        "installed": True,
        "version": version_dir.name,
        "deploy_path": str(deployed_file),
        "source_path": str(source_ts) if source_ts else None,
        "source_configured": source_ts is not None,
        "server_ts_exists": deployed_file.exists(),
    }
    if deployed_file.exists():
        result["is_symlink"] = deployed_file.is_symlink()
        if deployed_file.is_symlink():
            result["symlink_target"] = str(deployed_file.resolve())
            result["WARNING"] = "Symlinks break bun module resolution! Use cp instead."
        # Check feature markers
        try:
            content = deployed_file.read_text()
            result["has_resilience"] = "selectUndelivered" in content
            result["has_heartbeat"] = "heartbeat" in content
        except OSError:
            pass
        # Compare source vs deployed — only if a source dir is configured.
        if source_ts is not None:
            source_hash = _file_hash(source_ts)
            deploy_hash = _file_hash(deployed_file)
            result["source_hash"] = source_hash
            result["deploy_hash"] = deploy_hash
            if source_hash and deploy_hash:
                result["in_sync"] = source_hash == deploy_hash
                if not result["in_sync"]:
                    result["WARNING_DRIFT"] = (
                        "Source and deployed server.ts differ! "
                        f"Run: cp {source_ts} {deployed_file}"
                    )
            result["source_exists"] = source_ts.exists()
    return result


def check_watchdog() -> dict:
    """Check watchdog state."""
    pid_file = STATE_DIR / "watchdog.pid"
    test_file = STATE_DIR / "watchdog_test.json"
    result = {"pid": check_pid_file("watchdog", pid_file)}
    if test_file.exists():
        try:
            result["last_test"] = json.loads(test_file.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return result


def full_diagnostic(tail: int = 20) -> dict:
    """Run all diagnostic checks and return structured results."""
    return {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "bun_processes": check_bun_processes(),
        "claude_sessions": check_claude_sessions(),
        "bot_pid": check_pid_file("bot", _base_dir() / "bot.pid"),
        "server_log": check_server_log(n=tail),
        "inbound_log": check_inbound_log(n=tail),
        "telegram_db": check_telegram_db(n=tail),
        "access_config": check_access_config(),
        "plugin_deploy": check_plugin_deploy(),
        "watchdog": check_watchdog(),
    }


def print_report(diag: dict) -> None:
    """Print a human-readable diagnostic report."""
    print(f"=== Telegram MCP Diagnostic — {diag['timestamp']} ===\n")

    # Bun processes
    buns = diag["bun_processes"]
    tg_buns = [b for b in buns if b.get("is_telegram")]
    other_buns = [b for b in buns if not b.get("is_telegram")]
    print(
        f"BUN server.ts PROCESSES: {len(buns)} total ({len(tg_buns)} telegram, {len(other_buns)} other)"
    )
    if buns:
        for b in buns:
            tag = " [TELEGRAM]" if b.get("is_telegram") else ""
            print(f"  PID {b['pid']} (ppid {b['ppid']}, {b['tty']}){tag}")
            print(f"    cmd: {b['cmd']}")
            print(f"    cwd: {b.get('cwd', '?')}")
    else:
        print("  NONE RUNNING")

    # Claude sessions
    sessions = diag["claude_sessions"]
    print(f"\nCLAUDE SESSIONS: {len(sessions)}")
    for s in sessions:
        channels = " [+channels]" if s["has_channels"] else ""
        print(f"  PID {s['pid']} ({s['tty']}){channels}")

    # Bot PID
    bp = diag["bot_pid"]
    status = "ALIVE" if bp.get("alive") else "DEAD" if bp.get("exists") else "NO FILE"
    print(f"\nBOT PID: {bp.get('pid', 'n/a')} — {status}")

    # Plugin deploy
    pd = diag["plugin_deploy"]
    print("\nPLUGIN DEPLOY:")
    if pd.get("installed"):
        print(f"  Version: {pd.get('version')}")
        symlink = " ⚠️  SYMLINK (BROKEN!)" if pd.get("is_symlink") else " (real file)"
        print(f"  server.ts: {pd.get('server_ts_exists')}{symlink}")
        print(
            f"  Resilience: {pd.get('has_resilience', False)}  Heartbeat: {pd.get('has_heartbeat', False)}"
        )
        if pd.get("in_sync") is True:
            print(f"  Source ↔ Deploy: ✅ IN SYNC ({pd.get('deploy_hash')})")
        elif pd.get("in_sync") is False:
            print("  Source ↔ Deploy: ❌ DRIFTED")
            print(f"    source: {pd.get('source_hash')} ({pd.get('source_path')})")
            print(f"    deploy: {pd.get('deploy_hash')} ({pd.get('deploy_path')})")
            print(f"    Fix: cp {pd.get('source_path')} {pd.get('deploy_path')}")
        elif not pd.get("source_exists", True):
            print(f"  Source: ⚠️  {pd.get('source_path')} not found — can't verify sync")
    else:
        print("  NOT INSTALLED")

    # Server log
    print("\nSERVER LOG (last 10):")
    for line in diag["server_log"][-10:]:
        print(f"  {line}")

    # Inbound log
    inbound = diag["inbound_log"]
    print(f"\nINBOUND LOG: {len(inbound)} recent entries")
    for entry in inbound[-3:]:
        if "ts" in entry:
            print(
                f"  [{entry['ts']}] {entry.get('user', '?')}: {entry.get('text_preview', '')[:60]}"
            )

    # Telegram DB
    db = diag["telegram_db"]
    print("\nTELEGRAM DB:")
    if db.get("exists"):
        print(f"  Total messages: {db.get('total', '?')}")
        print(f"  Last 24h: {db.get('recent_24h', '?')}")
        for m in db.get("last_messages", []):
            text = (m.get("text") or "")[:70]
            print(f"  [{m['ts'][:19]}] {m['dir']:8s} {text}")
    else:
        print("  NOT FOUND")

    # Access config
    ac = diag["access_config"]
    print("\nACCESS CONFIG:")
    if ac.get("exists"):
        print(
            f"  dmPolicy: {ac.get('dmPolicy')}  allowFrom: {ac.get('allowFrom_count')}  groups: {ac.get('groups_count')}"
        )
    else:
        print("  NOT FOUND")

    # Watchdog
    wd = diag["watchdog"]
    wp = wd["pid"]
    ws = "ALIVE" if wp.get("alive") else "DEAD" if wp.get("exists") else "NO FILE"
    print(f"\nWATCHDOG: {wp.get('pid', 'n/a')} — {ws}")
    if "last_test" in wd:
        lt = wd["last_test"]
        print(f"  Last test: {lt.get('ts', '?')} — pane {lt.get('tmux_pane', '?')}")

    # Verdict
    print(f"\n{'=' * 60}")
    issues = []
    if len(tg_buns) == 0:
        issues.append("❌ No Telegram bun process running — bot is dead")
    if len(tg_buns) > 1:
        issues.append(
            f"⚠️  {len(tg_buns)} Telegram bun processes — zombie stealing updates"
        )
    if other_buns:
        pids = ", ".join(b["pid"] for b in other_buns)
        issues.append(
            f"ℹ️  {len(other_buns)} non-Telegram bun server.ts ({pids}) — ignored"
        )
    if pd.get("is_symlink"):
        issues.append("❌ server.ts is a symlink — bun can't resolve modules. Use cp!")
    if not pd.get("has_resilience"):
        issues.append("⚠️  Resilience features not deployed")
    if pd.get("in_sync") is False:
        issues.append("❌ Source/deploy server.ts DRIFTED — hot-patch is stale")
    sessions_with_channels = [s for s in sessions if s["has_channels"]]
    if len(sessions_with_channels) == 0:
        issues.append("⚠️  No Claude session launched with --channels flag")
    if len(sessions_with_channels) > 1:
        issues.append(
            f"⚠️  {len(sessions_with_channels)} sessions with --channels — will fight over bot token"
        )

    if issues:
        print("ISSUES FOUND:")
        for i in issues:
            print(f"  {i}")
    else:
        print("✅ All checks passed")


# ---------------------------------------------------------------------------
# Doctor mode — validate the full two-process chain end-to-end.
#
# Two-process layout (spec §telegram_debug.py doctor mode):
#   telegram_bot.py  (persistent)  → writes inbound.db + binds bot.sock
#   server.ts        (ephemeral)   → reads inbound.db, subscribes to bot.sock,
#                                    delivers to Claude over MCP
# Doctor prints a ✅/❌/⚠️ line per check and exits 1 on any failure.
# ---------------------------------------------------------------------------


OK = "✅"
BAD = "❌"
WARN = "⚠️ "


def _base_dir() -> Path:
    return Path(
        os.environ.get("LARRY_TELEGRAM_DIR", str(Path.home() / "larry-telegram"))
    ).expanduser()


def _fmt_age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    if seconds < 86400:
        hours, rem = divmod(seconds, 3600)
        return f"{hours}h {rem // 60}m"
    days, rem = divmod(seconds, 86400)
    return f"{days}d {rem // 3600}h"


class DoctorReport:
    """Accumulator for doctor checks. Tracks pass/fail across sections."""

    def __init__(self) -> None:
        self.failures = 0
        self.lines: list[str] = []

    def section(self, name: str) -> None:
        self.lines.append(f"\n{name}:")

    def ok(self, msg: str) -> None:
        self.lines.append(f"  {OK} {msg}")

    def warn(self, msg: str) -> None:
        self.lines.append(f"  {WARN} {msg}")

    def fail(self, msg: str) -> None:
        self.lines.append(f"  {BAD} {msg}")
        self.failures += 1

    def note(self, msg: str) -> None:
        """Informational line with no pass/fail semantics — for log tails,
        secondary file paths, anything that adds context but isn't a check."""
        self.lines.append(f"  · {msg}")

    def render(self) -> str:
        out = ["=== Telegram Doctor ==="]
        out.extend(self.lines)
        out.append("")
        out.append("=" * 60)
        if self.failures == 0:
            out.append(f"{OK} All checks passed")
        else:
            out.append(f"{BAD} {self.failures} checks failed")
        return "\n".join(out)


def _doctor_check_bot_pid(report: DoctorReport, base: Path) -> None:
    report.section("TELEGRAM_BOT.PY")
    pid_file = base / "bot.pid"
    if not pid_file.exists():
        report.fail(f"bot.pid missing at {pid_file}")
        return
    try:
        pid = int(pid_file.read_text().strip())
    except (ValueError, OSError) as e:
        report.fail(f"bot.pid unreadable: {e}")
        return
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        report.fail(f"bot.pid says {pid} but process is dead")
        return
    except PermissionError:
        pass  # alive, owned by another user (shouldn't happen but OK)
    try:
        uptime = _fmt_age(time.time() - pid_file.stat().st_mtime)
    except OSError:
        uptime = "unknown"
    report.ok(f"PID alive: {pid} (uptime {uptime})")


POLL_STALE_S = 300  # getUpdates returns every ~10 s when polling works
CONFLICTS_PER_HOUR_BAD = 5
_CONFLICT_LINE_RE = re.compile(
    r"^\[([^\]]+)\] \[bot\] 409 Conflict from getUpdates", re.MULTILINE
)


def _doctor_check_polling(report: DoctorReport, base: Path) -> None:
    """A live pid and socket say nothing about whether the bot hears Telegram."""
    report.section("POLLING")
    stamp = base / "poll.ok"
    try:
        age = time.time() - stamp.stat().st_mtime
    except FileNotFoundError:
        report.warn(
            f"{stamp} missing: the running bot predates it, so polling is "
            "unchecked. Restart telegram_bot.py to get this check"
        )
    else:
        summary = f"last successful getUpdates {_fmt_age(age)} ago"
        if age > POLL_STALE_S:
            report.fail(f"{summary} — the bot is not hearing Telegram; restart it")
        else:
            report.ok(summary)

    try:
        log_text = (base / "server.log").read_text(errors="replace")
    except OSError:
        return
    cutoff = time.time() - 3600
    stamps = [parse_iso_ts(m) for m in _CONFLICT_LINE_RE.findall(log_text)]
    recent = sum(1 for ts in stamps if ts is not None and ts >= cutoff)
    if recent >= CONFLICTS_PER_HOUR_BAD:
        report.fail(
            f"{recent} 409 Conflicts in the last hour — another program is polling "
            "with this bot's token and may be taking messages (see SKILL.md, 409)"
        )
    elif recent:
        report.warn(f"{recent} 409 Conflict(s) in the last hour")


def _doctor_check_socket(report: DoctorReport, base: Path) -> None:
    report.section("UNIX SOCKET")
    sock_path = base / "bot.sock"
    if not sock_path.exists():
        report.fail(f"bot.sock missing at {sock_path}")
        return
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2.0)
    try:
        s.connect(str(sock_path))
    except (OSError, socket.timeout) as e:
        report.fail(f"bot.sock at {sock_path} not accepting connections: {e}")
        return
    finally:
        try:
            s.close()
        except OSError:
            pass
    report.ok(f"bot.sock: {sock_path} accepting connections")


def _doctor_check_inbound_db(report: DoctorReport, base: Path) -> None:
    report.section("INBOUND.DB")
    db_path = base / "inbound.db"
    if not db_path.exists():
        report.fail(f"inbound.db missing at {db_path}")
        return
    try:
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA busy_timeout=2000")
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM inbound")
        total = int(cur.fetchone()[0])
        cur.execute(
            "SELECT COUNT(*) FROM inbound WHERE delivered = 0 AND gate_action = 'allow'"
        )
        undelivered = int(cur.fetchone()[0])
        cur.execute("SELECT MAX(ts) FROM inbound")
        row = cur.fetchone()
        last_ts = row[0] if row else None
        conn.close()
    except sqlite3.Error as e:
        report.fail(f"inbound.db query failed: {e}")
        return

    last_write_age = "never"
    last_write_secs: float | None = None
    if last_ts:
        # ts is ISO-8601 UTC (see telegram_bot.py). Be tolerant of fractional seconds.
        parsed: float | None = None
        for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
            try:
                import datetime as _dt

                parsed = (
                    _dt.datetime.strptime(last_ts, fmt)
                    .replace(tzinfo=_dt.timezone.utc)
                    .timestamp()
                )
                break
            except ValueError:
                continue
        if parsed is None:
            try:
                import datetime as _dt

                parsed = _dt.datetime.fromisoformat(
                    last_ts.replace("Z", "+00:00")
                ).timestamp()
            except ValueError:
                parsed = None
        if parsed is not None:
            last_write_secs = time.time() - parsed
            last_write_age = f"{_fmt_age(last_write_secs)} ago"

    summary = (
        f"total messages: {total:,} / undelivered: {undelivered} / "
        f"last write: {last_write_age}"
    )

    if undelivered > 100:
        report.fail(
            f"{summary} — backlog >100 means server.ts isn't draining the queue"
        )
    elif undelivered > 10:
        report.warn(f"{summary} — backlog >10 rows, server.ts may be slow")
    elif last_write_secs is not None and last_write_secs > 3600:
        report.warn(f"{summary} — no writes in >1h (bot may be idle or stuck)")
    else:
        report.ok(summary)


def _find_telegram_bridge_pids() -> list[int] | str:
    """pgrep for bun server.ts processes and filter to the Telegram plugin's.

    Filters by /proc/<pid>/cwd containing TELEGRAM_PLUGIN_MARKER — other bun
    server.ts processes (unrelated projects) don't count. Returns the pid
    list on success, or an error string when pgrep itself failed. Shared by
    the SERVER.TS and DELIVERY doctor checks so both agree on what counts
    as a bridge.
    """
    unsupported = process_introspection_error()
    if unsupported:
        return unsupported
    try:
        r = subprocess.run(
            ["pgrep", "-f", "bun.*server.ts"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        return f"pgrep failed: {e}"
    candidate_pids = [int(p) for p in r.stdout.strip().split() if p.isdigit()]
    return [
        pid
        for pid in candidate_pids
        if TELEGRAM_PLUGIN_MARKER in (_proc_cwd(str(pid)) or "")
    ]


def _doctor_check_server_ts(report: DoctorReport) -> None:
    report.section("SERVER.TS")
    unsupported = process_introspection_error()
    if unsupported:
        # warn, not a silent note: a blind doctor must not read as healthy.
        report.warn(unsupported)
        return
    pids_or_err = _find_telegram_bridge_pids()
    if isinstance(pids_or_err, str):
        report.fail(pids_or_err)
        return
    tg_pids = pids_or_err

    our_claude = _find_owning_claude(os.getpid())
    bridges = classify_bridges(tg_pids, our_claude)

    ours = [b for b in bridges if b["classification"] == "ours"]
    others = [b for b in bridges if b["classification"] == "other-session"]
    orphans = [b for b in bridges if b["classification"] == "orphaned"]

    if our_claude is None:
        # Running outside a Claude session (cron, shell, CI). We can't do
        # session-scoped ownership — fall back to a looser status line.
        if not tg_pids:
            report.warn("no telegram server.ts process (OK if no Claude is running)")
        else:
            pids_str = ", ".join(str(p) for p in tg_pids)
            report.note(
                f"{len(tg_pids)} telegram bridge(s) running ({pids_str}) — "
                "doctor not inside a Claude session, skipping ownership check"
            )
        if orphans:
            pids_str = ", ".join(str(b["pid"]) for b in orphans)
            report.warn(
                f"{len(orphans)} orphaned bridge(s): {pids_str} — owning Claude is gone"
            )
        return

    if len(ours) == 0:
        report.fail(
            f"no bridge owned by this Claude session (pid={our_claude}) — "
            "MCP tools may be disconnected; /reload-plugins to respawn"
        )
    elif len(ours) == 1:
        report.ok(
            f"1 bridge for this session: pid={ours[0]['pid']} (claude={our_claude})"
        )
    else:
        pids_str = ", ".join(str(b["pid"]) for b in ours)
        report.fail(
            f"{len(ours)} bridges owned by this Claude session ({pids_str}) — "
            "true zombie, kill the extras"
        )

    if others:
        summary = ", ".join(f"{b['pid']}→claude:{b['owning_claude']}" for b in others)
        report.note(
            f"{len(others)} bridge(s) in other Claude sessions: {summary} — ignored"
        )

    if orphans:
        pids_str = ", ".join(str(b["pid"]) for b in orphans)
        report.warn(
            f"{len(orphans)} orphaned bridge(s): {pids_str} — "
            "owning Claude is dead, safe to kill"
        )


def _doctor_check_channel_gate(
    report: DoctorReport,
    *,
    find_bridges: Callable[[], list[int] | str] = _find_telegram_bridge_pids,
    find_plugin: Callable[[], tuple[Path, str | None] | None] | None = None,
    classify: Callable[[list[int]], list[dict]] = classify_bridge_gating,
) -> None:
    """Report the channel gate: deployed? and is every live bridge gated?

    Two independent facts, because they fail independently. The plugin cache
    can be reverted by a plugin auto-update (vanilla server.ts has no gate)
    while every current bridge is still fine; and a bridge started before the
    gate was deployed keeps racing for inbound rows long after the cache is
    correct.

    Discovery inputs are injected for tests.
    """
    report.section("CHANNEL GATE")
    if find_plugin is None:
        find_plugin = _find_plugin_server_ts

    plugin_info = find_plugin()
    if plugin_info is None:
        report.warn(
            "no plugin-cache server.ts found — cannot confirm the gate is deployed"
        )
    else:
        plugin_path = plugin_info[0]
        try:
            deployed = Path(plugin_path).read_text(errors="replace")
        except OSError as e:
            report.warn(f"could not read {plugin_path}: {e}")
        else:
            if CHANNEL_GATE_SENTINEL in deployed:
                report.ok(
                    f"gate deployed — {plugin_path} refuses to start outside a "
                    "--channels telegram session"
                )
            else:
                source = _source_server_ts()
                redeploy = (
                    f"cp {source} {plugin_path}"
                    if source
                    else "cp <canonical server.ts> <that path> (no source dir "
                    "resolved — set TELEGRAM_SOURCE_DIR)"
                )
                report.fail(
                    f"gate MISSING from {plugin_path} — every claude on this box "
                    "spawns a bridge that races for Igor's inbound rows. Redeploy: "
                    f"{redeploy}"
                )

    if os.environ.get("TELEGRAM_BRIDGE_FORCE"):
        report.note(
            "TELEGRAM_BRIDGE_FORCE is set in this environment — a bridge started "
            "from here bypasses the gate"
        )

    pids_or_err = find_bridges()
    if isinstance(pids_or_err, str):
        report.warn(f"cannot enumerate bridges: {pids_or_err}")
        return
    if not pids_or_err:
        report.note("no telegram bridge running — nothing to gate")
        return

    rows = classify(pids_or_err)
    ungated = [r for r in rows if r["gated"] is False]
    unknown = [r for r in rows if r["gated"] is None]
    gated = [r for r in rows if r["gated"] is True]

    for r in ungated:
        report.fail(
            f"ungated bridge pid={r['pid']} (claude={r['owning_claude']}) — that "
            "session never asked for --channels telegram yet competes for inbound "
            f"rows; kill -TERM {r['pid']}"
        )
    for r in unknown:
        report.warn(
            f"bridge pid={r['pid']} — owning claude {r['owning_claude']} unreadable, "
            "gating unknown"
        )
    if gated and not ungated and not unknown:
        report.ok(
            f"{len(gated)} bridge(s) running, all owned by --channels telegram sessions"
        )
    elif gated:
        report.note(f"{len(gated)} bridge(s) correctly gated")


# DELIVERY check knobs: how many recently-delivered rows to attribute, and how
# fresh a foreign-delivered row must be to count as red (older ones are noted
# as stale — a prior session may have legitimately handled them).
DELIVERY_SAMPLE_ROWS = 10
DELIVERY_RECENT_WINDOW_S = 3600.0


def _bridge_session_ids(pids: set[int]) -> set[str]:
    """Read CLAUDE_CODE_SESSION_ID from /proc/<pid>/environ for each bridge pid.

    A bridge that stamped delivered_to with its session id can only be
    matched back to OUR session by reading the same env var out of the live
    process. Unreadable /proc entries (process gone, permissions) are
    silently skipped — the pid-based fallback still covers those bridges.
    """
    ids: set[str] = set()
    for pid in pids:
        try:
            data = Path(f"/proc/{pid}/environ").read_bytes()
        except (OSError, ValueError):
            continue
        for chunk in data.split(b"\x00"):
            if chunk.startswith(b"CLAUDE_CODE_SESSION_ID="):
                ids.add(chunk.split(b"=", 1)[1].decode("utf-8", "replace"))
                break
    return ids


def _doctor_check_delivery(
    report: DoctorReport,
    base: Path,
    *,
    find_bridge_pids: Callable[[], list[int] | str] = _find_telegram_bridge_pids,
    find_owning_claude: OwnerFinder = _find_owning_claude,
    bridge_session_ids: Callable[[set[int]], set[str]] = _bridge_session_ids,
    stat_reader: StatReader = _read_proc_stat,
    is_alive: Callable[[int], bool] = _pid_alive,
    now: float | None = None,
) -> None:
    """DELIVERY — detect the multi-bridge race that silently loses messages.

    The checks above validate ONE chain's plumbing; they stay green while N
    bun bridges (one per Claude session — igor-city deployments, stale
    sessions) race to claim rows from the same inbound.db and a message
    lands in a session the operator isn't watching. 2026-07-22: rows
    5884/5888 were marked delivered=1 by a foreign bridge, never reached
    the primary Larry session, and the doctor stayed green. This section
    makes that failure visible:

      * >1 telegram bridge polling the same inbound.db → FAIL (the race
        itself silently loses messages — red, not a warning)
      * recent rows whose delivered_to is another session's bridge → FAIL
      * pre-migration DBs without delivered_to → note + skip, never crash

    Discovery/env/clock inputs are injected for tests.
    """
    report.section("DELIVERY")
    if now is None:
        now = time.time()

    pids_or_err = find_bridge_pids()
    if isinstance(pids_or_err, str):
        report.warn(f"{pids_or_err} — DELIVERY check skipped")
        return
    tg_pids = pids_or_err

    if len(tg_pids) > 1:
        pids_str = ", ".join(str(p) for p in sorted(tg_pids))
        # fail, not warn: every extra bridge can claim rows meant for this
        # session with zero signal — that IS the silent-loss incident, not a
        # precursor to it.
        report.fail(
            f"delivery race: {len(tg_pids)} competing bridges polling "
            f"inbound.db (pids {pids_str}) — any of them can claim new rows"
        )
    elif len(tg_pids) == 1:
        report.ok(f"single bridge polling inbound.db (pid {tg_pids[0]})")
    else:
        report.note("no telegram bridges running — nothing polling inbound.db")

    db_path = base / "inbound.db"
    if not db_path.exists():
        # INBOUND.DB section already fails on a missing DB — don't double-fail.
        report.note("inbound.db missing — delivery attribution skipped")
        return
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
        try:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(inbound)")}
            if "delivered_to" not in cols:
                report.note(
                    "delivered_to column not present (pre-migration DB) — "
                    "attribution skipped; restart telegram_bot.py to migrate"
                )
                return
            rows = [
                {"id": r[0], "ts": r[1], "delivered_to": r[2]}
                for r in conn.execute(
                    "SELECT id, ts, delivered_to FROM inbound"
                    " WHERE delivered = 1 AND gate_action = 'allow'"
                    " ORDER BY id DESC LIMIT ?",
                    (DELIVERY_SAMPLE_ROWS,),
                )
            ]
        finally:
            conn.close()
    except sqlite3.Error as e:
        report.warn(f"delivered_to query failed: {e} — attribution skipped")
        return

    if not rows:
        report.note("no delivered rows yet — nothing to attribute")
        return

    our_claude = find_owning_claude(os.getpid())
    if our_claude is None:
        report.note(
            "doctor not inside a Claude session — foreign-delivery check skipped"
        )
        return

    bridges = classify_bridges(
        tg_pids, our_claude, stat_reader=stat_reader, is_alive=is_alive
    )
    our_pids = {b["pid"] for b in bridges if b["classification"] == "ours"}
    our_identities = set(bridge_session_ids(our_pids))
    env_session = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if env_session:
        our_identities.add(env_session)

    result = classify_delivered_rows(
        rows, our_identities, our_pids, now, DELIVERY_RECENT_WINDOW_S
    )
    foreign_recent = result["foreign_recent"]
    if foreign_recent:
        detail = ", ".join(f"row {r['id']}→{r['delivered_to']}" for r in foreign_recent)
        report.fail(
            f"recent inbound delivered to foreign session(s): {detail} — "
            "messages are landing in a session you aren't watching"
        )
    else:
        report.ok(
            f"last {len(rows)} delivered rows: {len(result['ours'])} this "
            f"session, {len(result['unattributed'])} unattributed, "
            f"{len(result['foreign_stale'])} foreign >1h old"
        )


def _doctor_check_session_subscription(
    report: DoctorReport,
    *,
    find_owning_claude: OwnerFinder = _find_owning_claude,
    read_cmdline: CmdlineReader = _read_proc_cmdline,
) -> None:
    """Fail if this Claude session wasn't launched with --channels telegram.

    Without `--channels plugin:telegram@claude-plugins-official`, the MCP
    bridge can still send messages (plain tool call) but inbound Telegram
    messages never surface as `<channel source="telegram">` blocks — the
    harness drops the notifications. This check catches the silent-
    receive-path failure that is otherwise only detectable by sending a
    test message and watching it vanish.

    fail, not warn (escalated after 2026-07-22): the primary session had
    been resumed without --channels, so inbound could never surface there —
    and the doctor printed exactly this condition as a ⚠️ while still
    exiting 0/green. A session that cannot receive inbound is a broken
    chain, not a degraded one. Send-only sessions that intentionally skip
    --channels can ignore this specific red, but the doctor's job is to
    make the operator decide, not to stay silent.

    Discovery inputs are injected for tests.
    """
    report.section("SESSION")
    unsupported = process_introspection_error()
    if unsupported:
        report.warn(f"{unsupported} — subscription check skipped")
        return
    our_claude = find_owning_claude(os.getpid())
    if our_claude is None:
        report.note(
            "doctor not running inside a Claude session — subscription check skipped"
        )
        return
    argv = read_cmdline(our_claude)
    if argv is None:
        report.warn(
            f"could not read argv of claude pid={our_claude} — "
            "subscription check skipped"
        )
        return
    if session_subscribed_to_telegram(argv):
        report.ok(
            f"claude pid={our_claude} launched with --channels telegram; "
            "inbound messages will surface as channel blocks"
        )
    else:
        report.fail(
            f"claude pid={our_claude} launched WITHOUT --channels telegram — "
            "bridge can send but incoming messages won't surface. "
            "Relaunch with: claude ... "
            "--channels plugin:telegram@claude-plugins-official"
        )


def _find_plugin_server_ts() -> tuple[Path, str | None] | None:
    """Locate the newest plugin-cache server.ts and return (path, hash).

    Returns None if no cached server.ts is found. The hash may itself be
    None if the file exists but can't be read (permissions, race with
    plugin update, etc.) — callers should handle the (path, None) case.

    Shared between the deploy check and the `paths` inventory so both
    agree on which file is the canonical deploy target.
    """
    try:
        r = subprocess.run(
            [
                "find",
                str(Path.home() / ".claude" / "plugins" / "cache"),
                "-name",
                "server.ts",
                "-path",
                "*telegram*",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    plugin_hits = [Path(line) for line in r.stdout.strip().splitlines() if line]
    if not plugin_hits:
        return None
    # Prefer newest version dir — sort by mtime.
    plugin_hits.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    plugin = plugin_hits[0]
    return plugin, _file_hash(plugin)


def _doctor_check_deploy(report: DoctorReport) -> None:
    report.section("DEPLOY")
    plugin_info = _find_plugin_server_ts()
    src = _source_server_ts()
    if src is None:
        # No canonical source configured — we can still validate the plugin
        # cache exists, just not whether it's in sync with an upstream copy.
        if plugin_info is None:
            report.warn("no plugin-cache server.ts found (TELEGRAM_SOURCE_DIR unset)")
            return
        plugin_path, plugin_hash = plugin_info
        report.note(
            f"plugin cache: {plugin_hash} ({plugin_path}) — "
            "set TELEGRAM_SOURCE_DIR to enable drift check"
        )
        return
    if not src.exists():
        report.fail(f"source server.ts missing at {src}")
        return
    src_hash = _file_hash(src)
    if plugin_info is None:
        report.warn(f"no plugin-cache server.ts found (src={src_hash})")
        return
    plugin_path, plugin_hash = plugin_info
    if src_hash and plugin_hash and src_hash == plugin_hash:
        report.ok(f"source == plugin: {src_hash} ({plugin_path})")
    else:
        report.warn(
            f"source/plugin drift: src={src_hash} plugin={plugin_hash} — "
            f"redeploy needed ({plugin_path})"
        )


def _doctor_check_token(report: DoctorReport) -> None:
    try:
        _read_bot_token()
    except (OSError, RuntimeError) as e:
        report.fail(str(e))
    else:
        report.ok("token: present")


def _doctor_check_alert_chat(report: DoctorReport) -> None:
    """Can `direct-send` reach anyone without an explicit --chat-id?

    The Recovery Protocol's mandatory first step is a bare
    `direct-send "..."`. Its only default destination is an authorized
    TELEGRAM_ALERT_CHAT_ID (see _default_chat_id) — with it unset the command
    exits 1 "no chat_id" at exactly the moment the operator needs it.
    """
    raw = os.environ.get("TELEGRAM_ALERT_CHAT_ID", "")
    if not raw:
        report.warn(
            "TELEGRAM_ALERT_CHAT_ID unset — `direct-send` without --chat-id will "
            'fail with "no chat_id". Export it (a private chat id listed in '
            "access.json allowFrom) in the environment that launches Claude and "
            "the watchdog, or always pass --chat-id"
        )
    elif _default_chat_id() is None:
        report.fail(
            "TELEGRAM_ALERT_CHAT_ID is set but rejected — it must be a positive "
            "(private-chat) id listed in access.json allowFrom with dmPolicy not "
            "disabled; `direct-send` without --chat-id will fail"
        )
    else:
        report.ok("TELEGRAM_ALERT_CHAT_ID: authorized direct-send default")


def _doctor_check_access(report: DoctorReport) -> None:
    access_file = _state_dir() / "access.json"
    if not access_file.exists():
        report.fail(f"access.json missing at {access_file}")
        return
    try:
        data = json.loads(access_file.read_text())
    except (json.JSONDecodeError, OSError) as e:
        report.fail(f"access.json parse failed: {e}")
        return
    if "dmPolicy" not in data or "allowFrom" not in data:
        report.fail("access.json missing dmPolicy/allowFrom keys")
        return
    allow = len(data.get("allowFrom", []) or [])
    groups = len(data.get("groups", {}) or {})
    pending = len(data.get("pending", {}) or {})
    report.ok(f"access.json: {allow} allowed, {groups} groups, {pending} pending")


def _doctor_check_hooks(report: DoctorReport, base: Path) -> None:
    report.section("HOOKS")
    settings_file = Path.home() / ".claude" / "settings.json"
    if not settings_file.exists():
        report.fail(f"settings.json missing at {settings_file}")
        return
    try:
        settings = json.loads(settings_file.read_text())
    except (json.JSONDecodeError, OSError) as e:
        report.fail(f"settings.json parse failed: {e}")
        return

    # Walk all hook command strings looking for log-telegram*.py references.
    hook_paths: list[tuple[str, str]] = []  # (basename, resolved_path)

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == "command" and isinstance(v, str) and "log-telegram" in v:
                    # Heuristic: last .py token in the command is the script path.
                    tokens = v.split()
                    for tok in tokens:
                        if tok.endswith(".py") and "log-telegram" in tok:
                            hook_paths.append((Path(tok).name, tok))
                            break
                else:
                    _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    _walk(settings.get("hooks", {}))

    if not hook_paths:
        report.warn("no log-telegram*.py hook entries found in settings.json")
    else:
        seen: set[str] = set()
        for name, path in hook_paths:
            if path in seen:
                continue
            seen.add(path)
            if Path(path).exists():
                report.ok(f"{name}: {path}")
            else:
                report.fail(f"{name}: {path} does not exist on disk")

    # telegram_log.db writable check.
    log_db = base / "telegram_log.db"
    if not log_db.exists():
        try:
            log_db.parent.mkdir(parents=True, exist_ok=True)
            log_db.touch()
        except OSError as e:
            report.fail(f"telegram_log.db: cannot create at {log_db}: {e}")
            return
    if os.access(log_db, os.W_OK):
        report.ok(f"telegram_log.db: writable ({log_db})")
    else:
        report.fail(f"telegram_log.db: {log_db} not writable")


def _doctor_check_logs(report: DoctorReport, base: Path) -> None:
    """Check log file state and surface the last few lines for context.

    Igor's debugging rule: when something breaks, you almost always want to
    see the actual log content, not just 'last write N ago'. The doctor
    shows the tail inline so you don't have to cat a second file.
    """
    report.section("LOGS")

    # server.log is the shared log stream — both telegram_bot.py (via
    # its Python log() helper) and server.ts (via its bun log() helper)
    # append to this file, tagged with [bot] or [mcp] respectively.
    log_file = base / "server.log"
    if not log_file.exists():
        report.warn(f"server.log missing at {log_file}")
    else:
        try:
            age = time.time() - log_file.stat().st_mtime
        except OSError as e:
            report.warn(f"server.log stat failed: {e}")
        else:
            if age < 600:
                report.ok(f"server.log: last write {_fmt_age(age)} ago ({log_file})")
            else:
                report.warn(
                    f"server.log: last write {_fmt_age(age)} ago (>10m — may be stale) ({log_file})"
                )
            # Tail the last 8 lines so the operator sees recent activity
            # without leaving the doctor.
            try:
                lines = log_file.read_text(errors="replace").splitlines()[-8:]
            except OSError as e:
                report.warn(f"server.log unreadable: {e}")
            else:
                report.note(f"server.log tail ({len(lines)} lines):")
                for line in lines:
                    report.note(f"    {line}")

    # Known auxiliary log locations. Show them even when present-but-stale
    # so the operator knows where to look by hand.
    aux_logs = [
        ("startup.log", base / "startup.log"),
        (
            "legacy server.log",
            Path.home() / ".claude" / "channels" / "telegram" / "server.log",
        ),
        ("watchdog reload log", Path("/tmp/watchdog_reload.log")),
    ]
    for label, p in aux_logs:
        if p.exists():
            try:
                age = time.time() - p.stat().st_mtime
            except OSError:
                report.note(f"{label}: exists at {p}")
            else:
                report.note(f"{label}: {_fmt_age(age)} ago — {p}")


def run_doctor() -> int:
    """Run all doctor checks and print a report. Returns exit code."""
    base = _base_dir()
    report = DoctorReport()
    _doctor_check_bot_pid(report, base)
    _doctor_check_polling(report, base)
    _doctor_check_socket(report, base)
    _doctor_check_inbound_db(report, base)
    _doctor_check_server_ts(report)
    _doctor_check_channel_gate(report)
    _doctor_check_delivery(report, base)
    _doctor_check_session_subscription(report)
    _doctor_check_deploy(report)
    report.section("CONFIG")
    _doctor_check_token(report)
    _doctor_check_access(report)
    _doctor_check_alert_chat(report)
    _doctor_check_hooks(report, base)
    _doctor_check_logs(report, base)
    print(report.render())
    return 1 if report.failures > 0 else 0


def run_paths() -> int:
    """Print every file the two-process Telegram chain cares about.

    This used to live as a table in the /telegram-debug skill — it kept
    rotting as paths moved (e.g. the STATE_DIR→BASE_DIR migration in
    2026-04 made the old table actively wrong). Putting it in code means
    the single source of truth is the constants at the top of this file
    and the `paths` subcommand output is always correct.

    Skill author's rule: if a diagnostic is "here's a list of files and
    whether they exist," it goes here, not in prose.
    """
    base = _base_dir()
    plugin_info = _find_plugin_server_ts()
    plugin_path = plugin_info[0] if plugin_info else None
    source_dir = _source_dir()

    groups: list[tuple[str, list[tuple[str, Path]]]] = [
        (
            "Runtime state (base = LARRY_TELEGRAM_DIR)",
            [
                ("bot.pid", base / "bot.pid"),
                ("bot.sock", base / "bot.sock"),
                ("inbound.db", base / "inbound.db"),
                ("telegram_log.db", base / "telegram_log.db"),
                ("server.log", base / "server.log"),
                ("startup.log", base / "startup.log"),
                ("attachments/", base / "attachments"),
            ],
        ),
        (
            "Credential store (plugin-managed)",
            [
                (
                    ".env (BOT_TOKEN)",
                    _state_dir() / ".env",
                ),
                (
                    "access.json",
                    _state_dir() / "access.json",
                ),
                (
                    "approved/",
                    _state_dir() / "approved",
                ),
            ],
        ),
        *(
            [
                (
                    "Source tree (TELEGRAM_SOURCE_DIR)",
                    [
                        ("telegram_bot.py", source_dir / "telegram_bot.py"),
                        ("server.ts", source_dir / "server.ts"),
                        ("hooks/", source_dir / "hooks"),
                    ],
                )
            ]
            if source_dir
            else []
        ),
        (
            "Plugin cache (deploy target)",
            [
                (
                    "server.ts (deployed)",
                    plugin_path if plugin_path else Path("/nonexistent"),
                ),
            ],
        ),
        (
            "Legacy / transition (should be empty post-migration)",
            [
                (
                    "~/.claude/channels/telegram/server.log",
                    Path.home() / ".claude" / "channels" / "telegram" / "server.log",
                ),
                (
                    "~/.claude/channels/telegram/bot.pid",
                    Path.home() / ".claude" / "channels" / "telegram" / "bot.pid",
                ),
                (
                    "~/.claude/channels/telegram/inbound.jsonl",
                    Path.home() / ".claude" / "channels" / "telegram" / "inbound.jsonl",
                ),
                (
                    "~/.claude/telegram_log.db",
                    Path.home() / ".claude" / "telegram_log.db",
                ),
            ],
        ),
    ]

    print("=== Telegram chain file map ===\n")
    for heading, items in groups:
        print(f"{heading}:")
        for label, path in items:
            if path == Path("/nonexistent"):
                print(f"  ? {label:<40s} (plugin cache not found)")
                continue
            if path.exists():
                mark = OK
                try:
                    size = path.stat().st_size
                    extra = f" ({size}B)" if path.is_file() and size < 1024 else ""
                except OSError:
                    extra = ""
                print(f"  {mark} {label:<40s} {path}{extra}")
            else:
                print(f"  {BAD} {label:<40s} {path}  (missing)")
        print()
    return 0


def parse_env_token(data: str) -> str | None:
    """Extract TELEGRAM_BOT_TOKEN from .env-style text.

    Handles `export ` prefix, surrounding quotes, inline `# comments` on
    unquoted values, and leading whitespace. Returns None if no match.
    Pure — no filesystem access, so it can be unit-tested directly.
    """
    for line in data.splitlines():
        stripped = line.strip()
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].lstrip()
        if not stripped.startswith("TELEGRAM_BOT_TOKEN="):
            continue
        value = stripped.split("=", 1)[1].strip()
        if (value.startswith('"') and value.endswith('"')) or (
            value.startswith("'") and value.endswith("'")
        ):
            # Quoted: take the content as-is (no comment stripping).
            return value[1:-1]
        # Unquoted: a `#` starts an inline comment.
        if "#" in value:
            value = value.split("#", 1)[0].rstrip()
        return value or None
    return None


def _read_bot_token(token_file: Path | None = None) -> str:
    """Read TELEGRAM_BOT_TOKEN from ~/.claude/channels/telegram/.env.

    `token_file` is injected for tests; defaults to the canonical path.
    """
    if token_file is None and os.environ.get("TELEGRAM_BOT_TOKEN"):
        return os.environ["TELEGRAM_BOT_TOKEN"]
    if token_file is None:
        token_file = _state_dir() / ".env"
    if not token_file.exists():
        raise RuntimeError(f"token file missing: {token_file}")
    token = parse_env_token(token_file.read_text())
    if not token:
        raise RuntimeError(f"TELEGRAM_BOT_TOKEN= not found in {token_file}")
    return token


def _default_chat_id() -> str | None:
    """Require an explicit, currently authorized private alert destination."""
    chat_id = os.environ.get("TELEGRAM_ALERT_CHAT_ID", "")
    try:
        access = json.loads((_state_dir() / "access.json").read_text())
        if (
            chat_id.isdecimal()
            and int(chat_id) > 0
            and access.get("dmPolicy") != "disabled"
            and chat_id in access.get("allowFrom", [])
        ):
            return chat_id
    except (OSError, ValueError, TypeError):
        pass
    return None


TELEGRAM_API_BASE = "https://api.telegram.org"
DIRECT_SEND_TAG = "[direct-send]"


def build_direct_request(
    token: str,
    chat_id: str,
    text: str,
) -> tuple[str, bytes]:
    """Build the (url, body) for a Bot API sendMessage request.

    Pure — no network, no token leak risk in tests. Auto-prefixes the
    `[direct-send]` tag so the operator can see on their phone that MCP
    was down when the message landed.
    """
    import urllib.parse

    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    tagged = f"{DIRECT_SEND_TAG} {text}"
    body = urllib.parse.urlencode({"chat_id": str(chat_id), "text": tagged}).encode()
    return url, body


def _redact(s: str, token: str) -> str:
    """Replace every occurrence of `token` in `s` with `<redacted>`.

    Defense in depth — CPython's urllib error strings currently don't
    embed the URL, but that's not a contract. Scrub before printing to
    stderr so the token can never appear in operator bug reports.
    """
    if token and token in s:
        return s.replace(token, "<redacted>")
    return s


def send_direct(text: str, chat_id: str | None = None) -> int:
    """Emergency direct-send: POST to Telegram Bot API, bypassing MCP entirely.

    Use when server.ts (the MCP bridge) might be down — depends only on the bot
    token and Telegram's HTTPS endpoint, nothing on the local two-process chain.
    """
    import urllib.request

    try:
        token = _read_bot_token()
    except RuntimeError as e:
        print(f"direct send failed: {e}", file=sys.stderr)
        return 1

    if chat_id is None:
        chat_id = _default_chat_id()
    if not chat_id:
        print(
            "direct send failed: no chat_id (pass --chat-id or configure an authorized TELEGRAM_ALERT_CHAT_ID)",
            file=sys.stderr,
        )
        return 1

    url, data = build_direct_request(token, chat_id, text)
    try:
        with urllib.request.urlopen(url, data=data, timeout=10) as resp:
            body = resp.read().decode()
            if resp.status != 200:
                print(
                    f"direct send HTTP {resp.status}: {_redact(body, token)}",
                    file=sys.stderr,
                )
                return 1
    except Exception as e:
        print(f"direct send failed: {_redact(str(e), token)}", file=sys.stderr)
        return 1

    print(f"sent to chat_id={chat_id}")
    return 0


# Telegram's fixed reaction whitelist (Bot API setMessageReaction).
# Source: https://core.telegram.org/bots/api#reactiontypeemoji — free-tier bots
# may only set reactions drawn from this set. Non-whitelisted emoji return
# HTTP 400 "REACTION_INVALID". Mirrors server.ts's `react` tool, which today
# delegates validation to Telegram; we validate client-side so the CLI can
# fail loudly without a network round-trip.
REACTION_WHITELIST: frozenset[str] = frozenset(
    {
        "\U0001f44d",  # 👍
        "\U0001f44e",  # 👎
        "\u2764",  # ❤
        "\U0001f525",  # 🔥
        "\U0001f970",  # 🥰
        "\U0001f44f",  # 👏
        "\U0001f60a",  # 😊
        "\U0001f601",  # 😁
        "\U0001f914",  # 🤔
        "\U0001f92f",  # 🤯
        "\U0001f631",  # 😱
        "\U0001f92c",  # 🤬
        "\U0001f622",  # 😢
        "\U0001f389",  # 🎉
        "\U0001f929",  # 🤩
        "\U0001f92e",  # 🤮
        "\U0001f4a9",  # 💩
        "\U0001f64f",  # 🙏
        "\U0001f44c",  # 👌
        "\U0001f54a",  # 🕊
        "\U0001f921",  # 🤡
        "\U0001f971",  # 🥱
        "\U0001f974",  # 🥴
        "\U0001f60d",  # 😍
        "\U0001f433",  # 🐳
        "\u2764\u200d\U0001f525",  # ❤‍🔥
        "\U0001f31a",  # 🌚
        "\U0001f32d",  # 🌭
        "\U0001f4af",  # 💯
        "\U0001f923",  # 🤣
        "\u26a1",  # ⚡
        "\U0001f34c",  # 🍌
        "\U0001f3c6",  # 🏆
        "\U0001f494",  # 💔
        "\U0001f928",  # 🤨
        "\U0001f610",  # 😐
        "\U0001f353",  # 🍓
        "\U0001f37e",  # 🍾
        "\U0001f48b",  # 💋
        "\U0001f595",  # 🖕
        "\U0001f608",  # 😈
        "\U0001f634",  # 😴
        "\U0001f62d",  # 😭
        "\U0001f913",  # 🤓
        "\U0001f47b",  # 👻
        "\U0001f468\u200d\U0001f4bb",  # 👨‍💻
        "\U0001f440",  # 👀
        "\U0001f383",  # 🎃
        "\U0001f648",  # 🙈
        "\U0001f607",  # 😇
        "\U0001f628",  # 😨
        "\U0001f91d",  # 🤝
        "\u270d",  # ✍
        "\U0001f917",  # 🤗
        "\U0001fae1",  # 🫡
        "\U0001f385",  # 🎅
        "\U0001f384",  # 🎄
        "\u2603",  # ☃
        "\U0001f485",  # 💅
        "\U0001f92a",  # 🤪
        "\U0001f5ff",  # 🗿
        "\U0001f36f",  # 🍯
        "\U0001f483",  # 💃
        "\U0001f62e\u200d\U0001f4a8",  # 😮‍💨
        "\U0001f64a",  # 🙊
        "\U0001f60e",  # 😎
        "\U0001f47e",  # 👾
        "\U0001f5d1",  # 🗑  (used by larry-bead cancel)
    }
)


def build_reply_request(
    token: str,
    chat_id: str,
    text: str,
    reply_to_message_id: int,
) -> tuple[str, bytes]:
    """Build (url, body) for a threaded sendMessage via Bot API.

    Pure — no network, no token leak. Unlike build_direct_request(), this
    does NOT auto-tag with [direct-send]: replies route through the normal
    conversation and should read as ordinary bot messages.
    """
    import urllib.parse

    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    body = urllib.parse.urlencode(
        {
            "chat_id": str(chat_id),
            "text": text,
            "reply_to_message_id": str(int(reply_to_message_id)),
        }
    ).encode()
    return url, body


def build_react_request(
    token: str,
    chat_id: str,
    message_id: int,
    emoji: str,
) -> tuple[str, bytes]:
    """Build (url, body) for a setMessageReaction call.

    Telegram's setMessageReaction takes `reaction` as a JSON array — we
    urlencode the single-element JSON array inline.
    """
    import urllib.parse

    url = f"{TELEGRAM_API_BASE}/bot{token}/setMessageReaction"
    reaction_json = json.dumps([{"type": "emoji", "emoji": emoji}])
    body = urllib.parse.urlencode(
        {
            "chat_id": str(chat_id),
            "message_id": str(int(message_id)),
            "reaction": reaction_json,
        }
    ).encode()
    return url, body


def parse_sent_message_id(response_body: str) -> int | None:
    """Extract `result.message_id` from a Telegram sendMessage JSON response.

    Returns None on malformed input — caller decides whether that's fatal.
    """
    try:
        payload = json.loads(response_body)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    result = payload.get("result")
    if not isinstance(result, dict):
        return None
    mid = result.get("message_id")
    try:
        return int(mid)
    except (TypeError, ValueError):
        return None


def send_reply(text: str, chat_id: str, reply_to: int) -> int:
    """Post a threaded reply via Bot API. Prints new message_id on success.

    Unlike send_direct(), both chat_id and reply_to are REQUIRED — this is
    an explicit-threading operation, not an emergency broadcast.
    """
    import urllib.request

    try:
        token = _read_bot_token()
    except RuntimeError as e:
        print(f"send-reply failed: {e}", file=sys.stderr)
        return 1

    if not chat_id:
        print("send-reply failed: --chat-id is required", file=sys.stderr)
        return 1

    url, data = build_reply_request(token, chat_id, text, reply_to)
    try:
        with urllib.request.urlopen(url, data=data, timeout=10) as resp:
            body = resp.read().decode()
            if resp.status != 200:
                print(
                    f"send-reply HTTP {resp.status}: {_redact(body, token)}",
                    file=sys.stderr,
                )
                return 1
    except Exception as e:
        print(f"send-reply failed: {_redact(str(e), token)}", file=sys.stderr)
        return 1

    new_mid = parse_sent_message_id(body)
    if new_mid is None:
        # Telegram returned 200 but we couldn't parse the id. The message
        # likely landed; still, callers who pipe stdout into a pipeline
        # need to know the contract wasn't fully met.
        print(
            f"send-reply succeeded but could not parse message_id from response: {body[:200]}",
            file=sys.stderr,
        )
        return 1
    print(new_mid)
    return 0


def show_undelivered() -> int:
    """Print undelivered inbound rows from inbound.db as JSON.

    Used by emergency-comms-mode polling when the MCP bridge is dead —
    surfaces messages that telegram_bot.py captured but server.ts hasn't
    delivered to Claude. Does NOT mark rows delivered (the bridge handles
    that on reconnect; duplicates are harmless).

    Only gate-allowed rows are shown (gate_action = 'allow'), matching
    server.ts's selectUndelivered and the doctor's undelivered count.
    Dropped/unauthorized senders and pairing spam must never surface here —
    emergency mode has Claude reading raw rows, a prompt-injection surface.
    """
    base = Path(
        os.environ.get("LARRY_TELEGRAM_DIR", str(Path.home() / "larry-telegram"))
    )
    db_path = base / "inbound.db"
    if not db_path.exists():
        print(f"inbound.db not found at {db_path}", file=sys.stderr)
        return 1
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, ts, chat_id, message_id, user_id, username, message_type, text,"
        " attachment_kind, attachment_file_id, attachment_mime, attachment_name"
        " FROM inbound WHERE delivered = 0 AND gate_action = 'allow' ORDER BY id"
    ).fetchall()
    result = [dict(r) for r in rows]
    print(json.dumps(result, indent=2, default=str))
    conn.close()
    return 0


def set_reaction(emoji: str, chat_id: str, message_id: int) -> int:
    """Set a single-emoji reaction on a message via Bot API.

    Validates `emoji` against REACTION_WHITELIST before any network call so
    the operator gets a fast, obvious error on typos / non-whitelist picks
    instead of an opaque HTTP 400 from Telegram.
    """
    import urllib.request

    if emoji not in REACTION_WHITELIST:
        print(
            f"react failed: emoji {emoji!r} is not in Telegram's reaction whitelist",
            file=sys.stderr,
        )
        return 1

    try:
        token = _read_bot_token()
    except RuntimeError as e:
        print(f"react failed: {e}", file=sys.stderr)
        return 1

    if not chat_id:
        print("react failed: --chat-id is required", file=sys.stderr)
        return 1

    url, data = build_react_request(token, chat_id, message_id, emoji)
    try:
        with urllib.request.urlopen(url, data=data, timeout=10) as resp:
            body = resp.read().decode()
            if resp.status != 200:
                print(
                    f"react HTTP {resp.status}: {_redact(body, token)}",
                    file=sys.stderr,
                )
                return 1
    except Exception as e:
        print(f"react failed: {_redact(str(e), token)}", file=sys.stderr)
        return 1

    print(f"reacted {emoji} on chat_id={chat_id} message_id={message_id}")
    return 0


def _build_app() -> "typer.Typer":
    """Wire up the Typer app. Called only when executed as a script so
    tests and module-importers don't need `typer` on their PYTHONPATH."""
    import typer

    app = typer.Typer(
        add_completion=False,
        help="Telegram MCP diagnostic tool — gathers logs, system state, and runs the doctor.",
        no_args_is_help=False,
    )

    @app.callback(invoke_without_command=True)
    def root(
        ctx: typer.Context,
        json_out: bool = typer.Option(
            False, "--json", help="JSON output (pipe to jq)."
        ),
        tail: int = typer.Option(
            20, "--tail", help="Number of log lines/messages to show."
        ),
    ) -> None:
        """Run the full diagnostic report when no subcommand is given."""
        if ctx.invoked_subcommand is not None:
            return
        if not json_out:
            raise typer.Exit(run_doctor())
        diag = full_diagnostic(tail=tail)
        if json_out:
            print(json.dumps(diag, indent=2, default=str))
        else:
            print_report(diag)

    @app.command()
    def doctor() -> None:
        """Validate the two-process chain end-to-end (exit 1 on failure)."""
        raise typer.Exit(run_doctor())

    @app.command()
    def paths() -> None:
        """Print every file the two-process chain cares about, with existence check."""
        raise typer.Exit(run_paths())

    @app.command("direct-send")
    def direct_send(
        text: str = typer.Argument(
            ..., help=r"Message body; auto-prefixed with \[direct-send] in Telegram."
        ),
        chat_id: str | None = typer.Option(
            None,
            "--chat-id",
            help="Target chat_id. Defaults to authorized TELEGRAM_ALERT_CHAT_ID.",
        ),
    ) -> None:
        """EMERGENCY DIRECT-SEND via Telegram Bot API — bypasses MCP entirely.

        Use when server.ts is down and you still need to reach Igor.
        """
        raise typer.Exit(send_direct(text, chat_id=chat_id))

    @app.command("send-reply")
    def send_reply_cmd(
        text: str = typer.Argument(
            ..., help="Reply body (NOT auto-prefixed — threads as a normal bot reply)."
        ),
        reply_to: int = typer.Option(
            ..., "--reply-to", help="Message_id to thread under."
        ),
        chat_id: str = typer.Option(..., "--chat-id", help="Target chat_id."),
    ) -> None:
        """Post a threaded reply via Bot API. Prints the new message_id on success."""
        raise typer.Exit(send_reply(text, chat_id=chat_id, reply_to=reply_to))

    @app.command()
    def react(
        emoji: str = typer.Argument(
            ..., help="Emoji — must be in Telegram's reaction whitelist."
        ),
        message_id: int = typer.Option(
            ..., "--message-id", help="Message_id to react to."
        ),
        chat_id: str = typer.Option(..., "--chat-id", help="Target chat_id."),
    ) -> None:
        """Set a single-emoji reaction via Bot API setMessageReaction."""
        raise typer.Exit(set_reaction(emoji, chat_id=chat_id, message_id=message_id))

    @app.command()
    def undelivered() -> None:
        """Print undelivered inbound rows from inbound.db as JSON.

        Used by emergency-comms-mode polling when the MCP bridge is dead —
        surfaces messages that telegram_bot.py captured but server.ts hasn't
        delivered. Does NOT mark rows delivered (the bridge handles that on
        reconnect; duplicates are harmless). Only gate-allowed rows are
        shown — dropped/unauthorized senders and pairing spam never surface.
        """
        raise typer.Exit(show_undelivered())

    return app


if __name__ == "__main__":
    _build_app()()
