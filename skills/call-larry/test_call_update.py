import subprocess
from pathlib import Path

import call_update
import pytest


def git(where: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    return subprocess.run(
        ["git", "-C", str(where), *who, *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def commit(where: Path, name: str, text: str = "x") -> None:
    (where / name).parent.mkdir(exist_ok=True)
    (where / name).write_text(text)
    git(where, "add", name)
    git(where, "commit", "-qm", name, "--no-verify")


@pytest.fixture
def repos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A repo and a clone of it. Git's own variables are cleared: a commit hook sets them."""
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-qb", "main")
    commit(source, "Sources/a")
    git(tmp_path, "clone", "-q", str(source), "clone")
    return source, tmp_path / "clone"


def test_pull_moves_forward_once(repos: tuple[Path, Path]) -> None:
    source, clone = repos
    assert call_update.pull(clone) == {"state": "current"}
    commit(source, "b")
    assert call_update.pull(clone) == {"state": "updated"}
    assert (clone / "b").is_file()
    assert call_update.pull(clone) == {"state": "current"}


def test_pull_notices_a_renamed_default_branch(repos: tuple[Path, Path]) -> None:
    source, clone = repos
    git(source, "branch", "-m", "main", "trunk")
    commit(source, "b")
    said = call_update.pull(clone)
    assert said["state"] == "behind" and "origin/trunk" in said["why"]


@pytest.mark.parametrize("trouble", ["branch", "changes", "own commit", "diverged"])
def test_pull_leaves_someones_work_alone(
    repos: tuple[Path, Path], trouble: str
) -> None:
    source, clone = repos
    if trouble != "own commit":
        commit(source, "b")
    if trouble == "branch":
        git(clone, "checkout", "-qb", "mine")
    elif trouble == "changes":
        (clone / "Sources/a").write_text("mine")
    else:
        commit(clone, "c")
    before = git(clone, "rev-parse", "HEAD")
    assert call_update.pull(clone)["state"] == "behind"
    assert git(clone, "rev-parse", "HEAD") == before


def app(
    monkeypatch: pytest.MonkeyPatch, clone: Path, installed: str, shared: str = "off"
) -> list[list[str]]:
    """Stand in for everything but git, and return what was run."""
    seen: list[list[str]] = []
    real = call_update.run

    def run(args: list[str], timeout: int = 60) -> tuple[bool, str]:
        if args[0] == "git":
            return real(args, timeout)
        seen.append(args)
        return True, shared if args[0] == call_update.LIVE_CONTROL else ""

    monkeypatch.setattr(call_update, "run", run)
    monkeypatch.setattr(call_update, "LIVE_CONTROL_REPO", clone)
    monkeypatch.setattr(call_update, "installed_commit", lambda: installed)
    return seen


def test_live_control_is_built_only_when_its_code_changed(
    repos: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, clone = repos
    seen = app(monkeypatch, clone, git(clone, "rev-parse", "HEAD"))
    commit(source, "README.md")
    assert call_update.live_control() == {"state": "current"} and not seen
    commit(source, "Sources/a", "new")
    assert call_update.live_control() == {"state": "updated"}
    done = [args for args in seen if args[0] != call_update.LIVE_CONTROL]
    assert [args[0] for args in done] == ["just", "just", "swift", "open"]
    assert [args[-1] for args in done[:2]] == ["app", "install"]


def test_live_control_is_not_replaced_while_it_shares(
    repos: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = app(monkeypatch, repos[1], "", shared="on: Claude")
    assert call_update.live_control()["state"] == "behind"
    assert not any(args[0] == "just" for args in seen)


def test_sharing_that_starts_during_the_build_keeps_the_app(
    repos: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = app(monkeypatch, repos[1], "")
    monkeypatch.setattr(
        call_update, "in_use", lambda: any(args[-1] == "app" for args in seen)
    )
    assert call_update.live_control()["state"] == "behind"
    assert [args[-1] for args in seen] == ["app"]
