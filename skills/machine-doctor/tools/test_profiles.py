"""Unit tests for profiles: known-leak findings over seeded HostFacts."""

import unittest
from typing import Any

from md_probe import ProcSample
from profiles import (
    PROFILES,
    USER_SOCKETS,
    Finding,
    HostFacts,
    classify_dolt,
    is_deleted_cwd,
    is_jekyll_server,
    is_watchdog,
)


def _proc(
    pid: int, cpu: float | None = 0.0, rss: int = 0, comm: str = "x", etime: int = 1
) -> ProcSample:
    return ProcSample(
        pid=pid, ppid=1, comm=comm, cpu_pct=cpu, rss_kb=rss, etime_s=etime
    )


def _msgs(findings: list[Finding]) -> str:
    return " | ".join(f.message for f in findings)


class TestPortedClassifiers(unittest.TestCase):
    def test_city_scope(self) -> None:
        self.assertEqual(classify_dolt("/home/u/city/.gc/runtime/packs/dolt"), "city")

    def test_beads_repo(self) -> None:
        self.assertEqual(classify_dolt("/home/u/gits/proj/.beads/dolt"), "beads-repo")

    def test_unknown_and_empty(self) -> None:
        self.assertEqual(classify_dolt("/tmp/elsewhere"), "unknown")
        self.assertEqual(classify_dolt(""), "unknown")

    def test_watchdog(self) -> None:
        self.assertTrue(
            is_watchdog("/opt/gc __gc-managed-dolt-scope-watchdog /c/x.yaml")
        )
        self.assertFalse(is_watchdog("/opt/gc supervisor run"))

    def test_user_sockets(self) -> None:
        self.assertIn("default", USER_SOCKETS)
        self.assertIn("ssh", USER_SOCKETS)
        self.assertNotIn("my-city", USER_SOCKETS)


class TestGenericProfile(unittest.TestCase):
    def test_clean_facts_no_findings(self) -> None:
        self.assertEqual(PROFILES["generic"](HostFacts()), [])

    def test_hot_process_is_flagged(self) -> None:
        facts = HostFacts(procs=[_proc(9, cpu=450.0, comm="cc1")])
        out = PROFILES["generic"](facts)
        self.assertIn("cc1", _msgs(out))

    def test_memory_pressure_is_a_fail(self) -> None:
        facts = HostFacts(mem_total_kb=1000, mem_avail_kb=50)
        out = PROFILES["generic"](facts)
        self.assertTrue(any(f.severity == "fail" for f in out))

    def test_zombies_flagged(self) -> None:
        out = PROFILES["generic"](HostFacts(zombies=[4, 5]))
        self.assertIn("zombie", _msgs(out))

    def test_deleted_cwd_server_flagged_shell_ignored(self) -> None:
        facts = HostFacts(
            procs=[_proc(20, comm="ruby"), _proc(21, comm="bash")],
            deleted_cwds={20: "/w/wt1 (deleted)", 21: "/w/wt1 (deleted)"},
        )
        joined = _msgs(PROFILES["generic"](facts))
        self.assertIn("pid=20", joined)
        self.assertNotIn("pid=21", joined)  # a person's shell pane, not a leak


class TestLeakClassifiers(unittest.TestCase):
    def test_deleted_cwd(self) -> None:
        self.assertTrue(is_deleted_cwd("/home/u/wt/7 (deleted)"))
        self.assertFalse(is_deleted_cwd("/home/u/wt/7"))
        self.assertFalse(is_deleted_cwd(""))

    def test_jekyll_server_not_its_wrappers(self) -> None:
        cl = "/h/.bundle/ruby/4.0.0/bin/jekyll serve --port 4023"
        self.assertTrue(is_jekyll_server("bundle", cl))
        self.assertFalse(is_jekyll_server("bash", "bash -c 'jekyll serve --port 4023'"))
        self.assertFalse(is_jekyll_server("just", "just jekyll-serve 4015"))
        self.assertFalse(
            is_jekyll_server("bundle", "/h/bin/jekyll build")
        )  # one-shot, exits


class TestGascityProfile(unittest.TestCase):
    def test_watchdog_is_a_fail(self) -> None:
        facts = HostFacts(cmdlines={7: "gc __gc-managed-dolt-scope-watchdog x"})
        out = PROFILES["gascity"](facts)
        self.assertTrue(
            any(f.severity == "fail" and "watchdog" in f.message for f in out)
        )

    def test_city_dolt_is_a_fail_beads_repo_is_not(self) -> None:
        facts = HostFacts(dolt_cwds={1: "/c/.gc/runtime/dolt", 2: "/r/.beads/dolt"})
        out = PROFILES["gascity"](facts)
        joined = _msgs(out)
        self.assertIn("city dolt", joined)
        self.assertNotIn(".beads", joined)  # bd-owned repo store is never a leak

    def test_orphan_tmux_is_a_fail_with_kill_hint(self) -> None:
        facts = HostFacts(orphan_tmux={5: "my-city"})
        out = PROFILES["gascity"](facts)
        self.assertIn("tmux -L my-city kill-server", _msgs(out))

    def test_gascity_includes_generic_checks(self) -> None:
        facts = HostFacts(mem_total_kb=1000, mem_avail_kb=50)
        self.assertTrue(PROFILES["gascity"](facts))


