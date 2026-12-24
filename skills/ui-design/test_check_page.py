"""Fast tests cover the rules; the slow ones open a good and a bad page in Chromium:

uv run --no-project --with pytest --with playwright==1.58.0 pytest -m slow skills/ui-design
"""

from pathlib import Path
from typing import Any

import check_page
import pytest

HEAD = '<!doctype html><html lang="en"><meta name="viewport" content="width=device-width,initial-scale=1"><style>'

GOOD = (
    HEAD
    + """
:root { color-scheme: light dark; --ink: #1c1c1e; --card: #f2f2f7; --page: #fff; --link: #0057b8 }
@media (prefers-color-scheme: dark) { :root { --ink: #f2f2f7; --card: #1c1c1e; --page: #000; --link: #7ab8ff } }
* { box-sizing: border-box }
body { margin: 0 auto; max-width: 600px; padding: 16px; font: 17px/22px system-ui; color: var(--ink); background: var(--page) }
h1 { font: 700 28px/34px system-ui; margin: 0 0 16px }
p { margin: 0 0 8px }
a { color: var(--link) }
.card { background: var(--card); border-radius: 12px; padding: 16px }
button { min-height: 44px; border: 0; border-radius: 8px; padding: 0 16px; font: 600 17px/22px system-ui; background: var(--link); color: var(--page) }
.chip { position: relative; min-height: 32px; border-radius: 99px; margin: 8px 0 }
.chip::before { content: ""; position: absolute; inset: -8px 0 }
.row { overflow-x: auto; white-space: nowrap }
</style>
<h1>Seeds</h1>
<div class="card"><p>Sow the peas in March, says <a href="#">the almanac</a>.</p><button>Order peas</button></div>
<button class="chip">Peas only</button>
<div class="row">A long row that scrolls on its own, inside its box, and never pushes the page itself any wider.</div>
"""
)

BAD = (
    HEAD
    + """
body { margin: 0; padding: 10px; font: 14px/18px system-ui; color: #999; background: #fff }
.card { border-radius: 20px; padding: 16px; width: 500px }
button { height: 22px; border: 0; border-radius: 8px; padding: 0 4px; font-size: 9px; color: #000 }
</style>
<div class="card">Pale words <button>Order</button></div>
"""
)


def measurement(**changes: Any) -> dict[str, Any]:
    clean: dict[str, Any] = {
        "text": [],
        "gaps": [],
        "corners": [],
        "taps": [],
        "wide": [],
    }
    return (
        clean | {"scrollWidth": 390, "innerWidth": 390, "viewportTag": True} | changes
    )


def test_contrast_matches_wcag_reference_points() -> None:
    assert check_page.contrast([0, 0, 0], [255, 255, 255]) == pytest.approx(21)
    assert check_page.contrast([119, 119, 119], [255, 255, 255]) == pytest.approx(
        4.48, abs=0.01
    )


@pytest.mark.parametrize(
    ("size", "weight", "need"),
    [(17, 400, 4.5), (17, 700, 4.5), (20, 700, 3.0), (20, 600, 4.5), (24, 400, 3.0)],
)
def test_large_text_needs_less_contrast(size: float, weight: int, need: float) -> None:
    assert check_page.needed_contrast(size, weight) == need


def test_off_scale_counts_and_puts_the_most_used_first() -> None:
    found = check_page.off_scale(
        [(17, "p"), (14, "a"), (11, "b"), (11, "c")], check_page.TEXT
    )
    assert found == ["11 px, 2x, e.g. b", "14 px, 1x, e.g. a"]


def test_hairlines_bar_clearance_and_round_shapes_are_not_findings() -> None:
    m = measurement(
        gaps=[
            {"name": "p", "prop": "padding-top", "px": 1},
            {"name": "main", "prop": "padding-bottom", "px": 88},
        ],
        corners=[{"name": "i", "px": 99, "round": True}],
    )
    assert not any(check_page.judge(m, m).values())


def test_disabled_text_and_unknown_backgrounds_are_not_contrast_findings() -> None:
    pale = {
        "name": "p",
        "size": 17,
        "weight": 400,
        "ink": [200, 200, 200, 1],
        "bg": [255, 255, 255, 1],
    }
    m = measurement(
        text=[
            pale | {"disabled": True},
            pale | {"disabled": False, "bg": None, "ink": None},
        ]
    )
    assert check_page.judge(m, m)["contrast, light"] == []
    assert check_page.unreadable_backgrounds(m) == 1


def test_report_says_when_there_is_no_dark_mode() -> None:
    text = {
        "name": "p",
        "size": 17,
        "weight": 400,
        "disabled": False,
        "ink": [0, 0, 0, 1],
        "bg": [255, 255, 255, 1],
    }
    light = measurement(text=[text])
    dark = measurement(text=[text | {"ink": [255, 255, 255, 1], "bg": [0, 0, 0, 1]}])
    assert check_page.no_dark_mode(light, light)
    assert not check_page.no_dark_mode(light, dark)
    assert "same in dark" in check_page.report(check_page.judge(light, light), 0, True)


def test_missing_viewport_tag_is_a_finding() -> None:
    m = measurement(viewportTag=False)
    assert check_page.judge(m, m)["sideways scroll"]


def check(tmp_path: Path, html: str) -> dict[str, list[str]]:
    page = tmp_path / "page.html"
    page.write_text(html)
    return check_page.judge(*check_page.measure(page.as_uri(), 390, 0))


@pytest.mark.slow
def test_good_page_is_clean(tmp_path: Path) -> None:
    assert {rule: found for rule, found in check(tmp_path, GOOD).items() if found} == {}


@pytest.mark.slow
def test_bad_page_breaks_every_rule(tmp_path: Path) -> None:
    findings = check(tmp_path, BAD)
    assert [rule for rule, found in findings.items() if not found] == []
    assert any(line.startswith("9 px") for line in findings["text sizes"])
    assert any("20 px" in line for line in findings["corners"])
    assert any('button "Order"' in line for line in findings["tap targets"])
    assert any(".card" in line for line in findings["sideways scroll"])
