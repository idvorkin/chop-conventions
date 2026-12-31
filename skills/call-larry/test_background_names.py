"""The two background items here run under their own names.

Intent: on 2026-12-31 the user asked that macOS name a background item for what it is, not uv or a script's file name.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "background-item"))
from scratch_mac import ScratchMac  # noqa: E402

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("swiftc") is None,
    reason="needs a Mac with the Swift compiler",
)

RECEIVE = """[receive]
port = 47800
only_from = "travel-mac.example.ts.net"
public_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample"
note_command = ["infinitary-axi", "note"]
"""


@pytest.fixture
def mac(tmp_path: Path) -> ScratchMac:
    return ScratchMac(tmp_path)


def starts(mac: ScratchMac, name: str, command: list[str]) -> str:
    """The label of the one item loaded, once it is sure that its plist starts the app `name`."""
    [label] = mac.loaded()
    job = mac.job(label)
    program = mac.apps / f"{name}.app" / "Contents" / "MacOS" / name
    first, script, *rest = job["ProgramArguments"]
    # Foundation leaves /private off a temporary folder's path.
    assert first == str(program) and [str(Path(script).resolve()), *rest] == command
    assert job["AssociatedBundleIdentifiers"] == label == mac.bundle_id(name)
    assert job["RunAtLoad"] and job["KeepAlive"]
    return label


def is_gone(mac: ScratchMac) -> bool:
    return not (mac.loaded() or list(mac.agents.iterdir()) or list(mac.apps.iterdir()))


def test_the_call_receiver(mac: ScratchMac) -> None:
    settings = mac.home / ".config" / "call-larry" / "infinitary.toml"
    settings.parent.mkdir(parents=True)
    settings.write_text(RECEIVE)
    receiver = HERE / "infinitary_call_receiver.py"
    done = mac.run(receiver, "install")
    assert done.returncode == 0, done.stderr
    label = starts(mac, "Infinitary Call Receiver", [str(receiver), "run"])
    assert label.endswith(".infinitary-call-receiver")
    assert mac.run(receiver, "uninstall").returncode == 0
    assert is_gone(mac)


def test_the_microphone_switcher(mac: ScratchMac) -> None:
    mic = mac.home / ".local" / "bin" / "mic"
    mic.parent.mkdir(parents=True)
    subprocess.run(["swiftc", HERE / "mic.swift", "-o", mic], check=True)
    skills = mac.home / ".claude" / "skills"
    skills.mkdir(parents=True)
    (skills / "call-larry").symlink_to(HERE)
    done = mac.run(mic, "install")
    assert done.returncode == 0, done.stderr
    label = starts(mac, "Microphone Switcher", [str(mic.resolve()), "watch"])
    assert label == "com.idvorkin.mic"
    assert mac.run(mic, "uninstall").returncode == 0
    assert is_gone(mac)
