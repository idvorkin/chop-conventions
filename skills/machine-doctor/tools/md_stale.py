"""macOS leftovers of deleted apps (login items, launch agents and daemons, and
privacy (TCC) grants whose program is gone) and rogue background programs: ones
launchd starts that no installed app or Homebrew package owns.

Read-only. Apps are looked up through Launch Services, not Spotlight: Spotlight
does not index apps nested in other apps, so it calls Karabiner's helpers stale.
"""

import json
import plistlib
import shlex
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

LAUNCH_DIRS = (
    Path("~/Library/LaunchAgents").expanduser(),
    Path("/Library/LaunchAgents"),
    Path("/Library/LaunchDaemons"),
)
# The system database holds the grants worth auditing (Accessibility, Screen
# Recording, Input Monitoring, Full Disk Access). Reading it needs Full Disk Access.
TCC_DB = Path("/Library/Application Support/com.apple.TCC/TCC.db")
APP_DIRS = (Path("/Applications"), Path("~/Applications").expanduser())
# A program under one of these came from an app or package the user can see.
OWNED_ROOTS = (*APP_DIRS, Path("/opt/homebrew"), Path("/System"))
# Installed on purpose, but not as an app or a Homebrew package.
KNOWN_VENDORS = frozenset(
    {"com.idvorkin", "local.machine-doctor", "com.kunchenguid", "dev.orbstack"}
)
TCC_BUNDLE_ID, TCC_PATH = 0, 1  # access.client_type
TCC_DENIED = 0  # access.auth_value

LIBRARY = Path("~/Library").expanduser()
LIBRARY_DIRS = (
    "Application Support",
    "Caches",
    "Containers",
    "HTTPStorages",
    "Logs",
    "Preferences",
    "Saved Application State",
    "WebKit",
)

LOGIN_ITEMS_JXA = """
JSON.stringify(Application("System Events").loginItems().map(i => {
  let p = null; try { p = i.path() } catch (e) {}
  return [i.name(), p]
}))
"""
APP_PATHS_JXA = """
ObjC.import("AppKit");
function run(ids) {
  const out = {};
  for (const id of ids) {
    const u = $.NSWorkspace.sharedWorkspace.URLForApplicationWithBundleIdentifier(id);
    out[id] = u.isNil() ? null : ObjC.unwrap(u.path);
  }
  return JSON.stringify(out);
}
"""

Run = Callable[[list[str]], str]


@dataclass(frozen=True)
class StaleItem:
    kind: (
        str  # login item, launch item, cron job, rogue, files, privacy grant or denial
    )
    name: str
    detail: str


def path_gone(path: str) -> bool:
    """True if an absolute path is missing or in the Trash. A path on a drive
    that is not mounted is unknown, not gone."""
    p = Path(path)
    if not p.is_absolute():
        return False
    if len(p.parts) > 2 and p.parts[1] == "Volumes" and not Path(*p.parts[:3]).exists():
        return False
    try:
        return ".Trash" in p.parts or not p.exists()
    except OSError:  # no permission to look
        return False


def _launch_programs(dirs: tuple[Path, ...]) -> Iterator[tuple[Path, str, str]]:
    """(plist path, label, program or "") of each launch item that can be read."""
    for path in (p for d in dirs if d.is_dir() for p in sorted(d.glob("*.plist"))):
        try:
            with path.open("rb") as fh:
                plist = plistlib.load(fh)
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue  # unreadable is not evidence that it is stale
        if not isinstance(plist, dict) or "BundleProgram" in plist:
            continue
        program = plist.get("Program") or next(
            iter(plist.get("ProgramArguments") or []), ""
        )
        yield path, str(plist.get("Label") or path.stem), program


def stale_launch_items(dirs: tuple[Path, ...] = LAUNCH_DIRS) -> list[StaleItem]:
    out = []
    for path, _, program in _launch_programs(dirs):
        if not program:
            out.append(StaleItem("launch item", str(path), "names no program"))
        elif path_gone(program):
            out.append(StaleItem("launch item", str(path), f"missing {program}"))
    return out


def vendor(bundle_id: str) -> str:
    """The first two parts of a reverse-DNS name: us.zoom.ZoomDaemon -> us.zoom."""
    return ".".join(bundle_id.split(".")[:2])


