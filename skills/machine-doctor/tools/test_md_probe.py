"""Unit tests for md_probe pure logic.

Run from this directory: python3 -m unittest
Stdlib only — no uv, no typer, no live /proc.
"""

import re
import subprocess
import unittest
from datetime import datetime
from pathlib import Path
from typing import TypedDict, Unpack

from md_probe import (
    CpuTotals,
    MemInfo,
    ProcSample,
    SpikeConfig,
    SpikeState,
    app_name,
    detect_spike,
    etime_s,
    idle_pct_between,
    interval_cpu_pct,
    mem_by_app,
    parse_cpu_totals,
    parse_duration,
    parse_loadavg,
    parse_meminfo,
    parse_pid_stat,
    parse_pswpout,
    redact,
    render_tree,
    resolve_at,
    swap_out_kb_s,
    top_n,
)


class TestRedact(unittest.TestCase):
    def test_redacts_api_key(self) -> None:
        cl = "tmux -L my-city new-session -e ANTHROPIC_API_KEY=sk-ant-secret123"
        got = redact(cl)
        self.assertNotIn("sk-ant-secret123", got)
        self.assertIn("ANTHROPIC_API_KEY=<redacted>", got)

    def test_redacts_multiple_and_varied_names(self) -> None:
        cl = "cmd -e OPENAI_API_KEY=aaa -e GH_TOKEN=bbb -e DB_PASSWORD=ccc"
        got = redact(cl)
        for secret in ("aaa", "bbb", "ccc"):
            self.assertNotIn(secret, got)

    def test_leaves_benign_env_alone(self) -> None:
        cl = "cmd -e BEADS_ACTOR=mayor -e GC_CITY=/home/u/city"
        self.assertEqual(redact(cl), cl)

    # (command line, the secret that must be gone, text that must survive)
    FORMS = [
        ("mysql --password=hunter2 -h db", "hunter2", "--password=<redacted> -h db"),
        ("cli --token tok123 run", "tok123", "--token <redacted> run"),
        ("cli --api-key=abc123 run", "abc123", "--api-key=<redacted> run"),
        ("cli --client-secret=s3 run", "s3", "--client-secret=<redacted>"),
        (
            "curl -H Authorization: Bearer abc.def.ghi https://x",
            "abc.def.ghi",
            "Authorization: Bearer <redacted> https://x",
        ),
        (
            "curl -H authorization: rawtoken99 u",
            "rawtoken99",
            "authorization: <redacted> u",
        ),
        ("tool Bearer zzz999 next", "zzz999", "Bearer <redacted> next"),
        (
            "env GH_TOKEN=aaa111 gh pr list",
            "aaa111",
            "env GH_TOKEN=<redacted> gh pr list",
        ),
        (
            "DB_PASS=pw1 ./serve --port 80",
            "pw1",
            "DB_PASS=<redacted> ./serve --port 80",
        ),
        ("env BASIC_AUTH=u:p ./serve", "u:p", "BASIC_AUTH=<redacted> ./serve"),
        ("env SIGNING_KEY=k9 ./sign", "k9", "SIGNING_KEY=<redacted>"),
        (
            "app sk-ant-api03-AbCdEf123456 go",
            "sk-ant-api03-AbCdEf123456",
            "app <redacted> go",
        ),
        ("app ghp_AbCdEf1234567890 go", "ghp_AbCdEf1234567890", "app <redacted> go"),
        ("app gho_AbCdEf1234567890 go", "gho_AbCdEf1234567890", "app <redacted> go"),
        (
            "app xoxb-1234567890-abcdef go",
            "xoxb-1234567890-abcdef",
            "app <redacted> go",
        ),
        (
            "git clone https://bob:pw123@github.com/o/r",
            "pw123",
            "https://bob:<redacted>@github.com/o/r",
        ),
        # A sleep-catcher dump line starts with pid, ppid and etime.
        (
            "  812   1 01:02 env API_KEY=q7 node s.js",
            "q7",
            "  812   1 01:02 env API_KEY=<redacted>",
        ),
    ]
    BENIGN = [
        "cli --token --verbose",  # a following flag is not a value
        "node task-runner.js --port 3000",
        "/usr/bin/ssh -o ControlPath=/tmp/x host",
        "python3 risk-model.py --disk-usage",
    ]

    def test_redacts_each_secret_form(self) -> None:
        for cl, secret, kept in self.FORMS:
            with self.subTest(cl=cl):
                got = redact(cl)
                self.assertNotIn(secret, got)
                self.assertIn(kept, got)

    def test_leaves_benign_commands_alone(self) -> None:
        for cl in self.BENIGN:
            with self.subTest(cl=cl):
                self.assertEqual(redact(cl), cl)

    def test_is_idempotent(self) -> None:
        for cl, _secret, _kept in self.FORMS:
            with self.subTest(cl=cl):
                once = redact(cl)
                self.assertEqual(redact(once), once)

    def test_sleep_catcher_redact_matches(self) -> None:
        """sleep-catcher.sh carries the same rules as sed expressions. Only the
        redact() function text is run (sed over fixture lines on stdin) — the
        script itself is never sourced or executed."""
        src = (Path(__file__).parent / "sleep-catcher.sh").read_text()
        match = re.search(r"^redact\(\) \{\n.*?\n\}$", src, re.S | re.M)
        assert match is not None
        func = match.group(0)
        lines = [cl for cl, _s, _k in self.FORMS] + self.BENIGN
        lines.append(
            "tmux -L c new -e ANTHROPIC_API_KEY=sk-ant-secret123 -e GC_CITY=/c"
        )
        r = subprocess.run(
            ["bash", "-c", func + "\nredact"],
            input="\n".join(lines) + "\n",
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(r.stdout.splitlines(), [redact(cl) for cl in lines])


class TestLoadavg(unittest.TestCase):
    def test_parses_three_loads(self) -> None:
        self.assertEqual(parse_loadavg("1.50 0.90 0.55 2/742 123"), (1.50, 0.90, 0.55))


class TestCpuTotals(unittest.TestCase):
    STAT = "cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 25 0 12 200 12 0 0 0 0 0\n"

    def test_parse_counts_idle_plus_iowait_as_idle(self) -> None:
        t = parse_cpu_totals(self.STAT)
        self.assertEqual(t.total, 1000)
        self.assertEqual(t.busy, 150)  # 1000 - (800 idle + 50 iowait)

    def test_malformed_raises(self) -> None:
        with self.assertRaises(ValueError):
            parse_cpu_totals("intr 12345\n")

    def test_idle_pct_between_is_interval_not_lifetime(self) -> None:
        a = CpuTotals(busy=150, total=1000)
        b = CpuTotals(busy=950, total=2000)  # interval: 800 busy / 1000 total
        self.assertEqual(idle_pct_between(a, b), 20)

    def test_idle_pct_between_zero_delta_is_none(self) -> None:
        a = CpuTotals(busy=1, total=10)
        self.assertIsNone(idle_pct_between(a, a))


class TestMeminfo(unittest.TestCase):
    TEXT = (
        "MemTotal:       12237500 kB\n"
        "MemFree:          655696 kB\n"
        "MemAvailable:    8123456 kB\n"
        "SwapTotal:       4194300 kB\n"
        "SwapFree:        4000000 kB\n"
    )

    def test_parses_fields(self) -> None:
        m = parse_meminfo(self.TEXT)
        self.assertEqual(m.mem_total_kb, 12237500)
        self.assertEqual(m.mem_avail_kb, 8123456)
        self.assertEqual(m.swap_total_kb, 4194300)
        self.assertEqual(m.swap_free_kb, 4000000)

    def test_missing_fields_default_zero(self) -> None:
        m = parse_meminfo("MemTotal: 100 kB\n")
        self.assertEqual(m.mem_avail_kb, 0)


class TestSwapOut(unittest.TestCase):
    def test_parse_pswpout(self) -> None:
        self.assertEqual(parse_pswpout("pswpin 5\npswpout 4200\n"), 4200)
        self.assertIsNone(parse_pswpout("pswpin 5\n"))

    def test_kb_per_second_from_page_delta(self) -> None:
        # 300 pages * 4KB over 10s = 120 KB/s
        self.assertEqual(swap_out_kb_s(1000, 1300, 10), 120)

    def test_none_or_zero_dt_is_zero(self) -> None:
        self.assertEqual(swap_out_kb_s(None, 5, 10), 0)
        self.assertEqual(swap_out_kb_s(5, None, 10), 0)
        self.assertEqual(swap_out_kb_s(5, 10, 0), 0)

    def test_counter_reset_clamps_to_zero(self) -> None:
        self.assertEqual(swap_out_kb_s(9999, 3, 10), 0)


def _proc(
    pid: int,
    cpu: float | None = 0.0,
    rss: int = 0,
    ppid: int = 1,
    comm: str = "x",
    etime: int = 100,
) -> ProcSample:
    return ProcSample(
        pid=pid, ppid=ppid, comm=comm, cpu_pct=cpu, rss_kb=rss, etime_s=etime
    )


class TestPidStat(unittest.TestCase):
    # comm contains a space AND a paren — the kernel format's trap.
    LINE = "1234 (tmux: server (x)) S 1 1234 1234 0 -1 4194304 0 0 0 0 500 250 0 0 20 0 1 0 99000 1000000 2560 18446744073709551615 0 0 0 0 0 0 0 0 0 0 0 0 17 0 0 0 0 0 0"

    def test_parses_comm_with_spaces_and_parens(self) -> None:
        st = parse_pid_stat(self.LINE)
        self.assertEqual(st.pid, 1234)
        self.assertEqual(st.comm, "tmux: server (x)")
        self.assertEqual(st.state, "S")
        self.assertEqual(st.ppid, 1)

    def test_cpu_jiffies_is_utime_plus_stime(self) -> None:
        self.assertEqual(parse_pid_stat(self.LINE).cpu_jiffies, 750)

    def test_rss_pages_to_kb(self) -> None:
        self.assertEqual(parse_pid_stat(self.LINE).rss_kb, 2560 * 4)

    def test_etime_from_starttime(self) -> None:
        st = parse_pid_stat(self.LINE)  # starttime 99000 jiffies = 990s
        self.assertEqual(etime_s(st, uptime_s=1000.0, hertz=100), 10)


class TestIntervalCpu(unittest.TestCase):
    def test_interval_percentage(self) -> None:
        # 3000 jiffies over 10s at 100Hz = 3 cpu-seconds/s = 300%
        self.assertEqual(interval_cpu_pct(1000, 4000, 10.0), 300.0)

    def test_first_sample_is_none(self) -> None:
        self.assertIsNone(interval_cpu_pct(None, 4000, 10.0))

    def test_zero_dt_is_none(self) -> None:
        self.assertIsNone(interval_cpu_pct(1000, 4000, 0.0))


class TestTopN(unittest.TestCase):
    def test_union_of_cpu_and_rss(self) -> None:
        procs = [_proc(1, cpu=90.0), _proc(2, cpu=10.0), _proc(3, cpu=0.0, rss=999999)]
        got = top_n(procs, n=1)
        self.assertEqual({p.pid for p in got}, {1, 3})

    def test_none_cpu_ranks_last_not_crashing(self) -> None:
        procs = [ProcSample(1, 1, "a", None, 5, 1), _proc(2, cpu=1.0)]
        got = top_n(procs, n=1)
        self.assertIn(2, {p.pid for p in got})


class _SpikeInputs(TypedDict, total=False):
    """detect_spike's keyword inputs; _detect fills in quiet defaults."""

    idle_pct: int | None
    mem: MemInfo
    swap_out: int
    procs: list[ProcSample]
    thermal: int | None


class TestDetectSpike(unittest.TestCase):
    MEM_OK = parse_meminfo("MemTotal: 1000 kB\nMemAvailable: 500 kB\n")

    def _detect(
        self, state: SpikeState, **kw: Unpack[_SpikeInputs]
    ) -> tuple[SpikeState, list[str]]:
        args = _SpikeInputs(idle_pct=90, mem=self.MEM_OK, swap_out=0, procs=[])
        args.update(kw)
        return detect_spike(state, SpikeConfig(), **args)

    def test_quiet_box_no_reasons(self) -> None:
        st, reasons = self._detect(SpikeState())
        self.assertEqual(reasons, [])

    def test_hot_process_fires_immediately(self) -> None:
        st, reasons = self._detect(
            SpikeState(), procs=[_proc(9, cpu=400.0, comm="cc1")]
        )
        self.assertTrue(any("cc1" in r for r in reasons))

    def test_low_idle_needs_two_consecutive_samples(self) -> None:
        st, reasons = self._detect(SpikeState(), idle_pct=5)
        self.assertEqual(reasons, [])  # single sample is an artifact
        st, reasons = self._detect(st, idle_pct=5)
        self.assertTrue(any("idle" in r for r in reasons))

    def test_idle_recovery_resets_counter(self) -> None:
        st, _ = self._detect(SpikeState(), idle_pct=5)
        st, _ = self._detect(st, idle_pct=90)
        st, reasons = self._detect(st, idle_pct=5)
        self.assertEqual(reasons, [])

    def test_swap_out_needs_two_consecutive_samples(self) -> None:
        st, reasons = self._detect(SpikeState(), swap_out=500)
        self.assertEqual(reasons, [])
        st, reasons = self._detect(st, swap_out=500)
        self.assertTrue(any("swap" in r for r in reasons))

    def test_mem_pressure_fires_immediately(self) -> None:
        low = parse_meminfo("MemTotal: 1000 kB\nMemAvailable: 50 kB\n")
        st, reasons = self._detect(SpikeState(), mem=low)
        self.assertTrue(any("MemAvailable" in r for r in reasons))


class TestTimeParsing(unittest.TestCase):
    def test_durations(self) -> None:
        self.assertEqual(parse_duration("30m"), 1800)
        self.assertEqual(parse_duration("6h"), 21600)
        self.assertEqual(parse_duration("2d"), 172800)

    def test_bare_number_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            parse_duration("6")

    def test_at_bare_time_today(self) -> None:
        now = datetime(2026, 7, 29, 12, 0, 0)
        self.assertEqual(resolve_at("07:16", now), datetime(2026, 7, 29, 7, 16, 0))

    def test_at_future_time_rolls_to_yesterday(self) -> None:
        now = datetime(2026, 7, 29, 0, 10, 0)
        self.assertEqual(resolve_at("23:50", now), datetime(2026, 7, 28, 23, 50, 0))

    def test_at_full_iso(self) -> None:
        now = datetime(2026, 7, 29, 12, 0, 0)
        self.assertEqual(
            resolve_at("2026-07-29T07:16:38", now), datetime(2026, 7, 29, 7, 16, 38)
        )


class TestRenderTree(unittest.TestCase):
    def test_children_indented_under_parents(self) -> None:
        procs = [
            _proc(1, comm="init"),
            _proc(20, ppid=1, comm="make"),
            _proc(21, ppid=20, comm="cc1"),
        ]
        out = render_tree(procs, {})
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("1 init"))
        self.assertTrue(lines[1].startswith("  20 make"))
        self.assertTrue(lines[2].startswith("    21 cc1"))

    def test_cmdlines_are_redacted(self) -> None:
        procs = [_proc(5, comm="tmux")]
        out = render_tree(procs, {5: "tmux -e ANTHROPIC_API_KEY=sk-leak123"})
        self.assertNotIn("sk-leak123", out)
        self.assertIn("<redacted>", out)


