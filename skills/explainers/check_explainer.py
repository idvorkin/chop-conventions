#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["playwright==1.58.0", "pillow"]
# ///
"""Check what reading an explainer page can't: quotations, links, text over pictures, pictures over text.

    check_explainer.py <site>/index.html [--source URL=FILE]... [--no-look]

Quotations: every <q> must sit in the link to its source, <a href="..."><q>words</q></a>,
and appear there word for word ([...] or an ellipsis may join two pieces). Longer runs in
quotation marks outside a <q> are listed too, for you to judge: invented speech is fine. PDFs need pdftotext on PATH. When a site
refuses scripts, save the page yourself and pass --source URL=FILE.

Look: at 390 and 1280 px wide, sideways scroll, and the contrast of every line of text
against the pixels really painted behind it: pictures, gradients, overlapping layers.
Text sizes, tap areas and dark mode are ui-design's check_page.py.

Exits 0 when clean, 1 with findings, 2 when the page could not be looked at.
"""

import argparse
import html
import io
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from functools import partial
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ui-design"))
from check_page import contrast, needed_contrast  # noqa: E402

VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}
AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
SAMPLES = (48, 8)  # points looked at behind one line of text
BAD_SHARE = 0.05  # of those points; below this it is an edge or a speck


class Page(HTMLParser):
    """Collects quotations with the link around them, loose text, links and ids."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, str]] = []
        self.quotes: list[tuple[str, str]] = []  # (source link or "", words)
        self.loose = ""
        self.links: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if a.get("id"):
            self.ids.add(a["id"])
        self.links += [a[k] for k in ("href", "src") if a.get(k)]
        if tag == "q" and not self.inside("q"):
            self.quotes.append((self.inside("a"), ""))
        if tag not in VOID:
            self.stack.append((tag, a.get("href", "")))

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        if tag in {"p", "li", "h1", "h2", "h3", "td", "div", "figcaption"}:
            self.loose += "\n"

    def handle_data(self, data: str) -> None:
        if self.inside("script") or self.inside("style"):
            return
        if self.inside("q"):
            source, words = self.quotes[-1]
            self.quotes[-1] = (source, words + data)
        else:
            self.loose += data

    def inside(self, tag: str) -> str:
        """The nearest open `tag`: its href, or "yes" when it has none; "" when not inside one."""
        return next((href or "yes" for t, href in reversed(self.stack) if t == tag), "")


def norm(text: str) -> str:
    """Letters, digits and decimal points, so markup, quote marks and line-end hyphens can't hide a match."""
    text = re.sub(r"\]\([^)]*\)", "]", html.unescape(text))  # Markdown link targets
    return re.sub(r"(?!(?<=\d)\.(?=\d))[\W_]", "", text).lower()


def quoted_in(words: str, source: str) -> bool:
    """`source` is already normalised. Pieces around an ellipsis must appear in order."""
    at = 0
    pieces = [p for p in (norm(x) for x in re.split(r"\[?(?:…|\.\.\.)\]?", words)) if p]
    for piece in pieces:
        found = source.find(piece, at)
        if found < 0:
            return False
        at = found + len(piece)
    return bool(pieces)


def page_text(data: bytes, kind: str = "") -> str:
    if "pdf" in kind or data[:4] == b"%PDF":
        done = subprocess.run(
            ["pdftotext", "-", "-"], input=data, capture_output=True, check=True
        )
        return norm(done.stdout.decode("utf-8", "replace"))
    text = re.sub(
        r"(?s)<(script|style)\b.*?</\1>", " ", data.decode("utf-8", "replace")
    )
    return norm(re.sub(r"<[^>]+>", "", text))


def fetch(url: str) -> tuple[bytes, str]:
    url = re.sub(
        r"^https://github\.com/([^/]+/[^/]+)/blob/",
        r"https://raw.githubusercontent.com/\1/",
        url,
    )
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read(), r.headers.get("Content-Type", "")


