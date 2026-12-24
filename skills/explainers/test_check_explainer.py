"""Fast tests cover quotations and links; the slow one looks at a page in Chromium:

uv run --no-project --with pytest --with pillow --with playwright==1.58.0 pytest -m slow skills/explainers
"""

from pathlib import Path

import check_explainer
import pytest
from check_explainer import Page, check_links, check_words, page_text, quoted_in

SOURCE = b"""<p>The day is <b>1.5</b> ms too long, and nobody&#8217;s clock
agrees. We stopped the clocks for a while.</p><script>secret words here</script>"""


@pytest.mark.parametrize(
    "words, found",
    [
        ("nobody's clock agrees", True),
        ("NOBODY’S clock agrees.", True),
        ("The day … nobody’s clock", True),
        ("nobody’s clock … The day", False),  # pieces out of order
        ("nobody’s watch agrees", False),
        ("15 ms too long", False),  # a lost decimal point is a different number
        ("secret words", False),
        ("…", False),
    ],
)
def test_quoted_in(words: str, found: bool) -> None:
    assert quoted_in(words, page_text(SOURCE)) is found


def words_of(markup: str, tmp_path: Path) -> tuple[list[str], list[str]]:
    copy = tmp_path / "copy.html"
    copy.write_bytes(SOURCE)
    page = Page()
    page.feed(markup)
    return check_words(page, {"https://a.test/x": str(copy)})


def test_good_quotation_passes_and_fragment_is_ignored(tmp_path: Path) -> None:
    assert not words_of(
        '<p>So <a href="https://a.test/x#s2"><q>We <em>stopped</em> the clocks</q></a>.',
        tmp_path,
    )[0]


def test_changed_unlinked_and_loose_quotations_are_found(tmp_path: Path) -> None:
    bad, notes = words_of(
        '<a href="https://a.test/x"><q>We halted the clocks</q></a> <q>We stopped</q> <p>He said “we stopped them all then” twice</p>',
        tmp_path,
    )
    assert [b.split(":")[0].split(" https")[0] for b in bad] == [
        "not in",
        "no source link around",
    ]
    assert (
        notes[1]
        == 'in quotation marks but not in a <q>, so not checked: "we stopped them all then"'
    )


def test_unreadable_source_is_a_finding(tmp_path: Path) -> None:
    page = Page()
    page.feed('<a href="https://a.test/x"><q>We stopped</q></a>')
    bad, notes = check_words(page, {"https://a.test/x": str(tmp_path / "nowhere")})
    assert len(bad) == 2
    assert notes == ["0 of 1 quotations found in their sources"]


def test_links(tmp_path: Path) -> None:
    (tmp_path / "style.css").touch()
    page = Page()
    page.feed(
        '<link href="style.css"><img src="gone.webp"><a href="#top">x</a><a href="#nope">y</a><main id="top">'
    )
    assert check_links(page, tmp_path)[0] == [
        "no such place on the page: #nope",
        "missing file: gone.webp",
    ]


PICTURE = """<!doctype html><meta name="viewport" content="width=device-width"><style>
body { margin: 0; font: 18px/1.5 sans-serif; background: #fff; color: #111 }
.scene { position: relative; height: 300px }
.scene div { position: absolute; inset: 0; background: linear-gradient(#000, #000) }
.scene p { position: absolute; top: 40px; left: 20px; margin: 0 }
</style><p>Plain and readable</p>
<div class="scene"><div></div><p>Dark on a dark picture</p></div>
<div class="scene"><div></div><p style="color: #fff">White on a dark picture</p></div>"""


@pytest.mark.slow
def test_look_sees_text_over_a_neighbouring_picture(tmp_path: Path) -> None:
    file = tmp_path / "index.html"
    file.write_text(PICTURE)
    bad = check_explainer.look(file)
    assert len(bad) == len(check_explainer.WIDTHS)
    assert all("Dark on a dark" in b for b in bad)
    file.write_text(PICTURE + '<div style="width: 900px">wide</div>')
    assert "390: scrolls sideways, 900 px wide" in check_explainer.look(file)


@pytest.mark.slow
def test_look_sees_a_picture_on_top_of_text(tmp_path: Path) -> None:
    file = tmp_path / "index.html"
    # Clear of the text on a phone and a computer, across it on an iPad.
    markup = """<!doctype html><meta name="viewport" content="width=device-width"><style>
body { margin: 0; color: #000 } p { width: 700px; max-width: 100% }
img { display: block; width: 90px; height: 90px }
@media (min-width: 801px) { img { position: absolute; top: 0; right: 200px } }</style>
<p>A line of words long enough to reach well across the page on a wide screen, and then on to the next line.</p>
<img src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'/%3E" alt="">"""
    file.write_text(markup)
    covered = [b for b in check_explainer.look(file) if " is on " in b]
    assert [b.split(":")[0] for b in covered] == ["834"]
    file.write_text(markup.replace("<img", "<img data-with-text"))
    assert not [b for b in check_explainer.look(file) if " is on " in b]
