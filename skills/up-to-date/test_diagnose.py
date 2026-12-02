#!/usr/bin/env python3
"""Unit tests for diagnose.py pure functions.

Run with: python3 -m unittest test_diagnose.py
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# sys.path setup for sibling module imports lives in conftest.py —
# `unittest discover` adds the start dir automatically; pytest and
# pyright rely on the conftest shim.
import diagnose
from diagnose import (
    CherryAnalysis,
    MachineInfo,
    Remote,
    WorktreeRef,
    check_post_up_to_date,
    check_shared_claude_md,
    classify_dev_machine,
    classify_machine,
    classify_remotes,
    compute_slot_action,
    gh_pr_list_merged_heads,
    is_fork_url,
    is_patch_absorbed,
    parse_cherry_status,
    parse_left_right_count,
    parse_remotes,
    parse_symbolic_ref_output,
    parse_worktree_list,
    path_is_within,
    resolve_chop_root,
)

FORK_ORGS = ["idvorkin-ai-tools"]
CANONICAL_ORGS = ["idvorkin", "idvorkin-ai-tools"]


class TestParseRemotes(unittest.TestCase):
    def test_single_remote_dedups_fetch_and_push(self) -> None:
        raw = (
            "origin\tgit@github.com:idvorkin/chop.git (fetch)\n"
            "origin\tgit@github.com:idvorkin/chop.git (push)\n"
        )
        self.assertEqual(
            parse_remotes(raw),
            [Remote("origin", "git@github.com:idvorkin/chop.git")],
        )

    def test_two_remotes(self) -> None:
        raw = (
            "origin\tgit@github.com:idvorkin-ai-tools/chop.git (fetch)\n"
            "origin\tgit@github.com:idvorkin-ai-tools/chop.git (push)\n"
            "upstream\tgit@github.com:idvorkin/chop.git (fetch)\n"
            "upstream\tgit@github.com:idvorkin/chop.git (push)\n"
        )
        result = parse_remotes(raw)
        self.assertEqual(len(result), 2)
        self.assertIn(
            Remote("origin", "git@github.com:idvorkin-ai-tools/chop.git"), result
        )
        self.assertIn(Remote("upstream", "git@github.com:idvorkin/chop.git"), result)

    def test_empty_output(self) -> None:
        self.assertEqual(parse_remotes(""), [])


class TestIsForkUrl(unittest.TestCase):
    def test_ssh_url_matches(self) -> None:
        self.assertTrue(
            is_fork_url("git@github.com:idvorkin-ai-tools/foo.git", FORK_ORGS)
        )

    def test_https_url_matches(self) -> None:
        self.assertTrue(
            is_fork_url("https://github.com/idvorkin-ai-tools/foo", FORK_ORGS)
        )

    def test_non_fork_does_not_match(self) -> None:
        self.assertFalse(is_fork_url("git@github.com:idvorkin/foo.git", FORK_ORGS))

    def test_substring_does_not_false_match(self) -> None:
        # A user org named "idvorkin" should NOT match fork org "idvorkin-ai-tools"
        self.assertFalse(
            is_fork_url(
                "git@github.com:idvorkin/idvorkin-ai-tools-plugin.git", FORK_ORGS
            )
        )


class TestClassifyRemotes(unittest.TestCase):
    def test_single_canonical_origin_is_clean(self) -> None:
        remotes = [Remote("origin", "git@github.com:idvorkin/foo.git")]
        result = classify_remotes(remotes, FORK_ORGS, CANONICAL_ORGS)
        self.assertEqual(result.source, "origin")
        self.assertFalse(result.is_fork_workflow)
        self.assertEqual(result.issues, [])

    def test_canonical_ai_tools_origin_without_upstream_is_clean(self) -> None:
        # `idvorkin-ai-tools` hosts canonical repos (e.g. stack-picker-2).
        # A lone origin there must NOT be flagged fork_without_canonical.
        remotes = [
            Remote("origin", "git@github.com:idvorkin-ai-tools/stack-picker-2.git")
        ]
        result = classify_remotes(remotes, FORK_ORGS, CANONICAL_ORGS)
        kinds = [i.kind for i in result.issues]
        self.assertNotIn("fork_without_canonical", kinds)
        self.assertEqual(result.issues, [])
        self.assertFalse(result.is_fork_workflow)

    def test_proper_fork_workflow_is_clean(self) -> None:
        remotes = [
            Remote("origin", "git@github.com:idvorkin-ai-tools/foo.git"),
            Remote("upstream", "git@github.com:idvorkin/foo.git"),
        ]
        result = classify_remotes(remotes, FORK_ORGS, CANONICAL_ORGS)
        self.assertEqual(result.source, "upstream")
        self.assertTrue(result.is_fork_workflow)
        self.assertEqual(result.issues, [])

    def test_non_standard_remote_name_flagged(self) -> None:
        remotes = [
            Remote("origin", "git@github.com:idvorkin/foo.git"),
            Remote("fork", "git@github.com:idvorkin-ai-tools/foo.git"),
        ]
        result = classify_remotes(remotes, FORK_ORGS, CANONICAL_ORGS)
        kinds = [i.kind for i in result.issues]
        self.assertIn("non_standard_name", kinds)

    def test_swapped_remotes_flagged(self) -> None:
        # origin points at canonical; upstream points at fork — backwards
        remotes = [
            Remote("origin", "git@github.com:idvorkin/foo.git"),
            Remote("upstream", "git@github.com:idvorkin-ai-tools/foo.git"),
        ]
        result = classify_remotes(remotes, FORK_ORGS, CANONICAL_ORGS)
        kinds = [i.kind for i in result.issues]
        self.assertIn("swapped_remotes", kinds)

    def test_lone_fork_in_non_canonical_org_still_flagged(self) -> None:
        # Genuine lone fork: the org hosts forks only (not canonical repos),
        # and no canonical remote exists to PR against.
        remotes = [Remote("origin", "git@github.com:someuser-forks/foo.git")]
        result = classify_remotes(remotes, ["someuser-forks"], CANONICAL_ORGS)
        kinds = [i.kind for i in result.issues]
        self.assertIn("fork_without_canonical", kinds)

    def test_issue_includes_fix_command(self) -> None:
        remotes = [
            Remote("origin", "git@github.com:idvorkin/foo.git"),
            Remote("upstream", "git@github.com:idvorkin-ai-tools/foo.git"),
        ]
        result = classify_remotes(remotes, FORK_ORGS, CANONICAL_ORGS)
        for issue in result.issues:
            self.assertTrue(issue.fix, f"issue {issue.kind} missing fix command")


class TestParseCherryStatus(unittest.TestCase):
    def test_splits_unique_and_equivalent_commits(self) -> None:
        raw = (
            "- 1234567 already upstream under different sha\n"
            "+ 89abcde follow-up work still missing upstream\n"
        )
        self.assertEqual(
            parse_cherry_status(raw),
            CherryAnalysis(
                unique_commits=["89abcde follow-up work still missing upstream"],
                equivalent_commits=["1234567 already upstream under different sha"],
            ),
        )

    def test_empty_output(self) -> None:
        self.assertEqual(
            parse_cherry_status(""),
            CherryAnalysis(unique_commits=[], equivalent_commits=[]),
        )


class TestParseLeftRightCount(unittest.TestCase):
    def test_parses_tab_separated_counts(self) -> None:
        self.assertEqual(parse_left_right_count("3\t7"), (3, 7))

    def test_invalid_output_returns_none(self) -> None:
        self.assertIsNone(parse_left_right_count("nonsense"))


class TestParseWorktreeList(unittest.TestCase):
    def test_empty_input(self) -> None:
        self.assertEqual(parse_worktree_list(""), [])

    def test_primary_only(self) -> None:
        raw = "worktree /home/user/repo\nHEAD abc123def456\nbranch refs/heads/main\n"
        self.assertEqual(
            parse_worktree_list(raw),
            [WorktreeRef(path="/home/user/repo", branch="main")],
        )

    def test_primary_plus_linked(self) -> None:
        raw = (
            "worktree /home/user/repo\n"
            "HEAD abc123\n"
            "branch refs/heads/main\n"
            "\n"
            "worktree /home/user/repo/.worktrees/feature-1\n"
            "HEAD def456\n"
            "branch refs/heads/delegated/feature-1\n"
            "\n"
            "worktree /home/user/repo/.worktrees/feature-2\n"
            "HEAD ghi789\n"
            "branch refs/heads/delegated/feature-2\n"
        )
        self.assertEqual(
            parse_worktree_list(raw),
            [
                WorktreeRef(path="/home/user/repo", branch="main"),
                WorktreeRef(
                    path="/home/user/repo/.worktrees/feature-1",
                    branch="delegated/feature-1",
                ),
                WorktreeRef(
                    path="/home/user/repo/.worktrees/feature-2",
                    branch="delegated/feature-2",
                ),
            ],
        )

    def test_skips_detached_worktree(self) -> None:
        # Detached worktrees have no `branch` line — they should not appear
        # in the output since there's nothing to prune.
        raw = (
            "worktree /home/user/repo\n"
            "HEAD abc123\n"
            "branch refs/heads/main\n"
            "\n"
            "worktree /home/user/repo/.worktrees/detached\n"
            "HEAD def456\n"
            "detached\n"
        )
        self.assertEqual(
            parse_worktree_list(raw),
            [WorktreeRef(path="/home/user/repo", branch="main")],
        )

    def test_skips_bare_worktree(self) -> None:
        # Bare worktrees have a `bare` marker instead of `HEAD`/`branch`.
        raw = (
            "worktree /home/user/repo.git\n"
            "bare\n"
            "\n"
            "worktree /home/user/repo\n"
            "HEAD abc123\n"
            "branch refs/heads/main\n"
        )
        self.assertEqual(
            parse_worktree_list(raw),
            [WorktreeRef(path="/home/user/repo", branch="main")],
        )

    def test_preserves_order(self) -> None:
        # Primary-first ordering matters — caller relies on index 0 being primary.
        raw = (
            "worktree /primary\n"
            "HEAD aaa\n"
            "branch refs/heads/main\n"
            "\n"
            "worktree /linked\n"
            "HEAD bbb\n"
            "branch refs/heads/feature\n"
        )
        result = parse_worktree_list(raw)
        self.assertEqual(result[0].path, "/primary")
        self.assertEqual(result[1].path, "/linked")

    def test_path_with_spaces_preserved(self) -> None:
        # `git worktree list --porcelain` doesn't quote paths — spaces are
        # preserved literally. Parser must take everything after "worktree ".
        raw = "worktree /home/user/my project\nHEAD abc123\nbranch refs/heads/main\n"
        self.assertEqual(
            parse_worktree_list(raw),
            [WorktreeRef(path="/home/user/my project", branch="main")],
        )

    def test_branch_refs_heads_prefix_stripped(self) -> None:
        raw = "worktree /repo\nHEAD abc\nbranch refs/heads/nested/feature-name\n"
        self.assertEqual(
            parse_worktree_list(raw)[0].branch,
            "nested/feature-name",
        )


class TestParseSymbolicRefOutput(unittest.TestCase):
    def test_origin_main(self) -> None:
        self.assertEqual(
            parse_symbolic_ref_output("refs/remotes/origin/main", "origin"),
            "main",
        )

    def test_upstream_master(self) -> None:
        self.assertEqual(
            parse_symbolic_ref_output("refs/remotes/upstream/master", "upstream"),
            "master",
        )

    def test_trailing_newline_stripped(self) -> None:
        self.assertEqual(
            parse_symbolic_ref_output("refs/remotes/origin/develop\n", "origin"),
            "develop",
        )

    def test_wrong_src_returns_none(self) -> None:
        # If the ref belongs to a different remote, parser must not match.
        self.assertIsNone(
            parse_symbolic_ref_output("refs/remotes/upstream/main", "origin")
        )

    def test_missing_prefix_returns_none(self) -> None:
        self.assertIsNone(parse_symbolic_ref_output("refs/heads/main", "origin"))

    def test_empty_branch_returns_none(self) -> None:
        # Defensive: if stripping the prefix leaves an empty string, return None.
        self.assertIsNone(parse_symbolic_ref_output("refs/remotes/origin/", "origin"))


class TestClassifyMachine(unittest.TestCase):
    def test_darwin_with_mac_ver(self) -> None:
        machine, reasons = classify_machine(
            system="Darwin",
            mac_ver_nonempty=True,
            home_developer_exists=False,
        )
        self.assertEqual(machine, "mac")
        self.assertTrue(any("Darwin" in r for r in reasons))

    def test_darwin_without_mac_ver_is_unknown(self) -> None:
        # Defensive: platform.mac_ver()[0] being empty on Darwin is an
        # edge case we'd rather flag than silently misclassify.
        machine, _ = classify_machine(
            system="Darwin",
            mac_ver_nonempty=False,
            home_developer_exists=False,
        )
        self.assertEqual(machine, "unknown")

    def test_linux_with_home_developer_is_orbstack_dev(self) -> None:
        machine, reasons = classify_machine(
            system="Linux",
            mac_ver_nonempty=False,
            home_developer_exists=True,
        )
        self.assertEqual(machine, "orbstack-dev")
        self.assertTrue(any("/home/developer" in r for r in reasons))

    def test_linux_without_home_developer_is_unknown(self) -> None:
        machine, _ = classify_machine(
            system="Linux",
            mac_ver_nonempty=False,
            home_developer_exists=False,
        )
        self.assertEqual(machine, "unknown")

    def test_unknown_system(self) -> None:
        machine, reasons = classify_machine(
            system="FreeBSD",
            mac_ver_nonempty=False,
            home_developer_exists=False,
        )
        self.assertEqual(machine, "unknown")
        self.assertTrue(any("FreeBSD" in r for r in reasons))


class TestClassifyDevMachine(unittest.TestCase):
    def test_both_conditions_true(self) -> None:
        dev, reasons = classify_dev_machine(tailscale_present=True, hostname="c-5004")
        self.assertTrue(dev)
        self.assertTrue(any("hostname=c-5004" in r for r in reasons))

    def test_tailscale_missing(self) -> None:
        dev, _ = classify_dev_machine(tailscale_present=False, hostname="c-5004")
        self.assertFalse(dev)

    def test_hostname_does_not_match(self) -> None:
        # Mac with Tailscale installed but human hostname: not a dev machine.
        dev, _ = classify_dev_machine(tailscale_present=True, hostname="igor-mbp")
        self.assertFalse(dev)

    def test_neither_condition(self) -> None:
        dev, _ = classify_dev_machine(tailscale_present=False, hostname="other-host")
        self.assertFalse(dev)

    def test_hostname_case_insensitive(self) -> None:
        dev, _ = classify_dev_machine(tailscale_present=True, hostname="C-5004")
        self.assertTrue(dev)


class TestResolveChopRoot(unittest.TestCase):
    def _make_chop_checkout(self, parent: Path, name: str = "chop-conventions") -> Path:
        root = parent / name
        (root / "claude-md").mkdir(parents=True)
        (root / "claude-md" / "global.md").write_text("# global", encoding="utf-8")
        return root

    def test_env_var_set_and_valid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            chop = self._make_chop_checkout(Path(td))
            home = Path(td) / "fake-home"
            home.mkdir()
            result = resolve_chop_root({"CHOP_CONVENTIONS_ROOT": str(chop)}, home)
            self.assertEqual(result, chop)

    def test_env_var_set_but_path_missing(self) -> None:
        # Env var set to nonsense → fall through to home fallback.
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            fallback = self._make_chop_checkout(home / "gits")
            (home / "gits").resolve()  # ensure parent stat-able
            result = resolve_chop_root(
                {"CHOP_CONVENTIONS_ROOT": "/nonexistent/path"}, home
            )
            self.assertEqual(result, fallback)

    def test_env_var_unset_fallback_valid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            fallback = self._make_chop_checkout(home / "gits")
            result = resolve_chop_root({}, home)
            self.assertEqual(result, fallback)

    def test_env_var_unset_fallback_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            result = resolve_chop_root({}, home)
            self.assertIsNone(result)

    def test_env_var_points_at_dir_without_global_md(self) -> None:
        # Directory exists but lacks `claude-md/global.md` → rejected.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "empty-repo"
            root.mkdir()
            home = Path(td) / "home"
            home.mkdir()
            result = resolve_chop_root({"CHOP_CONVENTIONS_ROOT": str(root)}, home)
            self.assertIsNone(result)


class TestCheckSharedClaudeMd(unittest.TestCase):
    def _setup(
        self,
        td: str,
        enabled: bool = False,
        machine: str = "orbstack-dev",
        dev_machine: bool = True,
    ) -> tuple[Path, Path, MachineInfo]:
        chop = Path(td) / "chop-conventions"
        (chop / "claude-md" / "machines").mkdir(parents=True)
        (chop / "claude-md" / "global.md").write_text("# global", encoding="utf-8")
        (chop / "claude-md" / "dev-machine.md").write_text(
            "# dev-machine", encoding="utf-8"
        )
        (chop / "claude-md" / "machines" / f"{machine}.md").write_text(
            f"# {machine}", encoding="utf-8"
        )
        home = Path(td) / "home"
        (home / ".claude" / "claude-md").mkdir(parents=True)
        if enabled:
            (home / ".claude" / "claude-md" / ".enabled").touch()
        info = MachineInfo(machine=machine, dev_machine=dev_machine, reasons=[])
        return chop, home, info

    def test_enabled_false_zero_actions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            chop, home, info = self._setup(td, enabled=False)
            block, errors = check_shared_claude_md(chop, home, False, info)
            self.assertEqual(block["actions"], [])
            self.assertEqual(errors, [])

    def test_enabled_true_no_symlinks_three_create_actions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            chop, home, info = self._setup(td, enabled=True)
            block, errors = check_shared_claude_md(chop, home, True, info)
            kinds = [a["kind"] for a in block["actions"]]
            slots = [a["slot"] for a in block["actions"]]
            self.assertEqual(set(kinds), {"create_symlink"})
            self.assertEqual(set(slots), {"global", "machine", "dev_machine"})
            self.assertEqual(errors, [])

    def test_correct_symlinks_empty_actions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            chop, home, info = self._setup(td, enabled=True)
            cm_home = home / ".claude" / "claude-md"
            (cm_home / "global.md").symlink_to(chop / "claude-md" / "global.md")
            (cm_home / "machine.md").symlink_to(
                chop / "claude-md" / "machines" / "orbstack-dev.md"
            )
            (cm_home / "dev-machine.md").symlink_to(
                chop / "claude-md" / "dev-machine.md"
            )
            block, _ = check_shared_claude_md(chop, home, True, info)
            self.assertEqual(block["actions"], [])
            for slot in ("global", "machine", "dev_machine"):
                self.assertFalse(block["actual"][slot]["drift"])

    def test_stale_machine_symlink_replace_action(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            chop, home, info = self._setup(td, enabled=True, machine="orbstack-dev")
            # Point machine at the wrong file (e.g. mac).
            (chop / "claude-md" / "machines" / "mac.md").write_text(
                "# mac", encoding="utf-8"
            )
            cm_home = home / ".claude" / "claude-md"
            (cm_home / "machine.md").symlink_to(
                chop / "claude-md" / "machines" / "mac.md"
            )
            block, _ = check_shared_claude_md(chop, home, True, info)
            kinds_by_slot = {a["slot"]: a["kind"] for a in block["actions"]}
            self.assertEqual(kinds_by_slot["machine"], "replace_stale_symlink")

    def test_real_file_at_slot_reports_user_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            chop, home, info = self._setup(td, enabled=True)
            cm_home = home / ".claude" / "claude-md"
            (cm_home / "global.md").write_text("my own rules", encoding="utf-8")
            block, _ = check_shared_claude_md(chop, home, True, info)
            kinds_by_slot = {a["slot"]: a["kind"] for a in block["actions"]}
            self.assertEqual(kinds_by_slot["global"], "report_user_file")

    def test_dev_machine_slot_obsolete_when_not_dev(self) -> None:
        # Machine went dev → non-dev: dev_machine symlink should be
        # surfaced as removable but not auto-removed.
        with tempfile.TemporaryDirectory() as td:
            chop, home, info = self._setup(td, enabled=True, dev_machine=False)
            cm_home = home / ".claude" / "claude-md"
            (cm_home / "dev-machine.md").symlink_to(
                chop / "claude-md" / "dev-machine.md"
            )
            block, _ = check_shared_claude_md(chop, home, True, info)
            kinds_by_slot = {a["slot"]: a["kind"] for a in block["actions"]}
            self.assertEqual(kinds_by_slot["dev_machine"], "remove_obsolete_symlink")

    def test_partial_installation(self) -> None:
        # Only global symlinked; machine + dev_machine missing.
        with tempfile.TemporaryDirectory() as td:
            chop, home, info = self._setup(td, enabled=True)
            cm_home = home / ".claude" / "claude-md"
            (cm_home / "global.md").symlink_to(chop / "claude-md" / "global.md")
            block, _ = check_shared_claude_md(chop, home, True, info)
            kinds_by_slot = {a["slot"]: a["kind"] for a in block["actions"]}
            self.assertNotIn("global", kinds_by_slot)
            self.assertEqual(kinds_by_slot["machine"], "create_symlink")
            self.assertEqual(kinds_by_slot["dev_machine"], "create_symlink")

    def test_claude_md_dir_is_symlink_errors_and_no_actions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            chop = Path(td) / "chop-conventions"
            (chop / "claude-md" / "machines").mkdir(parents=True)
            (chop / "claude-md" / "global.md").write_text("g", encoding="utf-8")
            (chop / "claude-md" / "dev-machine.md").write_text("d", encoding="utf-8")
            (chop / "claude-md" / "machines" / "orbstack-dev.md").write_text(
                "o", encoding="utf-8"
            )
            home = Path(td) / "home"
            (home / ".claude").mkdir(parents=True)
            # Replace ~/.claude/claude-md with a symlink — refuse.
            target = Path(td) / "hostile"
            target.mkdir()
            (home / ".claude" / "claude-md").symlink_to(target)
            info = MachineInfo(machine="orbstack-dev", dev_machine=True, reasons=[])
            _, errors = check_shared_claude_md(chop, home, True, info)
            self.assertTrue(
                any(e.get("code") == "claude_md_dir_is_symlink" for e in errors)
            )


class TestComputeSlotAction(unittest.TestCase):
    def _expected(self, should_install: bool = True) -> dict:
        return {
            "path": "/home/x/.claude/claude-md/global.md",
            "target": "/repo/claude-md/global.md",
            "should_install": should_install,
        }

    def test_correct_symlink_emits_no_action(self) -> None:
        expected = self._expected()
        actual = {
            "exists": True,
            "is_symlink": True,
            "resolves_to": "/repo/claude-md/global.md",
        }
        self.assertIsNone(compute_slot_action("global", expected, actual))

    def test_missing_with_should_install_emits_create(self) -> None:
        expected = self._expected()
        actual = {"exists": False, "is_symlink": False, "resolves_to": None}
        action = compute_slot_action("global", expected, actual)
        assert action is not None
        self.assertEqual(action["kind"], "create_symlink")

    def test_missing_without_should_install_emits_nothing(self) -> None:
        expected = self._expected(should_install=False)
        actual = {"exists": False, "is_symlink": False, "resolves_to": None}
        self.assertIsNone(compute_slot_action("global", expected, actual))


class TestCheckPostUpToDate(unittest.TestCase):
    def test_no_repo_toplevel(self) -> None:
        path, errors = check_post_up_to_date(None)
        self.assertIsNone(path)
        self.assertEqual(errors, [])

    def test_hook_present(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / ".claude").mkdir()
            hook = repo / ".claude" / "post-up-to-date.md"
            hook.write_text("# hook", encoding="utf-8")
            path, errors = check_post_up_to_date(repo)
            self.assertEqual(path, str(hook))
            self.assertEqual(errors, [])

    def test_hook_absent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            path, errors = check_post_up_to_date(repo)
            self.assertIsNone(path)
            self.assertEqual(errors, [])

    def test_symlinked_hook_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / ".claude").mkdir()
            real = Path(td) / "elsewhere.md"
            real.write_text("# elsewhere", encoding="utf-8")
            hook = repo / ".claude" / "post-up-to-date.md"
            hook.symlink_to(real)
            path, errors = check_post_up_to_date(repo)
            self.assertIsNone(path)
            self.assertTrue(any(e.get("code") == "hook_is_symlink" for e in errors))

    def test_subdirectory_does_not_affect_resolution(self) -> None:
        # The function takes an already-resolved toplevel, so running it
        # with a toplevel that differs from cwd is the whole point.
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / ".claude").mkdir()
            hook = repo / ".claude" / "post-up-to-date.md"
            hook.write_text("# hook", encoding="utf-8")
            (repo / "subdir").mkdir()
            path, _ = check_post_up_to_date(repo)
            self.assertEqual(path, str(hook))


class TestRunDiagnoseChopRootUnresolved(unittest.TestCase):
    """Orchestrator invariant (spec §734-737):

    When `resolve_chop_root` returns None, `run_diagnose()` MUST
    (a) append a `{subsystem: "shared_claude_md", code:
    "chop_root_unresolved"}` entry to `errors[]` and (b) omit the
    `shared_claude_md` key entirely from the returned JSON — not
    emit an empty block.

    We exercise this via a subprocess invocation: a throwaway
    minimal git repo + bogus `CHOP_CONVENTIONS_ROOT` + throwaway
    HOME with no `~/gits/chop-conventions/`. That drives both
    resolver candidates to miss and `resolve_chop_root` returns
    None, exactly the condition under test.
    """

    DIAGNOSE_PATH = Path(__file__).parent / "diagnose.py"

    def test_chop_root_unresolved_omits_key_and_emits_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            fake_home = Path(td) / "fake-home"
            fake_home.mkdir()
            # Minimal git repo — runtime of `diagnose.py` shells out
            # to git, so it needs a repo to run against. Scrub GIT_*
            # env vars so a `GIT_DIR` set by pre-commit runners (prek)
            # doesn't redirect these subprocess calls into whichever
            # outer repo is running the hook — that silently pollutes
            # the host `.git/config` with `user.email = test@test` and
            # `core.worktree = <tempdir>` and wedges the whole repo.
            git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

            def _git(*args: str) -> None:
                subprocess.run(
                    ["git", *args],
                    cwd=repo,
                    check=True,
                    capture_output=True,
                    env=git_env,
                )

            _git("init", "-q")
            _git("config", "user.email", "test@test")
            _git("config", "user.name", "test")
            _git("config", "commit.gpgsign", "false")
            (repo / "README.md").write_text("# r", encoding="utf-8")
            _git("add", "README.md")
            _git("commit", "-q", "-m", "initial")

            # Build from the scrubbed git_env, NOT os.environ — inheriting
            # GIT_DIR / GIT_INDEX_FILE / GIT_WORK_TREE from a pre-commit
            # runner would redirect diagnose.py's child git calls
            # (including `git fetch --prune`) into the outer repo (#109).
            env = {
                **git_env,
                "CHOP_CONVENTIONS_ROOT": str(Path(td) / "nowhere"),
                "HOME": str(fake_home),
            }
            proc = subprocess.run(
                [sys.executable, str(self.DIAGNOSE_PATH)],
                cwd=repo,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)

            # Invariant 1: no `shared_claude_md` key at all.
            self.assertNotIn("shared_claude_md", data)

            # Invariant 2: errors[] carries the chop_root_unresolved
            # entry, tagged with the right subsystem+code.
            matches = [
                e
                for e in data["errors"]
                if isinstance(e, dict)
                and e.get("subsystem") == "shared_claude_md"
                and e.get("code") == "chop_root_unresolved"
            ]
            self.assertEqual(
                len(matches),
                1,
                f"expected exactly one chop_root_unresolved error, "
                f"got errors={data['errors']!r}",
            )


class TestRunDiagnoseForceAlignOnMain(unittest.TestCase):
    """Regression tests for can_force_align computed ON the default branch.

    diagnose.py discards the default branch from the parallel `git
    cherry` batch (it must stay out of the absorption audit), and a
    prior version then read HEAD's cherry result from that same batch —
    so on main the lookup always hit the empty fallback and
    `can_force_align` was True whenever main was ahead for ANY reason,
    including genuinely unique local commits. That granted destructive
    force-push license (SKILL.md: true only when every ahead commit is
    patch-equivalent upstream). The fix runs a dedicated `git cherry`
    call for HEAD when HEAD *is* the default branch.

    Exercised end-to-end via a subprocess invocation against a real
    throwaway origin repo + clone, like TestRunDiagnoseChopRootUnresolved.
    """

    DIAGNOSE_PATH = Path(__file__).parent / "diagnose.py"

    @staticmethod
    def _scrubbed_env() -> dict[str, str]:
        # Drop GIT_* vars a pre-commit runner may have set — otherwise
        # GIT_DIR / GIT_INDEX_FILE / GIT_WORK_TREE redirect every git
        # call below (and diagnose.py's child git calls) into the outer
        # repo running the hook (#109).
        return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def _git(self, cwd: Path, *args: str, env: dict[str, str]) -> None:
        subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, env=env
        )

    def _configure_identity(self, repo: Path, env: dict[str, str]) -> None:
        self._git(repo, "config", "user.email", "test@test", env=env)
        self._git(repo, "config", "user.name", "test", env=env)
        self._git(repo, "config", "commit.gpgsign", "false", env=env)

    def _setup_origin_and_clone(
        self, td: str, git_env: dict[str, str]
    ) -> tuple[Path, Path]:
        """Origin repo with one commit on `main`, plus a clone of it."""
        origin = Path(td) / "origin"
        local = Path(td) / "local"
        origin.mkdir()
        self._git(origin, "init", "-q", "-b", "main", env=git_env)
        self._configure_identity(origin, git_env)
        (origin / "README.md").write_text("# r\n", encoding="utf-8")
        self._git(origin, "add", "README.md", env=git_env)
        self._git(origin, "commit", "-q", "-m", "initial", env=git_env)
        subprocess.run(
            ["git", "clone", "-q", str(origin), str(local)],
            cwd=td,
            check=True,
            capture_output=True,
            env=git_env,
        )
        self._configure_identity(local, git_env)
        return origin, local

    def _commit_file(
        self,
        repo: Path,
        filename: str,
        content: str,
        message: str,
        git_env: dict[str, str],
    ) -> None:
        (repo / filename).write_text(content, encoding="utf-8")
        self._git(repo, "add", filename, env=git_env)
        self._git(repo, "commit", "-q", "-m", message, env=git_env)

    def _run_diagnose(self, local: Path, td: str, git_env: dict[str, str]) -> dict:
        fake_home = Path(td) / "fake-home"
        fake_home.mkdir(exist_ok=True)
        env = {
            **git_env,
            "CHOP_CONVENTIONS_ROOT": str(Path(td) / "nowhere"),
            "HOME": str(fake_home),
        }
        proc = subprocess.run(
            [sys.executable, str(self.DIAGNOSE_PATH)],
            cwd=local,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_unique_local_commit_on_main_blocks_force_align(self) -> None:
        """Main ahead with genuinely unique work → force-align forbidden."""
        with tempfile.TemporaryDirectory() as td:
            git_env = self._scrubbed_env()
            _, local = self._setup_origin_and_clone(td, git_env)
            self._commit_file(
                local, "feature.txt", "local-only work\n", "local-only work", git_env
            )

            branch = self._run_diagnose(local, td, git_env)["branch"]
            self.assertTrue(branch["is_main"])
            self.assertEqual(branch["ahead"], 1)
            self.assertFalse(
                branch["can_force_align"],
                "can_force_align must be False when main's ahead commit is "
                "unique local work — force-aligning would destroy it",
            )
            self.assertEqual(len(branch["ahead_patch_unique_commits"]), 1)
            self.assertEqual(branch["ahead_patch_equivalent_commits"], [])

    def test_patch_equivalent_commit_on_main_allows_force_align(self) -> None:
        """Main ahead only by a commit already upstream under a different
        SHA (same patch-id) → force-align loses no work and is allowed."""
        with tempfile.TemporaryDirectory() as td:
            git_env = self._scrubbed_env()
            origin, local = self._setup_origin_and_clone(td, git_env)
            # Land the identical change on both sides with different
            # commit messages → different SHAs, same patch-id.
            self._commit_file(
                local, "feature.txt", "shared change\n", "local copy", git_env
            )
            self._commit_file(
                origin, "feature.txt", "shared change\n", "upstream copy", git_env
            )

            branch = self._run_diagnose(local, td, git_env)["branch"]
            self.assertTrue(branch["is_main"])
            self.assertEqual(branch["ahead"], 1)
            self.assertTrue(branch["can_force_align"])
            self.assertEqual(branch["ahead_patch_unique_commits"], [])
            self.assertEqual(len(branch["ahead_patch_equivalent_commits"]), 1)


class TestIsPatchAbsorbed(unittest.TestCase):
    def test_none_is_not_absorbed(self) -> None:
        self.assertFalse(is_patch_absorbed(None))

    def test_no_commits_beyond_base_is_not_absorbed(self) -> None:
        """Empty `git cherry` output = nothing to prove absorption with."""
        self.assertFalse(
            is_patch_absorbed(CherryAnalysis(unique_commits=[], equivalent_commits=[]))
        )

    def test_only_equivalent_commits_is_absorbed(self) -> None:
        self.assertTrue(
            is_patch_absorbed(
                CherryAnalysis(unique_commits=[], equivalent_commits=["abc s"])
            )
        )

    def test_any_unique_commit_is_not_absorbed(self) -> None:
        self.assertFalse(
            is_patch_absorbed(
                CherryAnalysis(unique_commits=["def s"], equivalent_commits=["abc s"])
            )
        )


class TestPathIsWithin(unittest.TestCase):
    def test_same_and_nested_and_sibling(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td) / "wt"
            child = parent / "sub" / "dir"
            child.mkdir(parents=True)
            sibling = Path(td) / "wt-other"
            sibling.mkdir()
            self.assertTrue(path_is_within(parent, parent))
            self.assertTrue(path_is_within(child, parent))
            self.assertFalse(path_is_within(sibling, parent))
            self.assertFalse(path_is_within(parent, child))

    def test_symlinked_cwd_resolves(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td) / "wt"
            parent.mkdir()
            link = Path(td) / "link"
            link.symlink_to(parent)
            self.assertTrue(path_is_within(link, parent))


class TestRunDiagnoseWorktreeAbsorption(TestRunDiagnoseForceAlignOnMain):
    """A worktree must never be listed prunable just because its branch has
    no commits yet, nor when the caller is standing in it.

    Reuses the scratch origin+clone helpers; the inherited force-align
    tests are disabled below so they don't run twice.
    """

    test_unique_local_commit_on_main_blocks_force_align = None  # type: ignore[assignment]
    test_patch_equivalent_commit_on_main_allows_force_align = None  # type: ignore[assignment]

    def _worktree(self, data: dict, branch: str) -> dict:
        matches = [w for w in data["worktrees"] if w["branch"] == branch]
        self.assertEqual(len(matches), 1, data["worktrees"])
        return matches[0]

    def test_fresh_worktree_with_no_commits_is_not_absorbed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            git_env = self._scrubbed_env()
            _, local = self._setup_origin_and_clone(td, git_env)
            self._git(
                local,
                "worktree",
                "add",
                "-q",
                ".worktrees/fresh",
                "-b",
                "fresh",
                "origin/main",
                env=git_env,
            )
            # A plain branch with no commits gets the same treatment.
            self._git(local, "branch", "idle", "origin/main", env=git_env)

            data = self._run_diagnose(local, td, git_env)
            wt = self._worktree(data, "fresh")
            self.assertFalse(wt["is_primary"])
            self.assertFalse(wt["is_current"])
            self.assertFalse(
                wt["absorbed"],
                "a worktree whose branch has zero commits is new work, not "
                "absorbed work — auto-removing it destroys a fresh checkout",
            )
            self.assertNotIn("fresh", data["absorbable_branches"])
            self.assertNotIn("idle", data["absorbable_branches"])

    def test_patch_equivalent_worktree_is_absorbed_unless_caller_is_in_it(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            git_env = self._scrubbed_env()
            origin, local = self._setup_origin_and_clone(td, git_env)
            wt_path = local / ".worktrees" / "done"
            self._git(
                local,
                "worktree",
                "add",
                "-q",
                str(wt_path),
                "-b",
                "done",
                "origin/main",
                env=git_env,
            )
            self._configure_identity(wt_path, git_env)
            # Same change lands on both sides under different SHAs.
            self._commit_file(wt_path, "f.txt", "shared\n", "local copy", git_env)
            self._commit_file(origin, "f.txt", "shared\n", "upstream copy", git_env)

            # From the primary: genuinely absorbed, so prunable.
            data = self._run_diagnose(local, td, git_env)
            wt = self._worktree(data, "done")
            self.assertTrue(wt["absorbed"])
            self.assertFalse(wt["is_current"])
            self.assertIn("done", data["absorbable_branches"])

            # From inside the worktree (a subdirectory, to exercise path
            # containment): the caller's own cwd is never prunable.
            sub = wt_path / "sub"
            sub.mkdir()
            data = self._run_diagnose(sub, td, git_env)
            wt = self._worktree(data, "done")
            self.assertTrue(wt["is_current"])
            self.assertFalse(wt["absorbed"])
            self.assertNotIn("done", data["absorbable_branches"])


class TestGhPrListMergedHeads(unittest.TestCase):
    """Unit tests for the squash-merge absorption fallback.

    `gh_pr_list_merged_heads` calls `gh pr list --state merged` and
    returns a `{headRefName: headRefOid}` dict. The OID lets callers
    detect branches that have advanced past the PR-merge point (post-
    merge work). We stub `diagnose._run` so no real `gh` process fires.
    """

    def _stub_run(self, stdout: str = "", returncode: int = 0):
        def fake_run(cmd, check=True):  # noqa: ARG001  (check is for signature parity)
            _ = check
            return subprocess.CompletedProcess(
                args=cmd, returncode=returncode, stdout=stdout, stderr=""
            )

        return fake_run

    def test_returns_name_to_oid_mapping_on_success(self) -> None:
        payload = json.dumps(
            [
                {"headRefName": "feat/a", "headRefOid": "aaa111"},
                {"headRefName": "fix/b", "headRefOid": "bbb222"},
                {"headRefName": "delegated/c", "headRefOid": "ccc333"},
            ]
        )
        original = diagnose._run
        diagnose._run = self._stub_run(stdout=payload)
        try:
            result = gh_pr_list_merged_heads()
        finally:
            diagnose._run = original
        self.assertEqual(
            result,
            {"feat/a": "aaa111", "fix/b": "bbb222", "delegated/c": "ccc333"},
        )

    def test_duplicate_headRefName_keeps_first_occurrence(self) -> None:
        """Newest-first ordering: the most recently-merged PR wins."""
        payload = json.dumps(
            [
                {"headRefName": "dup", "headRefOid": "newer"},
                {"headRefName": "dup", "headRefOid": "older"},
            ]
        )
        original = diagnose._run
        diagnose._run = self._stub_run(stdout=payload)
        try:
            result = gh_pr_list_merged_heads()
        finally:
            diagnose._run = original
        self.assertEqual(result, {"dup": "newer"})

    def test_nonzero_returncode_returns_empty(self) -> None:
        original = diagnose._run
        diagnose._run = self._stub_run(stdout="", returncode=1)
        try:
            result = gh_pr_list_merged_heads()
        finally:
            diagnose._run = original
        self.assertEqual(result, {})

    def test_malformed_json_returns_empty(self) -> None:
        original = diagnose._run
        diagnose._run = self._stub_run(stdout="not-json")
        try:
            result = gh_pr_list_merged_heads()
        finally:
            diagnose._run = original
        self.assertEqual(result, {})

    def test_non_list_json_returns_empty(self) -> None:
        """Defensive: if gh's JSON shape changes (e.g. error object), fail closed."""
        original = diagnose._run
        diagnose._run = self._stub_run(stdout=json.dumps({"message": "oops"}))
        try:
            result = gh_pr_list_merged_heads()
        finally:
            diagnose._run = original
        self.assertEqual(result, {})

    def test_entries_missing_name_or_oid_are_skipped(self) -> None:
        payload = json.dumps(
            [
                {"headRefName": "kept", "headRefOid": "sha1"},
                {"other": "skip"},
                {"headRefName": "also-kept", "headRefOid": "sha2"},
                {"headRefName": "name-only"},  # no oid
                {"headRefOid": "oid-only"},  # no name
            ]
        )
        original = diagnose._run
        diagnose._run = self._stub_run(stdout=payload)
        try:
            result = gh_pr_list_merged_heads()
        finally:
            diagnose._run = original
        self.assertEqual(result, {"kept": "sha1", "also-kept": "sha2"})