class TestMeminfoSlab(unittest.TestCase):
    def test_sreclaimable_parsed(self) -> None:
        text = "MemTotal: 100 kB\nMemAvailable: 40 kB\nSReclaimable: 30 kB\n"
        self.assertEqual(parse_meminfo(text).sreclaimable_kb, 30)


class TestAppName(unittest.TestCase):
    def test_interpreter_named_by_script(self) -> None:
        self.assertEqual(
            app_name("python3", "/usr/bin/python3.13 /x/serve.py 8778"),
            "python3:serve.py",
        )
        self.assertEqual(
            app_name("node", "node /a/b/vite.js --port 5173"), "node:vite.js"
        )

    def test_python_module_and_inline_code(self) -> None:
        self.assertEqual(
            app_name("python3", "python3 -u -m http.server 8000"), "python3:http.server"
        )
        self.assertEqual(app_name("python3", "python3 -c import sys"), "python3")

    def test_uv_run_skips_subcommand_and_flags(self) -> None:
        self.assertEqual(
            app_name("uv", "uv run --script /s/watch.py run"), "uv:watch.py"
        )

    def test_families_collapse(self) -> None:
        self.assertEqual(app_name("claude", "claude --resume"), "claude")
        self.assertEqual(
            app_name("dolt", "/bin/dolt sql-server --config c.yaml"), "dolt sql-server"
        )
        self.assertEqual(
            app_name(
                "bundle",
                "/h/.bundle/ruby/4.0.0/bin/jekyll server --incremental --port 4015",
            ),
            "jekyll",
        )
        self.assertEqual(app_name("python3", "python3 -m pytest -n 4"), "pytest")

    def test_wrapper_is_not_the_server(self) -> None:
        self.assertEqual(app_name("just", "just jekyll-serve 4015 35815"), "just")

    def test_plain_binary_uses_comm(self) -> None:
        self.assertEqual(
            app_name("tailscaled", "/usr/sbin/tailscaled --state=x"), "tailscaled"
        )


