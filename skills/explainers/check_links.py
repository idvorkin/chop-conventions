#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# dependencies = []
# ///
"""Link sweep for a whole site.

    check_links.py <site-dir> [--external] [--workers 3]

Internal: every relative href must resolve to a file, and every #fragment to
an id="…" in that file (JS template strings with quotes are skipped).
External (--external): GET each unique http(s) href once with a browser UA;
429 is retried after a pause (GitHub rate-limits bursts); youtu.be and Google
Fonts are skipped. Prints non-200s; exit 1 if any internal link is broken.
Bot blocks to know: 403 openai/medium/acm/drive, 400 meta, 406 time.com.
Stdlib only.
"""

import argparse
import concurrent.futures as cf
import glob
import html
import os
import re
import sys
import time
import urllib.error
import urllib.request

HREF = re.compile(r'href="([^"#]*)(#[^"]*)?"')
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
SKIP = ("fonts.googleapis.com", "fonts.gstatic.com", "youtu.be", "youtube.com")


def internal(root: str) -> tuple[list[tuple[str, str]], list[str]]:
    bad: list[tuple[str, str]] = []
    ext: set[str] = set()
    for f in glob.glob(os.path.join(root, "**", "*.html"), recursive=True):
        d, s = os.path.dirname(f), open(f, encoding="utf-8").read()
        for p, frag in HREF.findall(s):
            if "'" in p or p.startswith("mailto:"):
                continue
            if p.startswith(("http://", "https://")):
                if not any(k in p for k in SKIP):
                    ext.add(html.unescape(p))
                continue
            page = p.partition("?")[0]
            t = os.path.normpath(os.path.join(d, page)) if page else f
            rel = os.path.relpath(f, root)
            if not os.path.exists(t):
                bad.append((rel, p))
                continue
            if frag and f'id="{frag[1:]}"' not in open(t, encoding="utf-8").read():
                bad.append((rel, p + frag))
    return bad, sorted(ext)


def probe(url: str) -> int | str:
    for attempt in range(3):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.status
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                time.sleep(8 * (attempt + 1))
                continue
            return e.code
        except Exception as e:  # DNS, timeout, TLS
            return f"ERR {type(e).__name__}"
    return "429"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--external", action="store_true")
    ap.add_argument("--workers", type=int, default=3)
    a = ap.parse_args()
    bad, ext = internal(a.root)
    print(f"internal broken: {len(bad)}")
    for b in bad:
        print("  ", *b)
    if a.external:
        print(f"external unique: {len(ext)}")
        with cf.ThreadPoolExecutor(a.workers) as pool:
            for url, code in zip(ext, pool.map(probe, ext)):
                if code != 200:
                    print(f"  {code} {url}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
