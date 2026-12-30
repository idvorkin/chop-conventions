"""Unit tests for md_store persistence. In-memory SQLite + tmp dirs only."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from collections.abc import Iterable, Sequence
from typing import TypedDict, Unpack

from md_crash import Crash
from md_probe import ProcSample
from md_store import (
    SampleRow,
    connect,
    crashes_since,
    dump_path_for,
    insert_crashes,
    insert_sample,
    app_report,
    apps_at,
    nearest_sample,
    procs_at,
    prune,
    prune_spike_dumps,
    report,
    sample_count,
    spike_count,
    write_spike_dump,
)


def _proc(
    pid: int, cpu: float | None = 0.0, rss: int = 0, comm: str = "x"
) -> ProcSample:
    return ProcSample(pid=pid, ppid=1, comm=comm, cpu_pct=cpu, rss_kb=rss, etime_s=1)


class _SampleFields(TypedDict, total=False):
    """insert_sample's keyword fields; _insert fills in quiet defaults."""

    load1: float
    idle_pct: int | None
    mem_avail_kb: int
    swap_used_kb: int
    swap_out: int
    nproc: int
    thermal: int | None
    pressure: str | None
    apps: Sequence[tuple[str, int, int]]


def _insert(
    conn: sqlite3.Connection,
    ts: int,
    procs: Iterable[ProcSample] = (),
    is_spike: bool = False,
    **kw: Unpack[_SampleFields],
) -> None:
    defaults = _SampleFields(
        load1=1.0, idle_pct=90, mem_avail_kb=1000, swap_used_kb=0, swap_out=0, nproc=100
    )
    defaults.update(kw)
    insert_sample(conn, ts, is_spike=is_spike, procs=list(procs), **defaults)


def _nearest(conn: sqlite3.Connection, ts: int, tolerance_s: int = 60) -> SampleRow:
    """nearest_sample for tests that expect a hit."""
    row = nearest_sample(conn, ts, tolerance_s=tolerance_s)
    assert row is not None
    return row


class TestSchemaAndInsert(unittest.TestCase):
    def test_insert_and_read_back(self) -> None:
        conn = connect(":memory:")
        _insert(conn, 1000, procs=[_proc(5, cpu=50.0, comm="go")])
        row = conn.execute("SELECT ts, load1, is_spike FROM sample").fetchone()
        self.assertEqual((row[0], row[2]), (1000, 0))
        prow = conn.execute("SELECT ts, pid, comm FROM proc_sample").fetchone()
        self.assertEqual(prow, (1000, 5, "go"))

    def test_ts_collision_fails_loudly(self) -> None:
        """A clock stepping backwards must not silently overwrite history."""
        import sqlite3

        conn = connect(":memory:")
        _insert(conn, 1000)
        with self.assertRaises(sqlite3.IntegrityError):
            _insert(conn, 1000)


class TestPrune(unittest.TestCase):
    def test_drops_old_keeps_new(self) -> None:
        conn = connect(":memory:")
        old = 1000
        new = old + 8 * 86400
        _insert(conn, old, procs=[_proc(1)])
        _insert(conn, new, procs=[_proc(2)])
        dropped = prune(conn, now_ts=new, keep_days=7)
        self.assertEqual(dropped, 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sample").fetchone()[0], 1)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM proc_sample").fetchone()[0], 1
        )


class TestCrashes(unittest.TestCase):
    """Intent: nothing is lost once macOS's crash pop-ups are off (owner's ask,
    December 2026), and one crash is never counted twice."""

    def test_same_report_once_but_twins_both_and_kept_past_the_samples(self) -> None:
        conn = connect(":memory:")
        day = 86400
        # Two copies of one test program that died in the same instant, as macOS
        # recorded them on 2026-12-26; only their start times differ.
        twins = [
            Crash(30 * day, 30 * day - s, "xctest", "/x/xctest", "27.3", "r", "test")
            for s in (0.1810, 0.1797)
        ]
        old = Crash(1 * day, 1 * day, "eza", "/opt/homebrew/*/eza", "", "r", "app")
        self.assertEqual(insert_crashes(conn, [old, *twins]), [old, *twins])
        self.assertEqual(insert_crashes(conn, [old, *twins]), [])
        self.assertEqual(crashes_since(conn, 2 * day), twins)

        prune(conn, now_ts=60 * day)  # samples keep 7 days, crashes 90
        self.assertEqual(len(crashes_since(conn, 0)), 3)
        prune(conn, now_ts=100 * day)
        self.assertEqual(crashes_since(conn, 2 * day), crashes_since(conn, 0))


