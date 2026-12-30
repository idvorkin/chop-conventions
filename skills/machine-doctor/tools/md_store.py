"""Persistence for machine-doctor: SQLite sample history + spike-dump files.

Owns all durable state. Every function takes its path/connection explicitly so
tests run against :memory: and tmp dirs, never the real state directory.
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from md_crash import Crash
from md_probe import ProcSample

DEFAULT_STATE_DIR = Path("~/.local/state/machine-doctor").expanduser()
# On a Mac that had crashed daily for weeks, macOS's oldest report was 8 days old.
# These rows are tiny, so they outlast the samples and macOS's own reports.
CRASH_KEEP_DAYS = 90
# "How often does this happen" takes months to answer.
EMERGENCY_KEEP_DAYS = 90

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sample (
    ts            INTEGER PRIMARY KEY,   -- unix seconds; PK so a clock step back fails loudly
    load1         REAL,
    idle_pct      INTEGER,
    mem_avail_kb  INTEGER,
    swap_used_kb  INTEGER,
    swap_out      INTEGER,               -- KB/s swapped out over the interval
    nproc         INTEGER,
    is_spike      INTEGER NOT NULL DEFAULT 0,
    thermal       INTEGER                -- macOS thermal pressure 0..4; NULL off-mac
);
CREATE TABLE IF NOT EXISTS emergency (
    started   INTEGER PRIMARY KEY,
    ended     INTEGER,
    answer_s  REAL,                      -- at the start; NULL: no answer
    heaviest  TEXT NOT NULL,
    noticed   INTEGER,                   -- when the person was told on this Mac
    sent      INTEGER                    -- when Infinitary's Inbox took the event
);
CREATE TABLE IF NOT EXISTS lowered (     -- programs given background priority
    ts        INTEGER NOT NULL,
    pid       INTEGER NOT NULL,
    name      TEXT NOT NULL,
    put_back  INTEGER,                   -- NULL: still lowered
    PRIMARY KEY (ts, pid)
);
CREATE TABLE IF NOT EXISTS proc_sample (
    ts        INTEGER NOT NULL,
    pid       INTEGER NOT NULL,
    ppid      INTEGER,
    comm      TEXT,
    cpu_pct   REAL,
    rss_kb    INTEGER,
    etime_s   INTEGER,
    PRIMARY KEY (ts, pid)
);
CREATE TABLE IF NOT EXISTS app_sample (
    ts        INTEGER NOT NULL,
    app       TEXT NOT NULL,
    mem_kb    INTEGER,                   -- summed footprint (macOS) / RSS (Linux)
    nprocs    INTEGER,
    PRIMARY KEY (ts, app)
);
CREATE TABLE IF NOT EXISTS crash (
    ts        REAL NOT NULL,             -- unix seconds, with macOS's fraction
    started   REAL NOT NULL,
    name      TEXT NOT NULL,
    path      TEXT NOT NULL,
    version   TEXT,
    reason    TEXT,
    origin    TEXT,                      -- md_crash.APP or TEST
    PRIMARY KEY (ts, started, name, path)
);
CREATE INDEX IF NOT EXISTS idx_app_peak  ON app_sample(app, mem_kb);
CREATE INDEX IF NOT EXISTS idx_proc_ts   ON proc_sample(ts);
CREATE INDEX IF NOT EXISTS idx_proc_comm ON proc_sample(comm);
"""


def connect(db_path: str | Path) -> sqlite3.Connection:
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(_SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(sample)")}
    # Columns added after the first release; old databases gain them in place.
    for col, typ in (("thermal", "INTEGER"), ("pressure", "TEXT")):
        if col in cols:
            continue
        try:
            conn.execute(f"ALTER TABLE sample ADD COLUMN {col} {typ}")
        except sqlite3.OperationalError as e:  # a concurrent connect() won the race
            if "duplicate column" not in str(e):
                raise
    return conn


def insert_sample(
    conn: sqlite3.Connection,
    ts: int,
    *,
    load1: float,
    idle_pct: int | None,
    mem_avail_kb: int,
    swap_used_kb: int,
    swap_out: int,
    nproc: int,
    is_spike: bool,
    procs: list[ProcSample],
    thermal: int | None = None,
    pressure: str | None = None,
    apps: Sequence[tuple[str, int, int]] = (),
) -> None:
    conn.execute(
        "INSERT INTO sample (ts, load1, idle_pct, mem_avail_kb, swap_used_kb, "
        "swap_out, nproc, is_spike, thermal, pressure) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            ts,
            load1,
            idle_pct,
            mem_avail_kb,
            swap_used_kb,
            swap_out,
            nproc,
            int(is_spike),
            thermal,
            pressure,
        ),
    )
    conn.executemany(
        "INSERT INTO app_sample VALUES (?,?,?,?)",
        [(ts, app, kb, n) for app, kb, n in apps],
    )
    conn.executemany(
        "INSERT INTO proc_sample VALUES (?,?,?,?,?,?,?)",
        [(ts, p.pid, p.ppid, p.comm, p.cpu_pct, p.rss_kb, p.etime_s) for p in procs],
    )
    conn.commit()


