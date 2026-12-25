"""Unit tests for publish-gist.py. Publishes nothing."""

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "publish_gist", Path(__file__).with_name("publish-gist.py")
)
assert spec and spec.loader
publish_gist = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publish_gist)


def test_images_come_from_the_pages_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page, cwd = tmp_path / "page", tmp_path / "cwd"
    for directory in (page, cwd):
        directory.mkdir()
        (directory / "hero.jpg").touch()
    (cwd / "private.jpg").touch()
    monkeypatch.chdir(cwd)
    found = publish_gist.resolve_page_images(["hero.jpg", "private.jpg"], page)
    assert found == [page / "hero.jpg"]
