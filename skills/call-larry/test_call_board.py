import io
import json
import time
from pathlib import Path

import call_board
import pytest


def test_the_page_gets_the_board_and_only_web_links(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    picture = tmp_path / "choices.png"
    picture.write_bytes(b"picture")
    board = {
        "now": "Merging",
        "you": [
            {
                "text": "Merge it?",
                "url": "javascript:alert(1)",
                "steps": ["Look", "Say yes"],
            }
        ],
        "running": [{"text": "Camera", "image": str(picture), "on": "mbp"}],
        "done": [{"text": "Mic", "url": "https://example.com/1"}],
    }
    monkeypatch.setattr(call_board, "FOLDER", tmp_path / "board")
    call = tmp_path / "2026-12-25-102237"
    call.mkdir()
    monkeypatch.setattr(call_board, "call_under_way", lambda: (call, 1000.0))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(board)))
    monkeypatch.setattr("sys.argv", ["call_board.py"])
    before = time.time()
    assert call_board.main() == 0
    sent = (tmp_path / "board" / "board.js").read_text().strip()
    shown = json.loads(sent.removeprefix("board(").removesuffix(");"))
    assert shown["started"] == 1000.0
    assert shown["prompt"].startswith("Voice, for this whole call:")
    assert before <= shown["updated"] <= time.time()
    assert shown["you"] == [{"text": "Merge it?", "steps": ["Look", "Say yes"]}]
    (camera,) = shown["running"]
    assert camera["text"] == "Camera"
    assert "MBP" in camera["on"]
    assert (tmp_path / "board" / camera["image"]).read_bytes() == b"picture"
    assert shown["done"] == [{"text": "Mic", "url": "https://example.com/1"}]
    assert (tmp_path / "board" / "index.html").is_file()
    kept = json.loads((call / "board.json").read_text())
    assert call_board.as_text(kept, call.name).splitlines()[2:] == [
        "**Needs the user: 1**",
        "- Merge it?",
        "",
        "**Still running: 1**",
        "- Camera (MBP)",
        "",
        "**Done on this call: 1**",
        "- Mic https://example.com/1",
    ]


def test_send_takes_a_thread_and_a_cut_off_send_posts_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[str] = []
    monkeypatch.setattr(call_board, "send", lambda thread: sent.append(thread) or 0)
    monkeypatch.setattr("sys.argv", ["call_board.py", "--send", "t-1"])
    assert call_board.main() == 0 and sent == ["t-1"]
    for cut_off in (["--send"], ["--sen", "t-1"]):
        monkeypatch.setattr("sys.argv", ["call_board.py", *cut_off])
        with pytest.raises(SystemExit) as ended:
            call_board.main()
        assert ended.value.code == 2 and sent == ["t-1"]


def test_what_is_stuck_comes_first_and_what_is_queued_last() -> None:
    board = call_board.cleaned(
        {
            "running": [
                {"text": "Later", "state": "queued"},
                "Now",
                {"text": "Waits for a key", "state": "stuck"},
            ]
        }
    )
    assert [item["text"] for item in board["running"]] == [
        "Waits for a key",
        "Now",
        "Later",
    ]
    message = call_board.as_text(board, "today")
    assert "Waits for a key [stuck]" in message
    assert "- Now\n" in message