class TestSpikeDumps(unittest.TestCase):
    def test_write_and_locate(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = write_spike_dump(Path(d), 1753798598, "tree text")
            self.assertTrue(p.exists())
            self.assertEqual(p, dump_path_for(Path(d), 1753798598))
            self.assertEqual(p.read_text(), "tree text")

    def test_prune_keeps_newest_n(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            for i in range(6):
                write_spike_dump(Path(d), 1753798598 + i * 60, f"dump {i}")
            removed = prune_spike_dumps(Path(d), keep=3)
            self.assertEqual(removed, 3)
            left = sorted((Path(d) / "spikes").glob("*.txt"))
            self.assertEqual(len(left), 3)
            self.assertIn("dump 5", left[-1].read_text())


class TestReport(unittest.TestCase):
    def _seed(self) -> sqlite3.Connection:
        conn = connect(":memory:")
        # Build-style: many short-lived cc1 pids, each modest — must aggregate.
        _insert(
            conn,
            1000,
            procs=[_proc(11, cpu=80.0, comm="cc1"), _proc(30, cpu=90.0, comm="agent")],
        )
        _insert(
            conn,
            1030,
            procs=[_proc(12, cpu=80.0, comm="cc1"), _proc(30, cpu=10.0, comm="agent")],
        )
        _insert(conn, 1060, procs=[_proc(13, cpu=80.0, comm="cc1", rss=500000)])
        return conn

    def test_groups_by_comm_and_ranks_by_cpu_sum(self) -> None:
        got = report(self._seed(), since_ts=0)
        self.assertEqual(got[0].comm, "cc1")
        self.assertEqual(got[0].cpu_sum, 240.0)
        self.assertEqual(got[0].samples, 3)
        self.assertEqual(got[0].peak_rss_kb, 500000)
        self.assertEqual(got[1].comm, "agent")

    def test_since_filters(self) -> None:
        got = report(self._seed(), since_ts=1050)
        self.assertEqual([r.comm for r in got], ["cc1"])

    def test_exclude_drops_sampler(self) -> None:
        got = report(self._seed(), since_ts=0, exclude=frozenset({"cc1"}))
        self.assertEqual([r.comm for r in got], ["agent"])

    def test_counts(self) -> None:
        conn = self._seed()
        self.assertEqual(sample_count(conn, 0), 3)
        self.assertEqual(spike_count(conn, 0), 0)


class TestNearestSample(unittest.TestCase):
    def test_within_tolerance(self) -> None:
        conn = connect(":memory:")
        _insert(conn, 1000, is_spike=True)
        row = _nearest(conn, 1030, tolerance_s=60)
        self.assertEqual(row.ts, 1000)
        self.assertTrue(row.is_spike)

    def test_outside_tolerance_is_none(self) -> None:
        conn = connect(":memory:")
        _insert(conn, 1000)
        self.assertIsNone(nearest_sample(conn, 2000, tolerance_s=60))

    def test_empty_db_is_none(self) -> None:
        self.assertIsNone(nearest_sample(connect(":memory:"), 1000))

    def test_procs_at_returns_that_instant(self) -> None:
        conn = connect(":memory:")
        _insert(conn, 1000, procs=[_proc(5, cpu=42.0, comm="dolt")])
        got = procs_at(conn, 1000)
        self.assertEqual([(p.pid, p.comm) for p in got], [(5, "dolt")])


class TestThermalColumn(unittest.TestCase):
    def test_round_trip(self) -> None:
        conn = connect(":memory:")
        _insert(conn, 1000, thermal=3)
        self.assertEqual(_nearest(conn, 1000).thermal, 3)

    def test_old_database_is_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "old.db"
            old = sqlite3.connect(db)
            old.execute(
                "CREATE TABLE sample (ts INTEGER PRIMARY KEY, load1 REAL, "
                "idle_pct INTEGER, mem_avail_kb INTEGER, swap_used_kb INTEGER, "
                "swap_out INTEGER, nproc INTEGER, is_spike INTEGER NOT NULL DEFAULT 0)"
            )
            old.execute("INSERT INTO sample VALUES (5,1,1,1,1,1,1,0)")
            old.commit()
            old.close()
            conn = connect(db)
            _insert(conn, 1000, thermal=1)

            self.assertIsNone(_nearest(conn, 5, tolerance_s=0).thermal)
            self.assertEqual(_nearest(conn, 1000).thermal, 1)


class TestAppSamples(unittest.TestCase):
    def test_round_trip_report_and_prune(self) -> None:
        conn = connect(":memory:")
        _insert(
            conn,
            1000,
            apps=[("sim", 9_000_000, 200), ("claude", 1_600_000, 8)],
            pressure="warn",
        )
        _insert(conn, 1030, apps=[("sim", 3_000_000, 50)])
        self.assertEqual(_nearest(conn, 1000).pressure, "warn")
        self.assertEqual(apps_at(conn, 1000)[0], ("sim", 9_000_000, 200))
        top = app_report(conn, 0)
        self.assertEqual(
            (top[0].app, top[0].peak_kb, top[0].avg_kb, top[0].peak_ts),
            ("sim", 9_000_000, 6_000_000, 1000),
        )
        self.assertEqual(top[1].avg_kb, 800_000)  # absent from a sample counts as 0

    def test_average_ignores_samples_from_before_app_history(self) -> None:
        conn = connect(":memory:")
        _insert(conn, 900)  # recorded before app_sample existed: no app rows
        _insert(conn, 1000, apps=[("sim", 4_000_000, 1)])
        self.assertEqual(app_report(conn, 0)[0].avg_kb, 4_000_000)
        prune(conn, 1030 + 7 * 86400 + 1)
        self.assertEqual(apps_at(conn, 1030), [])

    def test_old_database_gains_pressure(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "old.db"
            old = sqlite3.connect(db)
            old.execute(
                "CREATE TABLE sample (ts INTEGER PRIMARY KEY, load1 REAL, "
                "idle_pct INTEGER, mem_avail_kb INTEGER, swap_used_kb INTEGER, "
                "swap_out INTEGER, nproc INTEGER, is_spike INTEGER NOT NULL DEFAULT 0, "
                "thermal INTEGER)"
            )
            old.commit()
            old.close()
            conn = connect(db)
            _insert(conn, 1000, pressure="critical")
            self.assertEqual(_nearest(conn, 1000).pressure, "critical")


if __name__ == "__main__":
    unittest.main()
