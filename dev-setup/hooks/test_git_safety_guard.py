"""The guard judges each command on the line alone. Nothing here is executed."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

GUARD = Path(__file__).with_name("git_safety_guard.py")


def blocked(command: str) -> bool:
    result = subprocess.run(
        [sys.executable, str(GUARD)],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
        capture_output=True,
        text=True,
        check=True,
    )
    return '"deny"' in result.stdout


@pytest.mark.parametrize(
    "command",
    [
        "git reset --hard",
        "git -C /x reset --hard",
        "git -c a.b=c --no-pager reset --hard HEAD~1",
        "git checkout -b foo && git reset --hard HEAD~3",
        "git status\ngit reset --hard",
        "git \\\n reset --hard",
        "rm -rf /tmp/x && rm -rf ~/work",
        "rm -rf /tmp/x ~/work",
        "rm -rf /tmp/../home",
        "rm -r -f ~/work",
        "rm --recursive --force work",
        "sudo rm -Rf work",
        "ls | xargs rm -rf",
        "find . -name x -exec rm -rf {} +",
        "bash -c 'git clean -fd'",
        "(cd x; git stash drop)",
        "git push origin main -f",
        "git push origin +main",
        "git push --force",
        "git restore a b",
        "git restore --staged --worktree a",
        "git checkout .",
        "git checkout -- a",
        "git checkout HEAD a",
        "git branch -D x",
        "git branch -d --force x",
        "git stash clear",
        "git checkout a b 2>&1",
        "rm -rf work 2>/dev/null",
        "echo it's; git reset --hard",
    ],
)
def test_blocks(command: str) -> None:
    assert blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "git checkout main",
        "git checkout main 2>&1 | tail -3",
        "git checkout main 2>/dev/null",
        "git checkout main > log",
        "git checkout main &> log",
        "git checkout -b foo origin/main",
        "git restore --staged a b",
        "git branch -d merged",
        "git clean -n",
        "git clean -nfd",
        "git push --force-with-lease origin topic",
        "git push -u origin topic",
        "git stash list",
        "git reset --soft HEAD~1",
        "rm -rf /tmp/x $TMPDIR/y",
        "rm -r work",
        "echo git reset --hard",
        "git commit -m 'never run git reset --hard; use stash'",
        "docker run --rm -it image",
    ],
)
def test_allows(command: str) -> None:
    assert not blocked(command)
