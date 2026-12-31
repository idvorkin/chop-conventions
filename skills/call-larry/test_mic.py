"""mic.swift against a stand-in for the Mac's sound system (test_mic_coreaudio.c)."""

import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from threading import Timer

import pytest

HERE = Path(__file__).resolve().parent
BUILT_IN = "BuiltInMicrophoneDevice|MacBook Air Microphone|bltn|"
# Under the name its older drivers give it: only the UID is the same in every version.
PRIVATE_MIC = "com.idvorkin.logicalmic|Logical Mic|virt|"
CAMO = "CamoMicrophone|Camo Microphone|virt|"
USB_MIC = "AppleUSBAudioEngine:Maker:USB Mic:110000:1|USB Mic|usb |"

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("swiftc") is None,
    reason="needs a Mac with the Swift compiler",
)


@pytest.fixture(scope="module")
def mic(tmp_path_factory: pytest.TempPathFactory) -> Path:
    built = tmp_path_factory.mktemp("mic")
    sound, tool = built / "coreaudio.o", built / "mic"
    source = HERE / "test_mic_coreaudio.c"
    subprocess.run(["clang", "-c", source, "-o", sound], check=True)
    subprocess.run(["swiftc", HERE / "mic.swift", sound, "-o", tool], check=True)
    # A CoreAudio call the stand-in lacks would reach the real devices of the Mac that runs the test.
    missing = subprocess.run(["nm", "-u", tool], capture_output=True, check=True).stdout
    assert b"_Audio" not in missing
    return tool


def in_use_after(
    mic: Path, folder: Path, *args: str, inputs: Sequence[str], plugged_in: str = ""
) -> str:
    """The input in use once mic has dealt with `inputs`, and then with `plugged_in`. It says one line for each."""
    devices = folder / "devices"
    devices.write_text("".join(f"{i}\n" for i in inputs))
    with subprocess.Popen(
        [mic, *args],
        env=os.environ | {"MIC_DEVICES": str(devices)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stdin and process.stdout
        give_up = Timer(30, process.kill)
        give_up.start()
        assert process.stdout.readline()
        if plugged_in:
            process.stdin.write(f"{plugged_in}\n")
            process.stdin.flush()
            assert process.stdout.readline()
        process.stdin.close()
        process.wait()
        give_up.cancel()
    used = [line for line in devices.read_text().splitlines() if line.endswith("*")]
    assert len(used) == 1
    return used[0].removesuffix("*")


# The intent: Private Mic's owner logs in with a USB mic plugged in, and nobody else is heard.
who_keeps_it = pytest.mark.parametrize(
    ("in_use", "expected"),
    [(PRIVATE_MIC, PRIVATE_MIC), (BUILT_IN, USB_MIC), (CAMO, USB_MIC)],
    ids=["private mic stays", "built-in mic gives way", "other virtual mic gives way"],
)


@pytest.mark.parametrize("args", [[], ["watch"]], ids=["mic", "mic watch"])
@who_keeps_it
def test_only_private_mic_keeps_the_input_from_a_connected_usb_mic(
    mic: Path, tmp_path: Path, args: list[str], in_use: str, expected: str
) -> None:
    inputs = [i + "*" * (i == in_use) for i in (BUILT_IN, PRIVATE_MIC, CAMO, USB_MIC)]
    assert in_use_after(mic, tmp_path, *args, inputs=inputs) == expected


@who_keeps_it
def test_only_private_mic_keeps_the_input_when_a_usb_mic_is_plugged_in(
    mic: Path, tmp_path: Path, in_use: str, expected: str
) -> None:
    inputs = [i + "*" * (i == in_use) for i in (BUILT_IN, PRIVATE_MIC, CAMO)]
    used = in_use_after(mic, tmp_path, "watch", inputs=inputs, plugged_in=USB_MIC)
    assert used == expected
