"""A background item is installed under an app with its own name.

Intent: on 2026-12-31 the user saw "uv can run in the background" and asked that macOS say what the thing actually is.
The plan they had made for it: the plist starts the item's own app and names its bundle id, uv, python, node, sh, bash
and env are refused there, and an app is rebuilt only when the launcher or the name changes.
"""

import json
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from scratch_mac import IDENTITY, ScratchMac

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("clang") is None,
    reason="needs a Mac with Xcode's command line tools",
)

HERE = Path(__file__).resolve().parent
TOOL = HERE / "background_item.py"
LABEL = "com.example.mate"
NAME = "Cockpit Mate"
JOB: dict[str, Any] = {
    "Label": LABEL,
    "ProgramArguments": ["/opt/homebrew/bin/uv", "run", "mate.py", "run"],
    "KeepAlive": True,
    "StartInterval": 300,
}


@pytest.fixture
def mac(tmp_path: Path) -> ScratchMac:
    return ScratchMac(tmp_path)


def install(
    mac: ScratchMac, name: str = NAME, job: dict[str, Any] = JOB, tool: Path = TOOL
) -> subprocess.CompletedProcess[str]:
    text = plistlib.dumps(job).decode()
    return mac.run(sys.executable, tool, "install", "--name", name, "-", text=text)


def status(mac: ScratchMac) -> dict[str, object]:
    done = mac.run(sys.executable, TOOL, "status", LABEL)
    [item] = json.loads(done.stdout)
    assert done.returncode == (1 if item["problems"] else 0)
    return item


def signings(mac: ScratchMac) -> int:
    return len(mac.calls("codesign --force"))


def test_the_plist_starts_the_named_app_and_keeps_the_rest_of_the_job(
    mac: ScratchMac,
) -> None:
    done = install(mac)
    assert done.returncode == 0, done.stderr
    program = mac.apps / "Cockpit Mate.app" / "Contents" / "MacOS" / "Cockpit Mate"
    assert mac.job(LABEL) == {
        "Label": LABEL,
        "ProgramArguments": [
            str(program),
            "/opt/homebrew/bin/uv",
            "run",
            "mate.py",
            "run",
        ],
        "AssociatedBundleIdentifiers": "com.example.mate",
        "KeepAlive": True,
        "StartInterval": 300,
    }
    assert mac.bundle_id(NAME) == "com.example.mate"
    assert mac.loaded() == [LABEL]
    assert mac.calls("codesign --force")[0].startswith(
        f"codesign --force --sign {IDENTITY} "
    )
    assert mac.calls("lsregister -f") == [f"lsregister -f {program.parents[2]}"]


def test_the_app_becomes_the_real_command(mac: ScratchMac) -> None:
    said = 'echo $$; printf "%s\\n" "$@"; exit 7'
    command = ["/bin/sh", "-c", said, "sh", "two words", ""]
    assert install(mac, job={**JOB, "ProgramArguments": command}).returncode == 0
    with subprocess.Popen(
        mac.job(LABEL)["ProgramArguments"], stdout=subprocess.PIPE, text=True
    ) as item:
        out, _ = item.communicate(timeout=30)
    assert out == f"{item.pid}\ntwo words\n\n"
    assert item.returncode == 7


@pytest.mark.parametrize(
    "name", ["uv", "python3", "Python3.13", "node", "sh", "bash", "env"]
)
def test_the_name_of_what_runs_it_is_refused(mac: ScratchMac, name: str) -> None:
    done = install(mac, name)
    assert done.returncode == 1 and name in done.stderr
    assert not mac.agents.exists() and not mac.calls("launchctl")


def test_the_app_is_rebuilt_only_when_the_launcher_or_the_name_changes(
    mac: ScratchMac, tmp_path: Path
) -> None:
    install(mac)
    other_command = {**JOB, "ProgramArguments": ["/opt/homebrew/bin/uv", "--version"]}
    assert install(mac, job=other_command).returncode == 0
    assert signings(mac) == 1
    assert mac.job(LABEL)["ProgramArguments"][1:] == [
        "/opt/homebrew/bin/uv",
        "--version",
    ]

    copy = tmp_path / "newer"
    copy.mkdir()
    shutil.copy(TOOL, copy)
    launcher = (HERE / "launcher.c").read_text()
    (copy / "launcher.c").write_text(launcher.replace("return 127", "return 126"))
    assert install(mac, tool=copy / TOOL.name).returncode == 0
    assert signings(mac) == 2

    assert install(mac, "Cockpit First Mate", tool=copy / TOOL.name).returncode == 0
    assert signings(mac) == 3
    assert [app.name for app in mac.apps.iterdir()] == ["Cockpit First Mate.app"]


def test_without_a_signature_the_running_item_is_left_alone(mac: ScratchMac) -> None:
    mac.agents.mkdir(parents=True)
    old = mac.agents / f"{LABEL}.plist"
    old.write_bytes(plistlib.dumps(JOB))
    (mac.home / "identities").write_text("     0 valid identities found\n")
    done = install(mac)
    assert done.returncode == 1 and "Apple Development" in done.stderr
    assert old.read_bytes() == plistlib.dumps(JOB)
    assert not mac.calls("launchctl")


def test_a_name_belongs_to_one_item(mac: ScratchMac) -> None:
    install(mac)
    done = install(mac, job={**JOB, "Label": "com.example.printer"})
    assert done.returncode == 1 and LABEL in done.stderr
    assert mac.bundle_id(NAME) == LABEL and mac.loaded() == [LABEL]


def test_status_tells_a_named_item_from_one_that_shows_as_uv(mac: ScratchMac) -> None:
    mac.agents.mkdir(parents=True)
    (mac.agents / f"{LABEL}.plist").write_bytes(plistlib.dumps(JOB))
    before = status(mac)
    assert before["starts"] == "uv"
    assert "the plist does not start the item's own app" in before["problems"]
    install(mac)
    assert status(mac) == {
        "label": LABEL,
        "starts": "Cockpit Mate",
        "command": JOB["ProgramArguments"],
        "problems": [],
    }


def test_uninstall_leaves_nothing_behind(mac: ScratchMac) -> None:
    install(mac)
    assert mac.run(sys.executable, TOOL, "uninstall", LABEL).returncode == 0
    assert mac.loaded() == [] and not list(mac.agents.iterdir())
    assert not list(mac.apps.iterdir())