class TestHostHealth(unittest.TestCase):
    def _find(self, **kw: Any) -> list[Finding]:  # kw: any other HostFacts fields
        facts = HostFacts(
            mem_total_kb=16 * 1024 * 1024, mem_avail_kb=8 * 1024 * 1024, **kw
        )
        return PROFILES["generic"](facts)

    def test_quiet_host_has_no_findings(self) -> None:
        self.assertEqual(self._find(pressure="normal", disks={"/": 40}), [])

    def test_pressure_warn_and_critical(self) -> None:
        warn = self._find(pressure="warn", compressor_kb=6 * 1024 * 1024)
        self.assertEqual([f.severity for f in warn], ["warn"])
        self.assertIn("compressor holds 6144MB", _msgs(warn))
        self.assertEqual(
            [f.severity for f in self._find(pressure="critical")], ["fail"]
        )

    def test_swap_nearly_full(self) -> None:
        got = self._find(swap_total_kb=4 * 1024 * 1024, swap_free_kb=300 * 1024)
        self.assertIn("swap 92% used", _msgs(got))

    def test_disk_thresholds(self) -> None:
        got = self._find(disks={"/": 91, "/Volumes/x": 96, "/Volumes/y": 50})
        self.assertEqual(
            sorted((f.severity, f.message) for f in got),
            [("fail", "disk /Volumes/x is 96% full"), ("warn", "disk / is 91% full")],
        )

    def test_vm_allowed_most_of_host_ram(self) -> None:
        got = self._find(vm_mem_mib={"OrbStack VM": 12288})
        self.assertIn("75%", _msgs(got))
        self.assertIn("orb config set memory_mib 8192", _msgs(got))
        self.assertEqual(self._find(vm_mem_mib={"OrbStack VM": 8192}), [])

    def test_booted_simulators(self) -> None:
        self.assertEqual(self._find(booted_sims=["iPhone 17", "iPad mini"]), [])
        got = self._find(booted_sims=["iPhone 17", "test-a", "test-b"])
        self.assertIn("3 simulators booted (iPhone 17, test-a, test-b)", _msgs(got))

    def test_simulator_memory_alone_warns(self) -> None:
        got = self._find(booted_sims=["iPhone 17"], sim_mem_kb=7 * 1024 * 1024)
        self.assertIn("1 simulators booted (iPhone 17), 7.0GB in memory", _msgs(got))
        self.assertEqual(self._find(booted_sims=["iPhone 17"], sim_mem_kb=1024), [])

    def test_windowserver_leak(self) -> None:
        got = self._find(procs=[_proc(436, rss=3 * 1024 * 1024, comm="WindowServer")])
        self.assertIn("WindowServer footprint 3072MB", _msgs(got))

    def test_thermal_and_forced_sleeps(self) -> None:
        from md_probe import SleepEvent

        got = self._find(
            speed_limit=70,
            sleeps=[
                SleepEvent("2026-09-26 21:00:00", "Idle Sleep", None),
                SleepEvent("2026-09-26 22:22:03", "Software Sleep pid=40700", 40700),
                SleepEvent("2026-09-26 23:10:00", "Dark Wake Thermal Emergency", None),
            ],
        )
        by_sev = {f.severity: f.message for f in got if "sleep" in f.message}
        self.assertIn("CPU speed limited to 70%", _msgs(got))
        self.assertIn("1 thermal sleep(s)", by_sev["warn"])
        self.assertIn("23:10:00", by_sev["warn"])
        self.assertIn("1 sleep(s) requested by a process", by_sev["note"])
        self.assertIn("22:22:03", by_sev["note"])

    def test_forced_sleep_alone_is_only_a_note(self) -> None:
        from md_probe import SleepEvent

        got = self._find(
            sleeps=[
                SleepEvent("2026-09-26 22:22:03", "Software Sleep pid=40700", 40700)
            ]
        )
        self.assertEqual([f.severity for f in got], ["note"])

    def test_runaway_fseventsd(self) -> None:
        healthy = _proc(409, rss=42 * 1024, comm="fseventsd")
        self.assertEqual(self._find(procs=[healthy]), [])
        got = self._find(procs=[_proc(409, rss=35 * 1024 * 1024, comm="fseventsd")])
        self.assertEqual([f.severity for f in got], ["warn"])
        self.assertIn("fseventsd holds 35.0GB", _msgs(got))
        self.assertIn("sudo killall fseventsd", _msgs(got))


if __name__ == "__main__":
    unittest.main()
