"""Asking for help, or a mistyped option, must not begin a script's work.

Intent: on 2027-01-01 Larry found that `call_larry.py --help` would switch the microphone and open a thread.
"""

import inspect
from types import ModuleType, SimpleNamespace
from typing import Any, NoReturn

import call_audit
import call_board
import call_larry
import call_music
import call_retro
import call_update
import infinitary_send
import pytest

SCRIPTS = [
    call_audit,
    call_board,
    call_larry,
    call_music,
    call_retro,
    call_update,
    infinitary_send,
]


def begins(*_: Any, **__: Any) -> NoReturn:
    pytest.fail("it began its work")


class Untouched:
    """Standard input that nobody may read."""

    def __getattr__(self, name: str) -> NoReturn:
        begins()


def no_work(monkeypatch: pytest.MonkeyPatch, script: ModuleType) -> None:
    """Stand in for all that `main` can begin: the script's own functions, its input, a search for files, a command."""
    for name, part in list(vars(script).items()):
        if inspect.isfunction(part) and part.__module__ == script.__name__:
            if name != "main":
                monkeypatch.setattr(script, name, begins)
    monkeypatch.setattr("sys.stdin", Untouched())
    monkeypatch.setattr("subprocess.Popen", begins)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "a-session")
    if hasattr(script, "PROJECTS"):
        monkeypatch.setattr(script, "PROJECTS", SimpleNamespace(glob=begins))


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.__name__)
@pytest.mark.parametrize("option", ["--help", "-h", "--unknown"])
def test_an_option_ends_before_any_work(
    script: ModuleType,
    option: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    no_work(monkeypatch, script)
    monkeypatch.setattr("sys.argv", [f"{script.__name__}.py", option])
    with pytest.raises(SystemExit) as ended:
        script.main()
    out, error = capsys.readouterr()
    about = (script.__doc__ or "").strip()
    if option == "--unknown":
        assert ended.value.code == 2 and not out
        assert about in error and "unrecognized arguments: --unknown" in error
    else:
        assert ended.value.code == 0 and not error
        assert "usage:" in out and about in out