def installed_vendors(app_dirs: tuple[Path, ...] = APP_DIRS) -> set[str]:
    out = set()
    for info in (i for d in app_dirs for i in d.glob("*.app/Contents/Info.plist")):
        try:
            with info.open("rb") as fh:
                out.add(vendor(str(plistlib.load(fh).get("CFBundleIdentifier", ""))))
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
    return out


def rogue_launch_items(
    dirs: tuple[Path, ...] = LAUNCH_DIRS, app_dirs: tuple[Path, ...] = APP_DIRS
) -> list[StaleItem]:
    """Programs launchd starts that still exist, but that no app in Applications
    and no Homebrew package owns. Typically a `curl | sh` installer's daemon."""
    owners = KNOWN_VENDORS | installed_vendors(app_dirs)
    return [
        StaleItem("rogue", str(path), f"runs {program}")
        for path, label, program in _launch_programs(dirs)
        if Path(program).is_absolute()
        and not path_gone(program)
        and not any(Path(program).is_relative_to(r) for r in OWNED_ROOTS)
        and vendor(label) not in owners
    ]


def cron_items(crontab: str) -> list[StaleItem]:
    """The user's cron jobs that run a program nobody owns, or one that is gone.
    Installers add these too, and neither Login Items nor launchctl shows them."""
    out = []
    for line in crontab.splitlines():
        if line.lstrip().startswith("#"):
            continue
        fields = line.split(None, 1 if line.lstrip().startswith("@") else 5)
        try:
            program = shlex.split(fields[-1])[0]
        except (IndexError, ValueError):
            continue
        if not Path(program).is_absolute():
            continue  # also skips NAME=value lines
        if path_gone(program):
            out.append(StaleItem("cron job", line.strip(), f"missing {program}"))
        elif not any(
            Path(program).is_relative_to(r)
            for r in (*OWNED_ROOTS, Path("/usr/bin"), Path("/bin"))
        ):
            out.append(StaleItem("rogue", line.strip(), f"cron runs {program}"))
    return out


def stale_login_items(run: Run) -> list[StaleItem] | None:
    """None when System Events did not answer (no Automation permission)."""
    try:
        items = json.loads(
            run(["osascript", "-l", "JavaScript", "-e", LOGIN_ITEMS_JXA])
        )
    except ValueError:
        return None
    return [
        StaleItem("login item", name, f"missing {path}" if path else "app is gone")
        for name, path in items
        if not path or path_gone(path)
    ]


def stale_grants(run: Run, db: Path = TCC_DB) -> list[StaleItem] | None:
    """None when the database or Launch Services could not be read."""
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "select client, client_type, service, auth_value from access"
                " order by client, service"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    ids = sorted({c for c, kind, *_ in rows if kind == TCC_BUNDLE_ID})
    paths: dict[str, str | None] = {}
    if ids:
        try:
            paths = json.loads(
                run(["osascript", "-l", "JavaScript", "-e", APP_PATHS_JXA, *ids])
            )
        except ValueError:
            return None
    out = []
    for client, kind, service, auth in rows:
        path = client if kind == TCC_PATH else paths.get(client)
        if path and not path_gone(path):
            continue
        what = "privacy denial" if auth == TCC_DENIED else "privacy grant"
        out.append(StaleItem(what, client, service.removeprefix("kTCCService")))
    return out


def leftover_files(grants: list[StaleItem], library: Path = LIBRARY) -> list[StaleItem]:
    """What the apps behind dead privacy entries left in ~/Library. Only names
    that start with the bundle ID: folders named after the app (`Arc`, `Kap`)
    could be anyone's, so those are left to a person."""
    ids = {g.name for g in grants if not g.name.startswith("/")}
    return [
        StaleItem("files", str(path), f"left by {bundle_id}")
        for bundle_id in sorted(ids)
        for sub in LIBRARY_DIRS
        for path in sorted((library / sub).glob(f"{bundle_id}*"))
        if path.name == bundle_id or path.name.startswith(f"{bundle_id}.")
    ]


def read_stale(run: Run) -> tuple[list[StaleItem], list[str]]:
    """(stale items, names of the checks that could not run)."""
    items, skipped = stale_launch_items() + rogue_launch_items(), []
    items += cron_items(run(["crontab", "-l"]))
    for name, found in (
        ("login items", stale_login_items(run)),
        ("privacy grants", stale_grants(run)),
    ):
        if found is None:
            skipped.append(name)
        else:
            items += found
    items += leftover_files([i for i in items if i.kind.startswith("privacy")])
    return items, skipped