def _p(pid: int, rss: int, comm: str = "x", ppid: int = 1) -> ProcSample:
    return ProcSample(pid=pid, ppid=ppid, comm=comm, cpu_pct=0.0, rss_kb=rss, etime_s=1)


class TestMemByApp(unittest.TestCase):
    def test_groups_and_totals_balance(self) -> None:
        procs = [
            _p(1, 100, "claude"),
            _p(2, 50, "claude"),
            _p(3, 30, "sshd"),
            _p(4, 5, "cat"),
        ]
        rows, rest, total = mem_by_app(procs, {}, top=2)
        self.assertEqual(
            [(r.name, r.rss_kb, r.count) for r in rows],
            [("claude", 150, 2), ("sshd", 30, 1)],
        )
        self.assertEqual(rest, 5)
        self.assertEqual(total, 185)
        self.assertEqual(sum(r.rss_kb for r in rows) + rest, total)

    def test_xdist_workers_inherit_pytest(self) -> None:
        procs = [
            _p(10, 100, "python3"),
            _p(11, 40, "python3", ppid=10),
            _p(12, 40, "python3", ppid=10),
        ]
        cmd = {
            10: "python3 -m pytest -n 2",
            11: "python3 -c import sys",
            12: "python3 -c import sys",
        }
        rows, _, _ = mem_by_app(procs, cmd)
        self.assertEqual(
            [(r.name, r.rss_kb, r.count) for r in rows], [("pytest", 180, 3)]
        )


if __name__ == "__main__":
    unittest.main()
