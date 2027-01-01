"""Which background items macOS shows under a name that says nothing, such as "uv".

System Settings and the "can run in the background" notice show a launch item as the
file name of the first program in its plist, whatever that program goes on to start.
macOS shows an app's name instead when AssociatedBundleIdentifiers names an installed
app and the program is signed by the same team as that app.

Read-only. macOS's own list needs root (`sfltool dumpbtm`), so the names are worked
out from the plists.
"""

import json
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from md_stale import APP_PATHS_JXA, INTERPRETERS, LAUNCH_DIRS, Run, launch_items

SHELLS = frozenset("bash csh dash fish ksh sh tcsh zsh".split())
LAUNCHERS = (
    INTERPRETERS
    | SHELLS
    | frozenset(
        "arch bun bunx caffeinate deno java just make nice nohup npm npx open php pipx"
        " pnpm poetry screen sudo timeout tmux uv uvx xcrun yarn".split()
    )
)
SCRIPT_SUFFIXES = frozenset(
    ".applescript .bash .command .js .mjs .php .pl .py .rb .scpt .sh .ts .zsh".split()
)
SUBCOMMANDS = frozenset({"exec", "run", "tool"})  # `uv tool run`, `exec x` in a shell

# The copy beside this skill: background-item may not be linked into ~/.claude/skills.
BACKGROUND_ITEM = (
    Path(__file__).resolve().parents[2] / "background-item" / "background_item.py"
)
HOW_TO = f"""\
Fix an item with the background-item skill, which runs it under an app with a name of its own:
  {shlex.quote(str(BACKGROUND_ITEM))} install --name "Cockpit Mate" ~/Library/LaunchAgents/LABEL.plist
Put in the item's label, and a name that says what it is. This writes over the plist and restarts
the item, so ask first and keep a copy. If an installer wrote the plist, change that installer
instead. Only for items in ~/Library/LaunchAgents, never for one with administrator rights."""


@dataclass(frozen=True)
class PoorName:
    shown: str  # what macOS calls it
    label: str
    plist: str
    runs: str  # the script or command behind it; "" when the plist doesn't tell
    ignored_app: str = ""  # an AssociatedBundleIdentifiers that macOS doesn't follow

    @property
    def launcher(self) -> bool:
        """False for a script's file name: poor too, but it says something."""
        return is_launcher(self.shown)


def is_launcher(program: str) -> bool:
    """`python3.13` and `Python` count as python."""
    return re.sub(r"[\d.]+$", "", Path(program).name).lower() in LAUNCHERS


def is_script(program: str) -> bool:
    return Path(program).suffix in SCRIPT_SUFFIXES


def behind_launcher(args: Sequence[str]) -> str:
    """The script or command that a launcher's command line comes down to, for a person
    to read. "" when it can't be made out: no guess is better than a wrong one."""
    words, shell_line = args, False
    at = next((i for i, a in enumerate(args) if re.fullmatch(r"-[a-z]*c", a)), None)
    if at and any(Path(a).name in SHELLS for a in args[:at]):
        # The setup comes first in a shell line, the program last.
        last = re.split(r"&&|\|\||;|\n", "".join(args[at + 1 : at + 2]).strip())[-1]
        try:
            words, shell_line = ["", *shlex.split(last)], True
        except ValueError:
            return ""
    for before, word in zip(words, words[1:]):
        if word.startswith("-") or word in SUBCOMMANDS or is_launcher(word):
            continue
        if re.match(r"\w+=", word):  # a variable for `env` or the shell
            continue
        if re.match(r"[/~$.]|[\w.-]+/", word) or is_script(word):
            return word
        if shell_line:
            return ""
        # After an option it may be that option's value; -m takes a Python module.
        if before == "-m" or not before.startswith("-"):
            return word
    return ""


def team_of(path: str, run: Run) -> str:
    """The team that signed a program or app; "" for none, an ad hoc one or Apple's own."""
    # codesign answers on stderr, which `run` drops.
    out = run(["/bin/sh", "-c", '/usr/bin/codesign -dv "$0" 2>&1', path])
    found = re.search(r"^TeamIdentifier=(\w+)$", out, re.MULTILINE)
    return found[1] if found else ""


def goes_by_app(program: str, bundle_ids: list[str], run: Run) -> bool:
    """Whether macOS shows the item under the name of one of these apps."""
    team = team_of(program, run)
    if not team:
        return False
    try:
        paths = json.loads(
            run(["osascript", "-l", "JavaScript", "-e", APP_PATHS_JXA, *bundle_ids])
        )
    except ValueError:
        return False
    return any(path and team_of(path, run) == team for path in paths.values())


def read_names(run: Run, dirs: tuple[Path, ...] = LAUNCH_DIRS) -> list[PoorName]:
    out = []
    for path, plist, args in launch_items(dirs):
        if not args or not (is_launcher(args[0]) or is_script(args[0])):
            continue
        ids = plist.get("AssociatedBundleIdentifiers") or []
        ids = [ids] if isinstance(ids, str) else [str(i) for i in ids]
        if ids and goes_by_app(args[0], ids, run):
            continue
        out.append(
            PoorName(
                shown=Path(args[0]).name,
                label=str(plist.get("Label") or path.stem),
                plist=str(path),
                runs=behind_launcher(args) if is_launcher(args[0]) else args[0],
                ignored_app=", ".join(ids),
            )
        )
    return out


def one_line(item: PoorName) -> str:
    line = f"{item.shown}: {item.label}, "
    line += f"really {item.runs}" if item.runs else f"see {item.plist}"
    if item.ignored_app:
        line += (
            f"; it names {item.ignored_app}, which macOS follows only if that app is "
            f"installed and {item.shown} is signed by the same team"
        )
    return line
