#!/usr/bin/env python3
"""Unit tests for prepare_dispatch.py pure functions + dry-run orchestration.

Run with: python3 -m unittest test_prepare_dispatch

Typer is NOT imported anywhere in this file — the helper's CLI is wired up
in `_build_app()` which lives behind the `if __name__ == "__main__":`
guard. Tests exercise pure functions directly and drive the orchestrator
through a stubbed subprocess layer.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

# (matcher over git args, returncode, stdout, stderr) per fake `_git` call.
type ArgsMatcher = Callable[[tuple[str, ...]], bool]
type GitScript = list[tuple[ArgsMatcher, int, str, str]]

# Ensure the sibling module is importable when invoked via
# `python3 -m unittest` from the skill directory. `unittest discover`
# already puts the start dir on sys.path; the insert below is for
# pytest + pyright parity without adding a conftest.py to the staging set.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import prepare_dispatch  # noqa: E402 — sibling import after sys.path shim above
from prepare_dispatch import (  # noqa: E402 — sibling import after sys.path shim above
    choose_base,
    choose_default_branch,
    find_newest_jsonl,
    parse_repo_slug,
    resolve_session_log,
    resolve_target_path,
    resolve_unique_slug,
    sanitize_slug,
    session_log_hash_of,
    timestamp_slug,
)


class TestSanitizeSlug(unittest.TestCase):
    def test_ascii_passthrough(self) -> None:
        self.assertEqual(sanitize_slug("fix-typo"), "fix-typo")

    def test_lowercasing(self) -> None:
        self.assertEqual(sanitize_slug("Fix-Typo"), "fix-typo")

    def test_non_alnum_collapsed(self) -> None:
        self.assertEqual(sanitize_slug("add  fancy_feature!!"), "add-fancy-feature")

    def test_leading_and_trailing_stripped(self) -> None:
        self.assertEqual(sanitize_slug("--leading--trailing--"), "leading-trailing")

    def test_length_cap_at_40_with_trailing_dash_stripped(self) -> None:
        # Build an input that, after sanitization, puts a `-` exactly at position 40
        # so truncation leaves a trailing dash to strip.
        raw = (
            "a" * 39 + " " + "b" * 10
        )  # -> "aaaa...a-bbbb...b", cut to 40 = "aaaa...a-"
        out = sanitize_slug(raw)
        self.assertIsNotNone(out)
        assert out is not None  # narrowing for type-checkers
        self.assertLessEqual(len(out), 40)
        self.assertFalse(out.endswith("-"))

    def test_empty_input_returns_none(self) -> None:
        self.assertIsNone(sanitize_slug(""))

    def test_pure_punctuation_returns_none(self) -> None:
        self.assertIsNone(sanitize_slug("!!!---???"))

    def test_non_ascii_returns_none(self) -> None:
        # Greek/Japanese characters don't survive step 2.
        self.assertIsNone(sanitize_slug("αβγ 日本語"))


class TestTimestampSlug(unittest.TestCase):
    def test_format(self) -> None:
        import datetime

        now = datetime.datetime(2026, 4, 17, 9, 30, 0)
        self.assertEqual(timestamp_slug(now), "task-20260417-093000")


class TestResolveUniqueSlug(unittest.TestCase):
    def test_clean(self) -> None:
        self.assertEqual(
            resolve_unique_slug("fix-thing", ref_exists=lambda _: False),
            "fix-thing",
        )

    def test_one_existing_suffix_2(self) -> None:
        def fake(s: str) -> bool:
            return s == "fix-thing"

        self.assertEqual(resolve_unique_slug("fix-thing", fake), "fix-thing-2")

    def test_eight_existing_hits_limit_then_timestamp(self) -> None:
        import datetime

        # -2..-9 all taken (8 entries) plus the base — falls through to timestamp.
        taken = {"fix-thing"} | {f"fix-thing-{i}" for i in range(2, 10)}

        now = datetime.datetime(2026, 4, 17, 9, 30, 0)
        out = resolve_unique_slug("fix-thing", lambda s: s in taken, now=now)
        self.assertEqual(out, "task-20260417-093000")

    def test_gap_in_middle_picks_lowest_free(self) -> None:
        taken = {"fix-thing", "fix-thing-2", "fix-thing-4"}
        self.assertEqual(
            resolve_unique_slug("fix-thing", lambda s: s in taken),
            "fix-thing-3",
        )


class TestChooseDefaultBranch(unittest.TestCase):
    def test_symbolic_ref_present(self) -> None:
        self.assertEqual(choose_default_branch("origin/main", None), "main")

    def test_symbolic_ref_without_prefix(self) -> None:
        self.assertEqual(choose_default_branch("trunk", None), "trunk")

    def test_falls_through_to_gh(self) -> None:
        self.assertEqual(choose_default_branch(None, "master"), "master")

    def test_falls_through_to_main(self) -> None:
        self.assertEqual(choose_default_branch(None, None), "main")

    def test_empty_symbolic_ref_falls_through(self) -> None:
        self.assertEqual(choose_default_branch("", "trunk"), "trunk")

    def test_whitespace_only_gh_falls_through_to_main(self) -> None:
        self.assertEqual(choose_default_branch(None, "   "), "main")


class TestChooseBase(unittest.TestCase):
    def test_upstream_preferred_when_reachable(self) -> None:
        self.assertEqual(
            choose_base("main", upstream_has_ref=True), ("upstream", "upstream/main")
        )

    def test_origin_fallback_when_upstream_missing(self) -> None:
        self.assertEqual(
            choose_base("main", upstream_has_ref=False), ("origin", "origin/main")
        )

    def test_origin_fallback_when_upstream_unreachable(self) -> None:
        # upstream_has_ref=False covers both "no upstream remote" and
        # "upstream exists but ref unreachable" — single boolean.
        self.assertEqual(
            choose_base("master", upstream_has_ref=False), ("origin", "origin/master")
        )


class TestParseRepoSlug(unittest.TestCase):
    def test_https_with_git_suffix(self) -> None:
        self.assertEqual(
            parse_repo_slug("https://github.com/idvorkin/chop-conventions.git"),
            "idvorkin/chop-conventions",
        )

    def test_https_without_git_suffix(self) -> None:
        self.assertEqual(
            parse_repo_slug("https://github.com/idvorkin/chop-conventions"),
            "idvorkin/chop-conventions",
        )

    def test_ssh_with_git_suffix(self) -> None:
        self.assertEqual(
            parse_repo_slug("git@github.com:idvorkin/chop-conventions.git"),
            "idvorkin/chop-conventions",
        )

    def test_ssh_without_git_suffix(self) -> None:
        self.assertEqual(
            parse_repo_slug("git@github.com:idvorkin/blog"),
            "idvorkin/blog",
        )

    def test_gibberish_returns_none(self) -> None:
        self.assertIsNone(parse_repo_slug("not a url"))


class TestSessionLogHash(unittest.TestCase):
    def test_slash_replaced(self) -> None:
        self.assertEqual(
            session_log_hash_of("/home/foo/gits/bar"),
            "-home-foo-gits-bar",
        )

    def test_dot_also_replaced(self) -> None:
        # Load-bearing: `.github.io` -> `-github-io`, not `.github.io`.
        self.assertEqual(
            session_log_hash_of("/home/foo/gits/bar.github.io"),
            "-home-foo-gits-bar-github-io",
        )


class TestResolveSessionLog(unittest.TestCase):
    def test_symlinked_cwd_uses_physical_path(self) -> None:
        # Build a temp home with a .claude/projects/<hash> dir keyed to the
        # PHYSICAL path; caller passes the physical path so it must find the jsonl.
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            real_repo = home / "gits" / "myrepo.github.io"
            real_repo.mkdir(parents=True)
            physical = str(real_repo)

            # Put a jsonl under the PHYSICAL hash directory.
            hash_dir = home / ".claude" / "projects" / session_log_hash_of(physical)
            hash_dir.mkdir(parents=True)
            jsonl = hash_dir / "session-1.jsonl"
            jsonl.write_text("")

            # Caller resolved the symlink to `physical` via os.path.realpath.
            found = resolve_session_log(physical, physical, home)
            self.assertEqual(found, str(jsonl))

    def test_falls_back_to_repo_toplevel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            # cwd hash dir doesn't exist; toplevel hash dir does.
            toplevel = "/home/x/gits/other"
            hash_dir = home / ".claude" / "projects" / session_log_hash_of(toplevel)
            hash_dir.mkdir(parents=True)
            jsonl = hash_dir / "session-1.jsonl"
            jsonl.write_text("")

            found = resolve_session_log("/home/x/wt", toplevel, home)
            self.assertEqual(found, str(jsonl))

    def test_returns_none_when_neither_resolves(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            found = resolve_session_log("/nowhere/cwd", "/nowhere/toplevel", home)
            self.assertIsNone(found)

    def test_picks_newest_jsonl_by_mtime(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            physical = "/tmp/phys"
            hash_dir = home / ".claude" / "projects" / session_log_hash_of(physical)
            hash_dir.mkdir(parents=True)
            older = hash_dir / "old.jsonl"
            newer = hash_dir / "new.jsonl"
            older.write_text("")
            newer.write_text("")
            # Force mtime order so the test doesn't race the clock resolution.
            os.utime(older, (1_000_000, 1_000_000))
            os.utime(newer, (2_000_000, 2_000_000))
            self.assertEqual(find_newest_jsonl(hash_dir), str(newer))


class TestResolveTargetPath(unittest.TestCase):
    def setUp(self) -> None:
        self.cwd = Path("/home/dev/gits/blog6")
        self.home = Path("/home/dev")

    def test_absolute_path(self) -> None:
        p, err = resolve_target_path("/absolute/elsewhere", self.cwd, self.home)
        self.assertIsNone(err)
        self.assertEqual(p, Path("/absolute/elsewhere"))

    def test_bare_name_resolves_to_home_gits(self) -> None:
        p, err = resolve_target_path("other-repo", self.cwd, self.home)
        self.assertIsNone(err)
        self.assertEqual(p, Path("/home/dev/gits/other-repo"))

    def test_owner_repo_slug_errors(self) -> None:
        p, err = resolve_target_path("idvorkin/chop", self.cwd, self.home)
        self.assertIsNone(p)
        assert err is not None
        self.assertIn("gh repo clone", err)


class TestRunPrepareDryRun(unittest.TestCase):
    """Orchestrator smoke test using stubbed subprocess calls."""

    def _fake_git(
        self, script: GitScript
    ) -> Callable[..., subprocess.CompletedProcess[str]]:
        """Return a fake `_git(target, *args, check=False)` closure.

        `script` is a list of `(matcher, returncode, stdout, stderr)` tuples
        where `matcher(args_tuple)` returns True for the command this entry
        should handle. Entries are consumed in-order; unmatched calls raise.
        """
        import subprocess

        def fake(
            target: str,
            *args: str,
            check: bool = False,  # pyright: ignore[reportUnusedParameter]
        ) -> subprocess.CompletedProcess[str]:
            _ = check  # kwarg is part of the _git signature but ignored by the mock
            for matcher, rc, out, err in script:
                if matcher(args):
                    return subprocess.CompletedProcess(
                        args=["git", "-C", target, *args],
                        returncode=rc,
                        stdout=out,
                        stderr=err,
                    )
            raise AssertionError(f"unexpected git call: {args}")

        return fake

    def test_dry_run_does_not_mutate(self) -> None:
        """--dry-run must not call worktree add or write the exclude file."""
        import subprocess

        # Matchers — single-shot; not consumed.
        def is_(*expected: str) -> ArgsMatcher:
            return lambda args: tuple(args[: len(expected)]) == expected

        script = [
            # Order doesn't matter — matchers are evaluated per-call.
            (is_("rev-parse", "--is-inside-work-tree"), 0, "true\n", ""),
            (
                is_("remote", "get-url", "origin"),
                0,
                "git@github.com:idvorkin/blog.git\n",
                "",
            ),
            (is_("remote"), 0, "origin\nupstream\n", ""),
            (is_("fetch", "origin"), 0, "", ""),
            (is_("fetch", "upstream"), 0, "", ""),
            (is_("remote", "set-head", "origin", "--auto"), 0, "", ""),
            (
                is_("symbolic-ref", "--short", "refs/remotes/origin/HEAD"),
                0,
                "origin/main\n",
                "",
            ),
            (is_("rev-parse", "--verify", "--quiet", "upstream/main"), 0, "", ""),
            (
                is_("rev-parse", "--verify", "--quiet", "refs/heads/delegated/my-slug"),
                1,
                "",
                "",
            ),
            (
                is_(
                    "rev-parse",
                    "--verify",
                    "--quiet",
                    "refs/remotes/origin/delegated/my-slug",
                ),
                1,
                "",
                "",
            ),
            (is_("rev-parse", "--show-toplevel"), 0, "/home/dev/gits/blog6\n", ""),
        ]

        write_calls: list[str] = []

        def fake_worktree_add(*a: Any, **_kw: Any) -> subprocess.CompletedProcess[str]:
            write_calls.append("worktree_add")
            return subprocess.CompletedProcess(
                args=a, returncode=0, stdout="", stderr=""
            )

        def fake_ensure_exclude(_target: str) -> tuple[bool, str | None]:
            write_calls.append("ensure_exclude")
            return True, None

        with (
            mock.patch.object(
                prepare_dispatch, "_git", side_effect=self._fake_git(script)
            ),
            mock.patch.object(
                prepare_dispatch, "_worktree_add", side_effect=fake_worktree_add
            ),
            mock.patch.object(
                prepare_dispatch, "_ensure_exclude", side_effect=fake_ensure_exclude
            ),
        ):
            with tempfile.TemporaryDirectory() as td:
                home = Path(td)
                target_dir = home / "gits" / "blog"
                target_dir.mkdir(parents=True)
                result = prepare_dispatch.run_prepare(
                    target_raw="blog",
                    slug_raw="my-slug",
                    task="do the thing",
                    dry_run=True,
                    cwd=Path(td),
                    home=home,
                )

        self.assertEqual(result["errors"], [])
        # `warnings` is a documented top-level key even when empty — the
        # SKILL.md JSON contract asserts its presence so the parent can
        # treat it uniformly with `errors`.
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["slug"], "my-slug")
        self.assertEqual(result["branch"], "delegated/my-slug")
        self.assertEqual(result["base_remote"], "upstream")
        self.assertEqual(result["base_ref"], "upstream/main")
        self.assertEqual(result["default_branch"], "main")
        self.assertEqual(result["target_repo_slug"], "idvorkin/blog")
        self.assertIsNotNone(result["worktree_path"])
        assert result["worktree_path"] is not None  # narrowing for type-checkers
        self.assertTrue(
            result["worktree_path"].endswith("/.worktrees/delegated-my-slug")
        )
        # Load-bearing: dry-run emits the JSON but never calls the mutating helpers.
        self.assertEqual(write_calls, [])

    def test_upstream_fetch_failure_appends_warning_and_falls_back(self) -> None:
        """Non-fatal upstream fetch failure goes to `warnings`, not `errors`.

        Pass-1 contract change: `errors` means "helper stopped before
        worktree creation"; recoverable fetch failures must not trip that
        trigger. Regression guard: if upstream fetch ever goes back to
        `errors`, the parent will abort on a benign condition.
        """

        def is_(*expected: str) -> ArgsMatcher:
            return lambda args: tuple(args[: len(expected)]) == expected

        script = [
            (is_("rev-parse", "--is-inside-work-tree"), 0, "true\n", ""),
            (
                is_("remote", "get-url", "origin"),
                0,
                "git@github.com:idvorkin/blog.git\n",
                "",
            ),
            (is_("remote"), 0, "origin\nupstream\n", ""),
            (is_("fetch", "origin"), 0, "", ""),
            # Upstream fetch fails — this is the branch under test.
            (is_("fetch", "upstream"), 1, "", "fatal: unable to access upstream\n"),
            (is_("remote", "set-head", "origin", "--auto"), 0, "", ""),
            (
                is_("symbolic-ref", "--short", "refs/remotes/origin/HEAD"),
                0,
                "origin/main\n",
                "",
            ),
            # has_upstream is flipped to False after the warning, so we do NOT
            # probe `upstream/main` at all — we go straight to origin/main.
            (is_("rev-parse", "--verify", "--quiet", "origin/main"), 0, "", ""),
            (
                is_("rev-parse", "--verify", "--quiet", "refs/heads/delegated/my-slug"),
                1,
                "",
                "",
            ),
            (
                is_(
                    "rev-parse",
                    "--verify",
                    "--quiet",
                    "refs/remotes/origin/delegated/my-slug",
                ),
                1,
                "",
                "",
            ),
            (is_("rev-parse", "--show-toplevel"), 0, "/home/dev/gits/blog6\n", ""),
        ]

        with (
            mock.patch.object(
                prepare_dispatch, "_git", side_effect=self._fake_git(script)
            ),
            mock.patch.object(
                prepare_dispatch,
                "_worktree_add",
                side_effect=AssertionError("must not mutate on dry-run"),
            ),
            mock.patch.object(
                prepare_dispatch,
                "_ensure_exclude",
                side_effect=AssertionError("must not mutate on dry-run"),
            ),
        ):
            with tempfile.TemporaryDirectory() as td:
                home = Path(td)
                target_dir = home / "gits" / "blog"
                target_dir.mkdir(parents=True)
                result = prepare_dispatch.run_prepare(
                    target_raw="blog",
                    slug_raw="my-slug",
                    task="do the thing",
                    dry_run=True,
                    cwd=Path(td),
                    home=home,
                )

        # Contract: helper recovered, so worktree_path is still populated and
        # errors is empty — parent proceeds but surfaces the warning.
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("git fetch upstream failed", result["warnings"][0])
        # Base ref falls back to origin when upstream fetch fails.
        self.assertEqual(result["base_remote"], "origin")
        self.assertEqual(result["base_ref"], "origin/main")
        self.assertIsNotNone(result["worktree_path"])

    def _run_real_with_failure(
        self, *, exclude_err: str | None, check_ignore_rc: int, worktree_rc: int
    ) -> tuple[dict[str, Any], list[tuple]]:
        """Drive a non-dry-run with every subprocess stubbed; fail one step."""
        import subprocess

        def is_(*expected: str) -> ArgsMatcher:
            return lambda args: tuple(args[: len(expected)]) == expected

        script = [
            (is_("rev-parse", "--is-inside-work-tree"), 0, "true\n", ""),
            (
                is_("remote", "get-url", "origin"),
                0,
                "git@github.com:idvorkin/blog.git\n",
                "",
            ),
            (is_("remote"), 0, "origin\n", ""),
            (is_("fetch", "origin"), 0, "", ""),
            (is_("remote", "set-head", "origin", "--auto"), 0, "", ""),
            (
                is_("symbolic-ref", "--short", "refs/remotes/origin/HEAD"),
                0,
                "origin/main\n",
                "",
            ),
            (is_("rev-parse", "--verify", "--quiet", "origin/main"), 0, "", ""),
            (is_("rev-parse", "--verify", "--quiet"), 1, "", ""),
            (is_("rev-parse", "--show-toplevel"), 0, "/home/dev/gits/blog6\n", ""),
            (is_("check-ignore", "-q", ".worktrees/x"), check_ignore_rc, "", ""),
        ]
        worktree_calls: list[tuple] = []

        def fake_worktree_add(*a: Any, **_kw: Any) -> subprocess.CompletedProcess[str]:
            worktree_calls.append(a)
            return subprocess.CompletedProcess(
                args=a, returncode=worktree_rc, stdout="", stderr="fatal: boom\n"
            )

        with (
            mock.patch.object(
                prepare_dispatch, "_git", side_effect=self._fake_git(script)
            ),
            mock.patch.object(
                prepare_dispatch, "_worktree_add", side_effect=fake_worktree_add
            ),
            mock.patch.object(
                prepare_dispatch,
                "_ensure_exclude",
                return_value=(exclude_err is None, exclude_err),
            ),
        ):
            with tempfile.TemporaryDirectory() as td:
                home = Path(td)
                (home / "gits" / "blog").mkdir(parents=True)
                result = prepare_dispatch.run_prepare(
                    target_raw="blog",
                    slug_raw="my-slug",
                    task="do the thing",
                    dry_run=False,
                    cwd=Path(td),
                    home=home,
                )
        return result, worktree_calls

    def test_worktree_path_is_null_whenever_errors_non_empty(self) -> None:
        """SKILL.md contract: non-empty errors => worktree_path is null.

        Covers the three failures that happen AFTER the path was chosen.
        Before the fix, the exclude-write and check-ignore failures returned
        the path of a worktree that was never created.
        """
        cases: dict[str, dict[str, Any]] = {
            "exclude write": dict(
                exclude_err="could not write exclude", check_ignore_rc=0, worktree_rc=0
            ),
            "check-ignore": dict(exclude_err=None, check_ignore_rc=1, worktree_rc=0),
            "worktree add": dict(exclude_err=None, check_ignore_rc=0, worktree_rc=128),
        }
        for name, kwargs in cases.items():
            with self.subTest(name):
                result, worktree_calls = self._run_real_with_failure(**kwargs)
                self.assertTrue(result["errors"])
                self.assertIsNone(result["worktree_path"])
                if name != "worktree add":
                    self.assertEqual(worktree_calls, [])

    def test_real_run_success_keeps_worktree_path(self) -> None:
        result, worktree_calls = self._run_real_with_failure(
            exclude_err=None, check_ignore_rc=0, worktree_rc=0
        )
        self.assertEqual(result["errors"], [])
        self.assertTrue(
            result["worktree_path"].endswith("/.worktrees/delegated-my-slug")
        )
        self.assertEqual(len(worktree_calls), 1)

    def test_owner_repo_slug_error_populates_stable_keys(self) -> None:
        """Error paths must still emit the documented top-level keys.

        Regression guard: the SKILL.md contract promises `target`, `slug`,
        `warnings`, `worktree_path`, etc. are ALWAYS present (possibly null)
        in the JSON output. An early-return error path that forgot one of
        those keys would break parent code doing `result["warnings"]`.
        """
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            result = prepare_dispatch.run_prepare(
                target_raw="idvorkin/chop-conventions",  # slug form — rejected
                slug_raw="my-slug",
                task="do the thing",
                dry_run=True,
                cwd=Path(td),
                home=home,
            )
        # Error is populated and non-empty.
        self.assertTrue(result["errors"])
        self.assertIn("gh repo clone", result["errors"][0])
        # All documented top-level keys exist, even though most are null.
        for key in (
            "target",
            "worktree_path",
            "branch",
            "slug",
            "base_ref",
            "base_remote",
            "default_branch",
            "target_repo_slug",
            "session_log",
            "task",
            "dry_run",
            "errors",
            "warnings",
        ):
            self.assertIn(key, result, f"missing top-level key: {key}")
        # `warnings` is always a list, not None — lets parent iterate safely.
        self.assertEqual(result["warnings"], [])
        # `worktree_path` is null on error — parent uses this to gate dispatch.
        self.assertIsNone(result["worktree_path"])


if __name__ == "__main__":
    unittest.main()