def prune(conn: sqlite3.Connection, now_ts: int, keep_days: int = 7) -> int:
    cutoff = now_ts - keep_days * 86400
    dropped = conn.execute("DELETE FROM sample WHERE ts < ?", (cutoff,)).rowcount
    old = (now_ts - EMERGENCY_KEEP_DAYS * 86400,)
    conn.execute("DELETE FROM emergency WHERE started < ?", old)
    conn.execute("DELETE FROM lowered WHERE ts < ?", old)
    conn.execute("DELETE FROM proc_sample WHERE ts < ?", (cutoff,))
    conn.execute("DELETE FROM app_sample WHERE ts < ?", (cutoff,))
    conn.execute("DELETE FROM crash WHERE ts < ?", (now_ts - CRASH_KEEP_DAYS * 86400,))
    conn.commit()
    return dropped


def insert_crashes(conn: sqlite3.Connection, crashes: Sequence[Crash]) -> list[Crash]:
    """The ones that were not stored yet; the same report can be offered again."""
    new = [
        c
        for c in crashes
        if conn.execute(
            "INSERT OR IGNORE INTO crash VALUES (?,?,?,?,?,?,?)",
            (c.ts, c.started, c.name, c.path, c.version, c.reason, c.origin),
        ).rowcount
    ]
    conn.commit()
    return new


def crashes_since(conn: sqlite3.Connection, since_ts: float) -> list[Crash]:
    rows = conn.execute(
        "SELECT ts, started, name, path, version, reason, origin FROM crash "
        "WHERE ts >= ? ORDER BY ts, started",
        (since_ts,),
    ).fetchall()
    return [Crash(*r) for r in rows]


@dataclass(frozen=True)
class AppRank:
    app: str
    peak_kb: int
    avg_kb: int
    peak_ts: int


