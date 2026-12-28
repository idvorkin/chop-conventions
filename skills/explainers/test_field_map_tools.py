"""check_links.py and vtt_to_blocks.py on invented pages and captions; no network."""

import importlib.util
from pathlib import Path
from types import ModuleType

HERE = Path(__file__).resolve().parent


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cues(tmp_path: Path, *cues: str) -> list[str]:
    """The text left of each cue; every cue lasts a second."""
    vtt = tmp_path / "v.vtt"
    vtt.write_text(
        "WEBVTT\nKind: captions\nLanguage: en\n\n"
        + "\n\n".join(
            f"00:00:{i:02d}.000 --> 00:00:{i + 1:02d}.000\n{text}"
            for i, text in enumerate(cues)
        )
        + "\n"
    )
    return [text for _, text in _load("vtt_to_blocks").parse_vtt(str(vtt))]


def test_rolling_captions_with_entities_are_not_repeated(tmp_path: Path) -> None:
    assert _cues(
        tmp_path,
        "&gt;&gt; Q&amp;A is next",
        "&gt;&gt; Q&amp;A is next\nso ask away",
    ) == [">> Q&A is next", "so ask away"]


def test_a_short_line_does_not_eat_the_next_word(tmp_path: Path) -> None:
    assert _cues(tmp_path, "What can\nI", "It is late", "read this", "his notes") == [
        "What can I",
        "It is late",
        "read this",
        "his notes",
    ]
    assert _cues(tmp_path, "read this", "his") == ["read this", "his"]


def test_internal_links_may_have_a_query(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(
        '<h2 id="a"></h2><a href="?tag=x">t</a><a href="index.html?tag=x#a">u</a>'
        '<a href="gone.html?tag=x">v</a>'
    )
    bad, _ = _load("check_links").internal(str(tmp_path))
    assert bad == [("index.html", "gone.html?tag=x")]


def test_external_links_are_decoded(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(
        '<a href="https://example.com/bill?id=1&amp;term=2025">t</a>'
    )
    _, ext = _load("check_links").internal(str(tmp_path))
    assert ext == ["https://example.com/bill?id=1&term=2025"]