def check_words(page: Page, saved: dict[str, str]) -> tuple[list[str], list[str]]:
    """(findings, notes) for quotations. A source that can't be read is a finding, never a pass."""
    bad: list[str] = []
    texts: dict[str, str | None] = {}
    checked = 0
    for link, words in page.quotes:
        shown = " ".join(words.split())[:90]
        if not link.startswith("http"):
            bad.append(f'no source link around: "{shown}"')
            continue
        url = link.split("#")[0]
        if url not in texts:
            try:
                texts[url] = page_text(
                    *((Path(saved[url]).read_bytes(),) if url in saved else fetch(url))
                )
            except (OSError, subprocess.CalledProcessError) as e:
                texts[url] = None
                bad.append(
                    f"could not read {url} ({e}): save it and pass --source {url}=FILE"
                )
        text = texts[url]
        if text is None:
            bad.append(f'not checked: "{shown}"')
        elif quoted_in(words, text):
            checked += 1
        else:
            bad.append(f'not in {url}: "{shown}"')
    notes = [f"{checked} of {len(page.quotes)} quotations found in their sources"]
    for run in re.findall(r"[“\"]([^”“\"\n]+)[”\"]", page.loose):
        if len(run.split()) > 3:
            notes.append(
                f'in quotation marks but not in a <q>, so not checked: "{run[:90]}"'
            )
    return bad, notes


def check_links(page: Page, root: Path) -> tuple[list[str], list[str]]:
    bad: list[str] = []
    notes: list[str] = []
    for link in sorted(set(page.links)):
        if link.startswith("#"):
            if link[1:] and link[1:] not in page.ids:
                bad.append(f"no such place on the page: {link}")
        elif link.startswith("http"):
            try:
                fetch(link)
            except urllib.error.HTTPError as e:
                (bad if e.code in (404, 410) else notes).append(f"{e.code} {link}")
            except OSError as e:
                notes.append(f"no answer from {link}: {e}")
        elif (
            not re.match(r"[a-z]+:|//", link)
            and not (root / link.split("?")[0].split("#")[0]).exists()
        ):
            bad.append(f"missing file: {link}")
    return bad, notes


# One entry per painted line of text: where it is, its colour, and its size.
LINES_JS = r"""
() => {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 1;
  const ctx = canvas.getContext('2d', {willReadFrequently: true});
  const rgba = (color) => {
    ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = color; ctx.fillRect(0, 0, 1, 1);
    const [r, g, b, a] = ctx.getImageData(0, 0, 1, 1).data;
    return [r, g, b, a / 255];
  };
  const out = [];
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const node = walk.currentNode, el = node.parentElement;
    if (!/[\p{L}\p{N}]/u.test(node.data) || el.closest('script, style, noscript, title, :disabled, [aria-disabled=true]')) continue;
    if (!el.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
    const s = getComputedStyle(el), ink = rgba(el.closest('svg') ? s.fill : s.color);
    let hidden = false;
    for (let e = el; e; e = e.parentElement) {
      const es = getComputedStyle(e), r = e.getBoundingClientRect();
      ink[3] *= Number(es.opacity);
      if (es.clipPath.startsWith('inset(50%') || (es.overflow !== 'visible' && r.width <= 1)) hidden = true;
    }
    if (hidden || ink[3] < 0.05) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    for (const r of range.getClientRects()) {
      if (r.width < 4 || r.height < 4) continue;
      out.push({text: node.data.trim().replace(/\s+/g, ' ').slice(0, 50), ink, size: parseFloat(s.fontSize),
        weight: Number(s.fontWeight), box: [r.left + scrollX, r.top + scrollY, r.right + scrollX, r.bottom + scrollY]});
    }
  }
  return out;
}
"""
# Pictures lying across a line of text. Meant that way? Put data-with-text on the picture.
COVERED_JS = r"""
(lines) => [...document.querySelectorAll('img:not([data-with-text]), video:not([data-with-text])')].flatMap((el) => {
  if (!el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return [];
  const r = el.getBoundingClientRect(), box = [r.left + scrollX, r.top + scrollY, r.right + scrollX, r.bottom + scrollY];
  const hit = lines.find(({box: b}) => Math.min(b[2], box[2]) - Math.max(b[0], box[0]) > 2 && Math.min(b[3], box[3]) - Math.max(b[1], box[1]) > 2);
  return hit ? [`${(el.currentSrc || el.src).split('/').pop().slice(0, 40)} is on "${hit.text}"`] : [];
})
"""
HIDE_TEXT = """*, *::before, *::after { color: transparent !important; text-shadow: none !important;
  -webkit-text-fill-color: transparent !important; -webkit-text-stroke: 0 !important;
  text-decoration-color: transparent !important; caret-color: transparent !important; transition: none !important }
  svg text, svg text * { fill: transparent !important; stroke: transparent !important }"""