def app_report(conn: sqlite3.Connection, since_ts: int, top: int = 10) -> list[AppRank]:
    """Apps ranked by peak memory over the window, with the average and when
    the peak was. The average is over samples that recorded apps (not older,
    pre-app_sample ones); an app absent from such a sample counts as 0."""
    n = (
        conn.execute(
            "SELECT COUNT(DISTINCT ts) FROM app_sample WHERE ts >= ?", (since_ts,)
        ).fetchone()[0]
        or 1
    )
    rows = conn.execute(
        """SELECT app, MAX(mem_kb), SUM(mem_kb),
                  (SELECT ts FROM app_sample b WHERE b.app = a.app AND b.ts >= ?
                   ORDER BY mem_kb DESC, ts LIMIT 1)
           FROM app_sample a WHERE ts >= ? AND app != '(everything else)'
           GROUP BY app ORDER BY MAX(mem_kb) DESC LIMIT ?""",
        (since_ts, since_ts, top),
    ).fetchall()
    return [AppRank(r[0], r[1], r[2] // n, r[3]) for r in rows]


def apps_at(conn: sqlite3.Connection, ts: int) -> list[tuple[str, int, int]]:
    return conn.execute(
        "SELECT app, mem_kb, nprocs FROM app_sample WHERE ts = ? "
        "ORDER BY app = '(everything else)', mem_kb DESC",
        (ts,),
    ).fetchall()


def dump_path_for(state_dir: Path, ts: int) -> Path:
    # Hyphens, not colons — colon filenames break on enough filesystems to matter.
    name = datetime.fromtimestamp(ts).strftime("%Y-%m-%dT%H-%M-%S") + ".txt"
    return Path(state_dir) / "spikes" / name


def write_spike_dump(state_dir: Path, ts: int, text: str) -> Path:
    path = dump_path_for(state_dir, ts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def prune_spike_dumps(state_dir: Path, keep: int = 50) -> int:
    d = Path(state_dir) / "spikes"
    if not d.is_dir():
        return 0
    dumps = sorted(d.glob("*.txt"))  # ISO names sort chronologically
    excess = dumps[:-keep] if keep > 0 else dumps
    for f in excess:
        f.unlink()
    return len(excess)


@dataclass(frozen=True)
class CommRank:
    comm: str
    cpu_sum: float  # sum of interval cpu_pct — proportional to CPU-seconds at a fixed interval
    peak_rss_kb: int
    samples: int
    first_ts: int
    last_ts: int


def report(
    conn: sqlite3.Connection,
    since_ts: int,
    top: int = 10,
    exclude: frozenset[str] = frozenset(),
) -> list[CommRank]:
    """Grouped by comm, not pid: build-style workloads split their load across
    hundreds of short-lived pids that no per-pid ranking would surface."""
    rows = conn.execute(
        """SELECT comm, COALESCE(SUM(cpu_pct), 0), COALESCE(MAX(rss_kb), 0),
                  COUNT(*), MIN(ts), MAX(ts)
           FROM proc_sample WHERE ts >= ?
           GROUP BY comm
           ORDER BY COALESCE(SUM(cpu_pct), 0) DESC, COALESCE(MAX(rss_kb), 0) DESC""",
        (since_ts,),
    ).fetchall()
    ranked = [CommRank(*r) for r in rows if r[0] not in exclude]
    return ranked[:top]


def sample_count(conn: sqlite3.Connection, since_ts: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM sample WHERE ts >= ?", (since_ts,)
    ).fetchone()[0]


def spike_count(conn: sqlite3.Connection, since_ts: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM sample WHERE ts >= ? AND is_spike = 1", (since_ts,)
    ).fetchone()[0]


@dataclass(frozen=True)
class SampleRow:
    ts: int
    load1: float
    idle_pct: int | None
    mem_avail_kb: int
    swap_used_kb: int
    swap_out: int
    nproc: int
    is_spike: bool
    thermal: int | None = None
    pressure: str | None = None


def nearest_sample(
    conn: sqlite3.Connection, ts: int, tolerance_s: int = 60
) -> SampleRow | None:
    """Nearest sample within tolerance, else None. The record-time interval is
    not stored, so the tolerance is fixed rather than interval-derived."""
    row = conn.execute(
        "SELECT ts, load1, idle_pct, mem_avail_kb, swap_used_kb, swap_out, nproc, is_spike, thermal, pressure "
        "FROM sample ORDER BY ABS(ts - ?) LIMIT 1",
        (ts,),
    ).fetchone()
    if row is None or abs(row[0] - ts) > tolerance_s:
        return None
    return SampleRow(*row[:7], bool(row[7]), row[8], row[9])


def procs_at(conn: sqlite3.Connection, ts: int) -> list[ProcSample]:
    rows = conn.execute(
        "SELECT pid, ppid, comm, cpu_pct, rss_kb, etime_s FROM proc_sample "
        "WHERE ts = ? ORDER BY COALESCE(cpu_pct, -1) DESC, rss_kb DESC",
        (ts,),
    ).fetchall()
    return [
        ProcSample(
            pid=r[0], ppid=r[1], comm=r[2], cpu_pct=r[3], rss_kb=r[4], etime_s=r[5]
        )
        for r in rows
    ]


@dataclass(frozen=True)
class Emergency:
    started: int
    ended: int | None
    answer_s: float | None  # None: Infinitary did not answer
    heaviest: str
    noticed: int | None
    sent: int | None


def start_emergency(
    conn: sqlite3.Connection, ts: int, answer_s: float | None, heaviest: str
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO emergency (started, answer_s, heaviest) VALUES (?,?,?)",
        (ts, answer_s, heaviest),
    )
    conn.commit()


def end_emergency(conn: sqlite3.Connection, ts: int) -> None:
    conn.execute("UPDATE emergency SET ended = ? WHERE ended IS NULL", (ts,))
    conn.commit()


def emergencies_since(conn: sqlite3.Connection, since_ts: int) -> list[Emergency]:
    rows = conn.execute(
        "SELECT started, ended, answer_s, heaviest, noticed, sent FROM emergency "
        "WHERE started >= ? ORDER BY started",
        (since_ts,),
    ).fetchall()
    return [Emergency(*r) for r in rows]


def mark_noticed(conn: sqlite3.Connection, started: int, ts: int) -> None:
    conn.execute("UPDATE emergency SET noticed = ? WHERE started = ?", (ts, started))
    conn.commit()


def mark_sent(conn: sqlite3.Connection, started: int, ts: int) -> None:
    conn.execute("UPDATE emergency SET sent = ? WHERE started = ?", (ts, started))
    conn.commit()


def insert_lowered(
    conn: sqlite3.Connection, ts: int, programs: list[tuple[int, str]]
) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO lowered (ts, pid, name) VALUES (?,?,?)",
        [(ts, pid, name) for pid, name in programs],
    )
    conn.commit()


def drop_lowered(conn: sqlite3.Connection, ts: int, pids: list[int]) -> None:
    conn.executemany(
        "DELETE FROM lowered WHERE ts = ? AND pid = ?", [(ts, pid) for pid in pids]
    )
    conn.commit()


def still_lowered(conn: sqlite3.Connection) -> tuple[set[int], int | None]:
    """(pids, when the first of them was lowered); (empty, None) when none is."""
    rows = conn.execute("SELECT pid, ts FROM lowered WHERE put_back IS NULL").fetchall()
    return {r[0] for r in rows}, min((r[1] for r in rows), default=None)


def mark_put_back(conn: sqlite3.Connection, ts: int) -> None:
    conn.execute("UPDATE lowered SET put_back = ? WHERE put_back IS NULL", (ts,))
    conn.commit()


def lowered_in(conn: sqlite3.Connection, e: Emergency) -> tuple[int, int]:
    """(programs lowered in this emergency, how many of those are still lowered)."""
    return conn.execute(
        "SELECT COUNT(*), COUNT(*) - COUNT(put_back) FROM lowered "
        "WHERE ts >= ? AND ts <= ?",
        (e.started, e.ended or e.started + 7 * 86400),
    ).fetchone()
