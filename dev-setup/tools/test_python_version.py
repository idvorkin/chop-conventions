"""Every script asks uv for the repo's one Python version, and the safety guard needs no uv."""

import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WANTED = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"][
    "requires-python"
]
GUARD = "dev-setup/hooks/git_safety_guard.py"
STARTED_BY_PYTHON3 = {
    GUARD,  # must deny even where uv is missing
    # settings.json hooks that name python3 themselves
    "skills/harden-telegram/server/hooks/log-telegram-inbound.py",
    "skills/harden-telegram/server/hooks/log-telegram.py",
}


def test_every_script_asks_for_the_same_python() -> None:
    wrong = []
    for root in ("dev-setup", "skills"):
        for path in (ROOT / root).rglob("*.py"):
            name = str(path.relative_to(ROOT))
            text = path.read_text()
            if name in STARTED_BY_PYTHON3 or path.name.startswith("test_"):
                continue
            asked = re.findall(r'^# requires-python = "(.*)"$', text, re.M)
            if (text.startswith("#!") or asked) and (
                asked != [WANTED] or "uv run --script" not in text.splitlines()[0]
            ):
                wrong.append((name, asked))
    assert not wrong


def test_guard_denies_where_uv_is_missing() -> None:
    done = subprocess.run(
        [ROOT / GUARD],
        input=json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "git reset --hard"}}
        ),
        env={**os.environ, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert '"deny"' in done.stdout, done.stderr
