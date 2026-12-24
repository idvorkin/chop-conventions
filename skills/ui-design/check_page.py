#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["playwright==1.58.0"]
# ///
"""Open a page at phone width and list where it breaks the ui-design rules.

    check_page.py <url-or-file> [--width 390] [--wait MS] [--json]

Checks text sizes, gaps, corners, tap targets, contrast (light and dark) and
sideways scroll. Exits 0 when clean, 1 with findings, 2 when the page would not
open. It can't see hover states, iframes, closed menus or text over pictures.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

TEXT = {28, 20, 17, 15, 13, 12}
GAPS = {4, 8, 12, 16, 24, 32}
CORNERS = {8, 12, 16}
TAP = 44
HAIRLINE = 2  # px; borders and optical nudges, not gaps
CLEARANCE = 48  # px and up: room left for a fixed bar, not a gap

# Returns raw measurements only. What counts as a problem is decided in judge().
MEASURE_JS = r"""
() => {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 1;
  const ctx = canvas.getContext('2d', {willReadFrequently: true});
  const rgba = (color) => {
    ctx.clearRect(0, 0, 1, 1);
    ctx.fillStyle = color;
    ctx.fillRect(0, 0, 1, 1);
    const [r, g, b, a] = ctx.getImageData(0, 0, 1, 1).data;
    return [r, g, b, a / 255];
  };
  const over = (top, under) => [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])).concat(1);
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1 && el.checkVisibility({opacityProperty: true, visibilityProperty: true});
  };
  const name = (el) => {
    const label = (el.getAttribute('aria-label') || el.innerText || el.value || '').trim().replace(/\s+/g, ' ');
    const cls = typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/)[0] : '';
    return el.tagName.toLowerCase() + (el.id ? '#' + el.id : cls) + (label ? ` "${label.slice(0, 30)}"` : '');
  };
  // What the browser paints when nothing sets a background: follows the page's color-scheme.
  const probe = document.body.appendChild(document.createElement('i'));
  probe.style.background = 'Canvas';
  const blank = rgba(getComputedStyle(probe).backgroundColor);
  probe.remove();
  // The colour behind el, or null when a picture or gradient is in the way.
  const backdrop = (el) => {
    const layers = [];
    for (let e = el; e; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.backgroundImage !== 'none') return null;
      const c = rgba(s.backgroundColor);
      if (c[3] > 0) layers.push(c);
      if (c[3] === 1) break;
    }
    return layers.reverse().reduce((under, top) => over(top, under), blank);
  };
  const opacity = (el) => {
    let o = 1;
    for (let e = el; e; e = e.parentElement) o *= Number(getComputedStyle(e).opacity);
    return o;
  };

  const out = {text: [], gaps: [], corners: [], taps: [], wide: []};
  const all = [...document.body.querySelectorAll('*')].filter((el) => !el.closest('svg') && visible(el));
  const GAP_PROPS = ['padding-top', 'padding-right', 'padding-bottom', 'padding-left',
    'margin-top', 'margin-right', 'margin-bottom', 'margin-left', 'row-gap', 'column-gap'];

  for (const el of [document.body, ...all]) {
    const s = getComputedStyle(el);
    const field = el.matches('input:not([type=checkbox], [type=radio], [type=range], [type=color]), textarea, select');
    const ownText = [...el.childNodes].some((n) => n.nodeType === 3 && n.data.trim());
    if (ownText || field) {
      const bg = backdrop(el);
      const ink = rgba(s.color);
      ink[3] *= opacity(el);
      out.text.push({name: name(el), size: parseFloat(s.fontSize), weight: Number(s.fontWeight),
        disabled: el.matches(':disabled, [aria-disabled=true]'), ink: bg && over(ink, bg), bg});
    }
    const styles = el.computedStyleMap();  // unlike getComputedStyle, keeps auto and % apart from px
    for (const prop of GAP_PROPS) {
      const v = styles.get(prop);
      if (v && v.unit === 'px' && v.value) out.gaps.push({name: name(el), prop, px: Math.abs(v.value)});
    }
    const r = el.getBoundingClientRect();
    const radius = s.borderTopLeftRadius;
    if (parseFloat(radius)) {
      const round = radius.includes('%') || parseFloat(radius) >= Math.min(r.width, r.height) / 2 - 0.5;
      out.corners.push({name: name(el), px: parseFloat(radius), round});
    }
    if (r.right > innerWidth + 1) {
      let clipped = false;
      for (let e = el.parentElement; e && e !== document.body; e = e.parentElement) {
        if (getComputedStyle(e).overflowX !== 'visible') { clipped = true; break; }
      }
      if (!clipped) out.wide.push({name: name(el), right: Math.round(r.right)});
    }
  }

  const TAPPABLE = 'a[href], button, input:not([type=hidden]), select, textarea, summary, [onclick], ' +
    '[role=button], [role=link], [role=tab], [role=checkbox], [role=radio], [role=switch], [role=menuitem]';
  const tappable = [...document.body.querySelectorAll(TAPPABLE)].filter(
    (el) => !el.closest('svg') && el.getBoundingClientRect().width > 0 && el.checkVisibility({visibilityProperty: true}));
  for (const el of tappable) {
    const label = el.labels && el.labels[0];
    const prose = el.tagName === 'A' && getComputedStyle(el).display === 'inline' &&
      [...el.parentElement.childNodes].some((n) => n.nodeType === 3 && /\w/.test(n.data));
    if (prose) continue;  // a link inside a sentence
    el.scrollIntoView({block: 'center', behavior: 'instant'});
    const r = el.getBoundingClientRect();
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    // A small control may still have a big tap area (a label, or padding on ::before), so ask the browser.
    const reaches = (dx, dy) => {
      const hit = document.elementFromPoint(cx + dx, cy + dy);
      return !!hit && (el.contains(hit) || (!!label && label.contains(hit)));
    };
    const wideOk = r.width >= 44 || (reaches(-21, 0) && reaches(21, 0));
    const tallOk = r.height >= 44 || (reaches(0, -21) && reaches(0, 21));
    out.taps.push({name: name(el), w: Math.round(r.width), h: Math.round(r.height), ok: wideOk && tallOk});
  }
  scrollTo(0, 0);
  out.scrollWidth = document.documentElement.scrollWidth;
  out.innerWidth = innerWidth;
  out.viewportTag = !!document.querySelector('meta[name=viewport]');
  return out;
}
"""


def luminance(rgb: list[float]) -> float:
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        for c in (v / 255 for v in rgb[:3])
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: list[float], b: list[float]) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def needed_contrast(size: float, weight: int) -> float:
    """WCAG AA: large text is 18 pt (24 px), or 14 pt (18.66 px) when bold."""
    return 3.0 if size >= 24 or (size >= 18.66 and weight >= 700) else 4.5


def off_scale(items: list[tuple[float, str]], allowed: set[int]) -> list[str]:
    """One line per value not in `allowed`, most used first, each with one example."""
    counts: Counter[float] = Counter()
    example: dict[float, str] = {}
    for px, name in items:
        px = round(px, 1)
        if px not in allowed:
            counts[px] += 1
            example.setdefault(px, name)
    return [f"{px:g} px, {n}x, e.g. {example[px]}" for px, n in counts.most_common()]


def judge_contrast(m: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for t in m["text"]:
        if t["disabled"] or t["bg"] is None:
            continue
        ratio, need = (
            contrast(t["ink"], t["bg"]),
            needed_contrast(t["size"], t["weight"]),
        )
        if ratio < need:
            found.append(f"{ratio:.1f}, needs {need:g}: {t['name']}")
    return list(dict.fromkeys(found))


def judge(light: dict[str, Any], dark: dict[str, Any]) -> dict[str, list[str]]:
    """Findings per rule; an empty list means the rule holds."""
    sideways: list[str] = []
    if not light["viewportTag"]:
        sideways.append(
            'no <meta name="viewport">, so a phone lays the page out at desktop width'
        )
    if light["scrollWidth"] > light["innerWidth"]:
        sideways.append(
            f"page is {light['scrollWidth']} px wide on a {light['innerWidth']} px screen"
        )
        sideways += [f"reaches {w['right']} px: {w['name']}" for w in light["wide"]]
    return {
        "text sizes": off_scale([(t["size"], t["name"]) for t in light["text"]], TEXT),
        "gaps": off_scale(
            [
                (g["px"], f"{g['prop']} on {g['name']}")
                for g in light["gaps"]
                if HAIRLINE < g["px"] < CLEARANCE
            ],
            GAPS,
        ),
        "corners": off_scale(
            [(c["px"], c["name"]) for c in light["corners"] if not c["round"]], CORNERS
        ),
        "tap targets": [
            f"{t['w']}x{t['h']}: {t['name']}" for t in light["taps"] if not t["ok"]
        ],
        "contrast, light": judge_contrast(light),
        "contrast, dark": judge_contrast(dark),
        "sideways scroll": sideways,
    }


def unreadable_backgrounds(m: dict[str, Any]) -> int:
    return sum(1 for t in m["text"] if t["bg"] is None)


def no_dark_mode(light: dict[str, Any], dark: dict[str, Any]) -> bool:
    colours = [[(t["ink"], t["bg"]) for t in m["text"]] for m in (light, dark)]
    return colours[0] == colours[1]


def measure(url: str, width: int, wait: int) -> tuple[dict[str, Any], dict[str, Any]]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": 844}, color_scheme="light"
        )
        page.goto(url)
        page.wait_for_timeout(wait)
        light = page.evaluate(MEASURE_JS)
        page.emulate_media(color_scheme="dark")
        page.wait_for_timeout(wait)
        dark = page.evaluate(MEASURE_JS)
        browser.close()
    return light, dark


def report(
    findings: dict[str, list[str]], unknown: int, same_in_dark: bool, limit: int = 8
) -> str:
    lines: list[str] = []
    for rule, found in findings.items():
        lines.append(
            f"{'FIX' if found else 'ok '}  {rule}"
            + (f": {len(found)}" if found else "")
        )
        lines += [f"       {f}" for f in found[:limit]]
        if len(found) > limit:
            lines.append(f"       … {len(found) - limit} more (--json lists all)")
    if unknown:
        lines.append(
            f"?    contrast not measured on {unknown} pieces of text over a picture or gradient: look at them"
        )
    if same_in_dark:
        lines.append("?    text looks the same in dark mode: the page may not have one")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("page", help="URL, or path to an HTML file")
    parser.add_argument("--width", type=int, default=390)
    parser.add_argument(
        "--wait", type=int, default=500, help="ms to let the page settle after loading"
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    url = args.page if "://" in args.page else Path(args.page).resolve().as_uri()
    try:
        light, dark = measure(url, args.width, args.wait)
    except Exception as e:  # any browser failure means "not checked", never "clean"
        print(f"could not check {url}: {e}", file=sys.stderr)
        print("No browser? uvx playwright@1.58.0 install chromium", file=sys.stderr)
        return 2
    findings, unknown, same = (
        judge(light, dark),
        unreadable_backgrounds(light),
        no_dark_mode(light, dark),
    )
    if args.json:
        print(
            json.dumps(
                {
                    "page": url,
                    "findings": findings,
                    "contrast_unknown": unknown,
                    "no_dark_mode": same,
                },
                indent=2,
            )
        )
    else:
        print(report(findings, unknown, same))
    return 1 if any(findings.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
