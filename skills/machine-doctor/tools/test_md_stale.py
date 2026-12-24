"""md_stale on fake plists and a fake TCC database. What matters: a live program
is never called stale, and a check that could not run says so.

Run from this directory: python3 -m unittest
"""

import json
import plistlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

import md_stale
from md_stale import StaleItem
from profiles import HostFacts, stale_item_findings


class StaleTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.live = self.dir / "live"
        self.live.touch()

    def plist(self, name: str, body: dict) -> str:
        path = self.dir / f"{name}.plist"
        path.write_bytes(plistlib.dumps(body))
        return str(path)

    def tcc(self, rows: list[tuple[str, int, str, int]]) -> Path:
        db = self.dir / "TCC.db"
        con = sqlite3.connect(db)
        con.execute("create table access (client, client_type, service, auth_value)")
        con.executemany("insert into access values (?,?,?,?)", rows)
        con.commit()
        con.close()
        return db

    def test_launch_items(self) -> None:
        self.plist("a-live", {"ProgramArguments": [str(self.live), "x"]})
        self.plist("b-relative", {"ProgramArguments": ["sh", "-c", "true"]})
        self.plist("c-bundled", {"BundleProgram": "Contents/MacOS/x"})
        self.plist("d-unmounted", {"Program": "/Volumes/no-such-drive/x"})
        (self.dir / "e-corrupt.plist").write_text("not a plist")
        gone = self.plist("f-gone", {"Program": "/no/such/program"})
        empty = self.plist("g-empty", {})
        self.assertEqual(
            md_stale.stale_launch_items((self.dir, self.dir / "absent")),
            [
                StaleItem("launch item", gone, "missing /no/such/program"),
                StaleItem("launch item", empty, "names no program"),
            ],
        )

    def test_rogue_is_a_live_program_nobody_owns(self) -> None:
        agents, apps = self.dir / "agents", self.dir / "apps"
        agents.mkdir()
        info = apps / "Zoom.app/Contents/Info.plist"
        info.parent.mkdir(parents=True)
        info.write_bytes(plistlib.dumps({"CFBundleIdentifier": "us.zoom.xos"}))
        for label, program in (
            ("com.trycua.lume", str(self.live)),
            ("us.zoom.ZoomDaemon", str(self.live)),  # its app is installed
            ("com.idvorkin.watchdog", str(self.live)),  # known
            ("com.vendor.gone", "/no/such/program"),  # stale, not rogue
            ("com.vendor.system", "/System"),
        ):
            (agents / f"{label}.plist").write_bytes(
                plistlib.dumps({"Label": label, "Program": program})
            )
        self.assertEqual(
            md_stale.rogue_launch_items((agents,), (apps,)),
            [
                StaleItem(
                    "rogue", f"{agents}/com.trycua.lume.plist", f"runs {self.live}"
                )
            ],
        )

    def test_cron_items(self) -> None:
        jobs = f"""# /no/such/comment
PATH=/usr/bin
0 10 * * * {self.live} >/tmp/x.log 2>&1
@daily /no/such/job
5 * * * * /usr/bin/true
"""
        self.assertEqual(
            [(i.kind, i.detail) for i in md_stale.cron_items(jobs)],
            [("rogue", f"cron runs {self.live}"), ("cron job", "missing /no/such/job")],
        )
        self.assertEqual(md_stale.cron_items(""), [])

    def test_leftover_files_match_the_bundle_id_only(self) -> None:
        for name in (
            "Caches/com.dead",
            "Caches/com.dead.ShipIt",
            "Caches/com.deadline",
            "Preferences/com.dead.plist",
        ):
            (self.dir / name).mkdir(parents=True)
        grants = [
            StaleItem("privacy grant", "com.dead", "Accessibility"),
            StaleItem("privacy grant", "/no/such/bin", "ListenEvent"),
        ]
        self.assertEqual(
            [
                str(Path(i.name).relative_to(self.dir))
                for i in md_stale.leftover_files(grants, self.dir)
            ],
            ["Caches/com.dead", "Caches/com.dead.ShipIt", "Preferences/com.dead.plist"],
        )

    def test_real_program_looks_through_interpreters(self) -> None:
        for args, expected in (
            ([], ""),
            (["/x/job", "-c"], "/x/job"),
            (["/bin/sh", "-c", "/x/job --now"], "/x/job"),
            (["/opt/homebrew/bin/python3", "-u", "/x/job.py"], "/x/job.py"),
            (["/bin/sh", "-c", "cd /x && ./job"], "/bin/sh"),
            (["/bin/sh", "-c", "echo it's"], "/bin/sh"),
        ):
            self.assertEqual(md_stale.real_program(args), expected, args)

    def test_a_script_behind_a_shell_is_judged_as_the_script(self) -> None:
        shell = ["/bin/sh", "-c"]
        gone = self.plist("a-gone", {"ProgramArguments": [*shell, "/no/such/job"]})
        self.plist("b-live", {"ProgramArguments": [*shell, str(self.live)]})
        vague = self.plist("c-vague", {"ProgramArguments": [*shell, "cd /x && ./y"]})
        self.assertEqual(
            [(i.name, i.detail) for i in md_stale.stale_launch_items((self.dir,))],
            [(gone, "missing /no/such/job")],
        )
        self.assertEqual(
            [i.detail for i in md_stale.rogue_launch_items((self.dir,), ())],
            [f"runs {self.live}", "runs /bin/sh"],
        )
        self.assertTrue(vague)

    def test_odd_plist_values_do_not_crash_the_check(self) -> None:
        self.plist("a-number", {"ProgramArguments": [5]})
        self.plist("b-string", {"ProgramArguments": "/bin/ls"})
        found = md_stale.stale_launch_items((self.dir,))
        self.assertEqual([i.detail for i in found], ["names no program"])
        self.assertEqual(md_stale.rogue_launch_items((self.dir,), ()), [])

    def test_homebrew_on_intel_is_owned_but_not_all_of_usr_local(self) -> None:
        self.assertTrue(md_stale.owned("/usr/local/opt/borders/bin/borders"))
        self.assertFalse(md_stale.owned("/usr/local/podman/helper"))

    def test_a_cron_job_is_named_by_its_program(self) -> None:
        jobs = f"0 10 * * * {self.live} >/tmp/x.log 2>&1"
        [finding] = stale_item_findings(
            HostFacts(stale_items=md_stale.cron_items(jobs))
        )
        self.assertIn("(cron: live)", finding.message)

    def test_a_check_that_could_not_run_is_a_note(self) -> None:
        [finding] = stale_item_findings(HostFacts(stale_unchecked=["privacy grants"]))
        self.assertEqual(finding.severity, "note")
        self.assertIn("privacy grants not checked", finding.message)

    def test_trash_counts_as_gone(self) -> None:
        trashed = self.dir / ".Trash" / "Old.app"
        trashed.mkdir(parents=True)
        self.assertTrue(md_stale.path_gone(str(trashed)))

    def test_login_items(self) -> None:
        reply = json.dumps([["Live", str(self.live)], ["Dead", None]])
        self.assertEqual(
            md_stale.stale_login_items(lambda _: reply),
            [StaleItem("login item", "Dead", "app is gone")],
        )
        self.assertIsNone(md_stale.stale_login_items(lambda _: ""))

    def test_grants(self) -> None:
        db = self.tcc(
            [
                ("com.live", 0, "kTCCServiceAccessibility", 2),
                ("com.dead", 0, "kTCCServiceAccessibility", 2),
                ("com.dead", 0, "kTCCServiceSystemPolicyAllFiles", 0),
                ("/no/such/bin", 1, "kTCCServiceListenEvent", 2),
                (str(self.live), 1, "kTCCServiceListenEvent", 2),
            ]
        )
        reply = json.dumps({"com.live": str(self.live), "com.dead": None})
        self.assertEqual(
            md_stale.stale_grants(lambda _: reply, db),
            [
                StaleItem("privacy grant", "/no/such/bin", "ListenEvent"),
                StaleItem("privacy grant", "com.dead", "Accessibility"),
                StaleItem("privacy denial", "com.dead", "SystemPolicyAllFiles"),
            ],
        )

    def test_grants_unknown_when_lookup_or_database_fails(self) -> None:
        db = self.tcc([("com.live", 0, "kTCCServiceAccessibility", 2)])
        self.assertIsNone(md_stale.stale_grants(lambda _: "", db))
        self.assertIsNone(md_stale.stale_grants(lambda _: "{}", self.dir / "none"))

    def test_finding_names_items_and_ignores_denials(self) -> None:
        denial = StaleItem("privacy denial", "com.dead", "Accessibility")
        self.assertEqual(stale_item_findings(HostFacts(stale_items=[denial])), [])
        grant = StaleItem("privacy grant", "com.dead", "Accessibility")
        [finding] = stale_item_findings(HostFacts(stale_items=[denial, grant]))
        self.assertEqual(finding.severity, "warn")
        self.assertIn("1 leftover", finding.message)
        self.assertIn("com.dead", finding.message)

    def test_rogue_has_its_own_finding(self) -> None:
        rogue = StaleItem("rogue", "/L/com.trycua.lume.plist", "runs /x/lume")
        [finding] = stale_item_findings(HostFacts(stale_items=[rogue]))
        self.assertEqual(finding.severity, "warn")
        self.assertIn("com.trycua.lume.plist", finding.message)
        self.assertNotIn("deleted", finding.message)


if __name__ == "__main__":
    unittest.main()
