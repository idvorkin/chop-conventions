#!/usr/bin/env python3
"""
Git/filesystem safety guard for Claude Code.

Blocks destructive commands that can lose uncommitted work or delete files.
This hook runs before Bash commands execute and can deny dangerous operations.

The command line is split at `;`, `&&`, `||`, `|`, `&`, parentheses and newlines,
and each part is judged alone, so a harmless part never excuses its neighbour.

Usage: Configure in .claude/settings.json as a PreToolUse hook.
See: dev-setup/claude-safety-hooks.md for setup instructions.

Exit behavior:
  - Exit 0 with JSON {"hookSpecificOutput": {"permissionDecision": "deny", ...}} = block
  - Exit 0 with no output = allow
"""

# Started by the python3 on the path, not uv: where uv is missing a uv shebang exits 127, which
# Claude Code treats as a hook error and runs the command unguarded. So it must parse on any
# python3, Apple's 3.9 included.
from __future__ import annotations

import json
import re
import shlex
import sys
from collections.abc import Iterator

SEPARATORS = ";&|()\n"
# Git's own options that take their value as the next word.
GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
# These only print or search their arguments.
INERT_COMMANDS = {"echo", "printf", "grep", "rg", "man", "which", "type"}
# These run a command given to them as one quoted word.
SHELL_COMMANDS = {"bash", "sh", "zsh", "eval", "ssh"}
TEMP_DIRS = re.compile(r"^(/tmp|/var/tmp|\$TMPDIR|\$\{TMPDIR[^}]*\})/")


def drop_redirections(words: list[str]) -> list[str]:
    kept: list[str] = []
    skip = False
    for word in words:
        if skip:
            skip = False
        elif re.match(r"\d*[<>]", word):
            skip = (
                re.fullmatch(r"\d*[<>]+-?", word) is not None
            )  # target is the next word
        else:
            kept.append(word)
    return kept


def split_command(command: str) -> list[list[str]]:
    """Split a command line into simple commands, each a list of words."""
    command = command.replace("\\\n", " ")
    command = re.sub(r"\d*[<>]&[\d-]", " ", command).replace("&>", " >")
    lexer = shlex.shlex(command, posix=True, punctuation_chars=SEPARATORS)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:  # unbalanced quote, e.g. an apostrophe in a heredoc
        return [
            [word.strip("\"'") for word in part.split()]
            for part in re.split(f"[{re.escape(SEPARATORS)}]", command)
        ]
    parts: list[list[str]] = [[]]
    for word in words:
        if word and set(word) <= set(SEPARATORS):
            parts.append([])
        else:
            parts[-1].append(word)
    return [drop_redirections(part) for part in parts]


def parse_args(args: list[str]) -> tuple[set[str], list[str], bool]:
    """Return (options, other words, whether `--` appeared). `-xf` gives {"x", "f"}."""
    options: set[str] = set()
    rest: list[str] = []
    for i, arg in enumerate(args):
        if arg == "--":
            return options, rest + args[i + 1 :], True
        if arg.startswith("--"):
            options.add(arg.split("=")[0])
        elif re.fullmatch(r"-[A-Za-z]+", arg):
            options.update(arg[1:])
        elif not arg.startswith("-"):
            rest.append(arg)
    return options, rest, False


def judge_git(words: list[str]) -> str | None:
    """Reason to block `git <words>`, or None."""
    i = 0
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in GIT_VALUE_OPTIONS else 1
    if i >= len(words):
        return None
    subcommand = words[i]
    options, rest, dashdash = parse_args(words[i + 1 :])
    force = bool(options & {"f", "--force"})

    if subcommand == "checkout" and not options & {"b", "B", "--orphan"}:
        # `git checkout <one word>` may be a branch or a file; let it pass.
        if dashdash or force or len(rest) > 1 or set(rest) & {".", "./", "*"}:
            return "git checkout of paths discards uncommitted changes permanently. Use 'git stash' first."
    if subcommand == "switch" and (force or "--discard-changes" in options):
        return "git switch --discard-changes loses uncommitted changes. Use 'git stash' first."
    if subcommand == "restore" and rest:
        if options & {"W", "--worktree"} or not options & {"S", "--staged"}:
            return "git restore discards uncommitted changes. Use 'git stash' or 'git diff' first."
    if subcommand == "reset" and "--hard" in options:
        return "git reset --hard destroys uncommitted changes. Use 'git stash' first."
    if subcommand == "reset" and "--merge" in options:
        return "git reset --merge can lose uncommitted changes."
    if subcommand == "clean" and force and not options & {"n", "--dry-run"}:
        return "git clean -f removes untracked files permanently. Review with 'git clean -n' first."
    if subcommand == "push" and (force or any(ref.startswith("+") for ref in rest)):
        return "Force push can destroy remote history. Use --force-with-lease if necessary."
    if subcommand == "branch" and (
        "D" in options or (force and options & {"d", "--delete"})
    ):
        return "git branch -D force-deletes without merge check. Use -d for safety."
    if subcommand == "stash" and rest[:1] == ["drop"]:
        return "git stash drop permanently deletes stashed changes. List stashes first."
    if subcommand == "stash" and rest[:1] == ["clear"]:
        return "git stash clear permanently deletes ALL stashed changes."
    return None


def judge_rm(words: list[str]) -> str | None:
    """Reason to block `rm <words>`, or None."""
    options, targets, _ = parse_args(words)
    recursive = options & {"r", "R", "--recursive"}
    if not (recursive and options & {"f", "--force"}):
        return None
    if targets and all(
        TEMP_DIRS.match(t) and ".." not in t.split("/") for t in targets
    ):
        return None
    return "rm -rf is destructive. List files first, then delete individually with permission."


def reasons(command: str, depth: int = 0) -> Iterator[str]:
    for words in split_command(command):
        names = [word.rsplit("/", 1)[-1] for word in words]
        if not words or names[0] in INERT_COMMANDS:
            continue
        # Any position: `sudo rm`, `FOO=1 git`, `xargs rm`, `find -exec rm`.
        for i, name in enumerate(names):
            if name == "git":
                reason = judge_git(words[i + 1 :])
            elif name == "rm":
                reason = judge_rm(words[i + 1 :])
            else:
                continue
            if reason:
                yield reason
        if depth < 3 and SHELL_COMMANDS & set(names):
            for word in words:
                if " " in word:
                    yield from reasons(word, depth + 1)


def main() -> None:
    try:
        input_data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)

    tool_name = input_data.get("tool_name", "")
    tool_input = input_data.get("tool_input", {})
    command = tool_input.get("command", "")

    if tool_name != "Bash" or not command:
        sys.exit(0)

    reason = next(reasons(command), None)
    if reason:
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    f"BLOCKED by git_safety_guard.py\n\n"
                    f"Reason: {reason}\n\n"
                    f"Command: {command}\n\n"
                    f"If this operation is truly needed, ask the user for explicit "
                    f"permission and have them run the command manually."
                ),
            }
        }
        print(json.dumps(output))
    sys.exit(0)


if __name__ == "__main__":
    main()
