#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# dependencies = []
# ///
"""Every test_*.py under skills/ and dev-setup/, minus @pytest.mark.slow: `just fast-test`.

One pytest per directory (two of them hold a file of the same name), four at a
time, in one throwaway uv environment on this script's own Python: the system
python3 has neither pytest, typer nor the Telegram bot's deps. numpy, pillow and
scipy are for tests that skip themselves without them. Every directory runs,
even after a failure.
"""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DEPS = (
    "pytest typer python-telegram-bot aiosqlite numpy pillow scipy"  # one --with each
).split()
PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"


def run(test_dir: str) -> subprocess.CompletedProcess[str]:
    withs = [arg for dep in DEPS for arg in ("--with", dep)]
    pytest = ["python", "-m", "pytest", "-q", "-rs", "-m", "not slow", test_dir]
    return subprocess.run(
        ["uv", "run", "--quiet", "--no-project", "--python", PYTHON, *withs, *pytest],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def main() -> int:
    dirs = sorted(
        {
            str(path.parent)
            for root in ("skills", "dev-setup")
            for path in Path(root).rglob("test_*.py")
        }
    )
    failed = []
    with ThreadPoolExecutor(4) as pool:
        for test_dir, done in zip(dirs, pool.map(run, dirs)):
            print(f"{test_dir}\n{done.stdout}", flush=True)
            if done.returncode:
                failed.append(test_dir)
    if failed:
        print("FAILED:", *failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
