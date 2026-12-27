# Field maps: a whole course, book, author or long video

Loaded on demand from [`SKILL.md`](SKILL.md). A home page and one page per unit, every page linked back to its source. The parent
does the home page, the look and the first unit; one helper per page does the rest; nothing ships until the links are swept.

## 1. Pick the unit

A lecture, a chapter, an essay, an assignment, or a part of a long video (a two-hour video makes about eight). 8 to 27 units works. Under
5, make one page instead. Name the repo `<topic>-field-map`.

## 2. Pull the sources

- **YouTube**: `uvx yt-dlp --skip-download --write-auto-subs --write-subs --sub-langs "en.*" --sub-format vtt --write-description --write-info-json -o "video.%(ext)s" <url>`.
  Don't add `--print`: it writes nothing. Chapters are in the info file; a playlist needs one call per video.
- **Transcript**: `vtt_to_blocks.py video.en.vtt transcript.md` gives `[mm:ss]` blocks of about 30 seconds without the doubled lines.
  Take uploaded captions over automatic ones when both exist.
- **The course's own code and slides** settle what captions mangle. Pin the year's branch, tag or commit: course repos roll over.
- **PDFs**: `pdftotext -layout`. It mangles formulas and code, so check those against the original.

## 3. The home page, the look, and one finished unit

- **The home page** opens like any explainer: what the whole thing argues, one picture, "start here". Then the units in 4 to 6 groups, one
  line each saying what the unit shows, not its title again. Then sources. A log of pages read, kept in the browser, is worth having.
- **One stylesheet** for the site, with its own colours and letters. Don't copy another map's: that is why the old ones all look alike.
  Give each group its own ground colour from the palette, so readers know where they are.
- **Finish one unit page yourself**, checks and last cut included. It is the pattern; the helpers copy its parts, not its words.
- **Moving between pages**: copy [`nav.js`](nav.js) to the site root and fill `PAGES`. Its header says what markup and styles it needs.

## 4. One helper per page

Each gets a brief with: its unit, title, range and neighbours; what its reader can do afterwards; the source files; the finished page; sections 2 to 4 of `SKILL.md`; and:

- Write only `<file>`. No git. Use your own scratch folder.
- The headline is what this unit shows, not its name. One picture from the site's picture idea, one thing to play with.
- Explain it to somebody who hasn't seen it. No paragraph paraphrases the source; at most three short quotations, each linked to its
  second or page. Every section links to where it comes from.
- Check every name and number against the slides, the code or a search. Drop what you can't settle, and say so.
- Open every link once, two seconds apart on GitHub. 429 is not dead.
- Report: the headline, words, links that failed, caption errors fixed, what you dropped.

**The transcript page** is its own job: the full text, nothing cut, for searching and quoting. Paragraphs of two to four blocks, each
starting with its time as a link; chapter titles as `<h2 id="s-<seconds>">`, so units can link in. Fix filler and settled caption
errors; don't rewrite sentences. If the text isn't free to republish, skip this page and link the video or the book.

**An assignment page** covers every numbered part of the handout in order: what to hand in, the file and test it maps to, what it really
asks, where people get stuck. Everything named is a link. The handout itself is linked, not pasted.

## 5. Sweep, cut, ship

1. `check_links.py <site>`: every internal link and `#anchor` resolves. `--external` tries the rest; 403 from OpenAI, Medium or ACM and
   400 from Meta are bot blocks. Replace dead sources with a Wayback copy.
2. `check_explainer.py` on every page, and pictures of every page at 390 and 1280, in one browser session.
3. The last cut (section 5 of `SKILL.md`) on the home page and two units; carry what it finds to the others.
4. Push pages only after their helper has reported: files on disk before that may be half done.

About 170,000 tokens and 10 minutes for a lecture page with its transcript, 120,000 for a part of a video.