if __name__ == "__main__":
    unittest.main()


class TestPlanClaudePlugins(unittest.TestCase):
    MANIFEST = {
        "marketplaces": {
            "pm-skills": "deanpeters/Product-Manager-Skills",
            "official": "anthropics/claude-plugins-official",
        },
        "plugins": ["user-story@pm-skills", "pyright-lsp@official"],
    }

    def test_everything_installed_is_up_to_date(self) -> None:
        block = diagnose.plan_claude_plugins(
            self.MANIFEST,
            {"pm-skills": {}, "official": {}},
            {"plugins": {"user-story@pm-skills": [], "pyright-lsp@official": []}},
        )
        self.assertTrue(block["up_to_date"])
        self.assertEqual(block["missing_marketplaces"], [])
        self.assertEqual(block["missing_plugins"], [])

    def test_missing_marketplace_and_plugin_get_commands(self) -> None:
        block = diagnose.plan_claude_plugins(
            self.MANIFEST, {"official": {}}, {"plugins": {"pyright-lsp@official": []}}
        )
        self.assertFalse(block["up_to_date"])
        self.assertEqual(
            block["missing_marketplaces"],
            [
                {
                    "name": "pm-skills",
                    "source": "deanpeters/Product-Manager-Skills",
                    "command": "claude plugin marketplace add deanpeters/Product-Manager-Skills",
                }
            ],
        )
        self.assertEqual(
            block["missing_plugins"],
            [
                {
                    "plugin": "user-story@pm-skills",
                    "command": "claude plugin install -y user-story@pm-skills",
                }
            ],
        )

    def test_plugin_whose_marketplace_is_not_in_manifest_is_flagged(self) -> None:
        manifest = {"marketplaces": {}, "plugins": ["thing@nowhere"]}
        block = diagnose.plan_claude_plugins(manifest, {}, {})
        self.assertEqual(
            block["plugins_without_manifest_marketplace"], ["thing@nowhere"]
        )

    def test_empty_registries_mean_everything_missing(self) -> None:
        block = diagnose.plan_claude_plugins(self.MANIFEST, {}, {})
        self.assertEqual(len(block["missing_marketplaces"]), 2)
        self.assertEqual(len(block["missing_plugins"]), 2)
