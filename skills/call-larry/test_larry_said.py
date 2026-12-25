from pathlib import Path

import larry_said
import pytest


def test_each_answer_is_said_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    thread = [{"id": "a", "author": "larry", "text": "one"}]
    monkeypatch.setattr(larry_said, "SEEN", tmp_path / "said")
    monkeypatch.setattr(larry_said, "answers", lambda _: list(thread))
    assert [m["text"] for m in larry_said.fresh("t")] == ["one"]
    assert larry_said.fresh("t") == []
    thread.append({"id": "b", "author": "larry", "text": "two"})
    assert [m["text"] for m in larry_said.fresh("t")] == ["two"]