def worst_contrast(ink: list[float], pixels: list[tuple[int, ...]]) -> float:
    """The contrast that all but BAD_SHARE of the pixels behind a line reach."""
    ratios = []
    for p in pixels:
        painted = [ink[i] * ink[3] + p[i] * (1 - ink[3]) for i in range(3)]
        ratios.append(contrast(painted, [float(c) for c in p]))
    ratios.sort()
    return ratios[int(len(ratios) * BAD_SHARE)]


def judge_lines(lines: list[dict[str, Any]], shot: Any) -> list[str]:
    from PIL import Image

    found: dict[str, float] = {}
    for line in lines:
        x0, y0, x1, y1 = line["box"]
        box = (
            max(0, int(x0)),
            max(0, int(y0)),
            min(shot.width, int(x1)),
            min(shot.height, int(y1)),
        )
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            continue
        patch = shot.crop(box).resize(SAMPLES, Image.Resampling.NEAREST)
        ratio = worst_contrast(line["ink"], list(zip(*[iter(patch.tobytes())] * 3)))
        need = needed_contrast(line["size"], line["weight"])
        if ratio < need:
            key = f'needs {need:g}: "{line["text"]}"'
            found[key] = min(ratio, found.get(key, 99.0))
    return [f"{ratio:.1f}, {key}" for key, ratio in found.items()]


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass


# Phone, iPad upright, iPad on its side, computer.
WIDTHS = ((390, 844), (834, 1194), (1024, 768), (1280, 800))


def look(file: Path) -> list[str]:
    from PIL import Image
    from playwright.sync_api import sync_playwright

    bad: list[str] = []
    # Served, not opened as a file: module scripts and fetch() need http.
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(Quiet, directory=str(file.parent))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/{file.name}"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width, height in WIDTHS:
            page = browser.new_page(
                viewport={"width": width, "height": height}, reduced_motion="reduce"
            )
            errors: list[str] = []
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            page.goto(url)
            tall = page.evaluate("document.documentElement.scrollHeight")
            for y in range(0, tall, height):  # wake lazy pictures and reveals
                page.evaluate("y => scrollTo({top: y, behavior: 'instant'})", y)
                page.wait_for_timeout(80)
            page.evaluate("scrollTo({top: 0, behavior: 'instant'})")
            page.wait_for_timeout(300)
            wide = page.evaluate("document.documentElement.scrollWidth")
            if wide > width:
                bad.append(f"{width}: scrolls sideways, {wide} px wide")
            lines = page.evaluate(LINES_JS)
            bad += [f"{width}: {c}" for c in page.evaluate(COVERED_JS, lines)]
            page.add_style_tag(content=HIDE_TEXT)
            page.wait_for_timeout(200)
            shot = Image.open(io.BytesIO(page.screenshot(full_page=True))).convert(
                "RGB"
            )
            bad += [f"{width}: contrast {f}" for f in judge_lines(lines, shot)]
            bad += [f"{width}: script error: {e}" for e in errors]
            page.close()
        browser.close()
    return bad


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("page", type=Path, help="the page's index.html")
    parser.add_argument(
        "--source",
        action="append",
        default=[],
        metavar="URL=FILE",
        help="a saved copy of a source",
    )
    parser.add_argument("--no-look", action="store_true", help="skip the browser")
    args = parser.parse_args()
    page = Page()
    page.feed(args.page.read_text())
    saved = dict(s.rsplit("=", 1) for s in args.source)

    results = [
        ("quotations", *check_words(page, saved)),
        ("links", *check_links(page, args.page.resolve().parent)),
    ]
    code = 0
    if not args.no_look:
        try:
            results.append(("look", look(args.page.resolve()), []))
        except (
            Exception
        ) as e:  # any browser failure means "not looked at", never "clean"
            print(
                f"could not look at the page: {e}\nNo browser? uvx playwright@1.58.0 install chromium",
                file=sys.stderr,
            )
            code = 2
    for name, bad, notes in results:
        print(f"{'FIX' if bad else 'ok '}  {name}" + (f": {len(bad)}" if bad else ""))
        for f in bad:
            print(f"       {f}")
        for n in notes:
            print(f"  ?    {n}")
    return code or (1 if any(bad for _, bad, _ in results) else 0)


if __name__ == "__main__":
    sys.exit(main())
