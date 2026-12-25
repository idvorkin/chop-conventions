---
name: explainers
description: Use when making or redoing a web page that explains one subject to a curious reader (an explainer, "help me understand X", "make a page about this paper or document"), or when an explainer reads as a wall of text, looks like a template, or goes plain white below its first screen.
allowed-tools: Bash, Read, Edit, Write, Glob, Grep, WebFetch
---

# Explainers

One page that makes one subject clear, and that people read to the end. Static HTML, no build step.

**Which skill when.** This one: a page that explains. `ui-design`: a screen people work in; its checker is used here too.
`no-slop-ui`, if installed: dashboards, forms, tables. `gen-image`: making the pictures this page asks for. A whole course or
book, one page per unit, is a field map: use that skill if you have it, and this one for each page's design.

## 1. Understand it first

Do the thing or read the sources. Keep notes in `docs/research/findings.md`: each fact with its link, the exact words, the date
checked, and its kind:

- **Measured**: somebody counted, and you say what, on whom, and by whom.
- **Claimed**: the only source is a party with a stake.
- **Disputed**: good sources disagree. Give both.

The page keeps the kinds apart in plain words beside the claim, and never lets the second pass for the first.

## 2. Write it before you design it

**One leading idea, as a sentence** a reader could repeat or argue with: "Being right is not enough", not "Claude's
constitution, explained". It is what the whole page argues. It is also the headline if a stranger would understand it cold; if
not, the headline says plainly what is happening to the subject, and the idea goes in the line under it.

**Then the headings, before any text.** Each says what its section shows. Read alone and in order, they tell the whole story. If
they don't, the text can't save it. Open from what the reader already knows, and back up further than feels necessary.

**Then each section, in this shape:**

1. The claim (the heading).
2. The plainest case of it: a person, an object, a number.
3. Why it is so, in one to three paragraphs.
4. Something that isn't a paragraph and does work: a thing to play with, a drawing, a pair side by side, a short table, the
   source's own words set large.
5. How sure we are and where it comes from: small text, two lines at 1280. The rest of the sourcing goes in the notes.

| Long text stays readable at           |                                         |
| ------------------------------------- | --------------------------------------- |
| a paragraph                           | 65 words at most, usually 15 to 30      |
| prose before something else breaks it | 130 words                               |
| a line of text                        | 65 characters                           |
| sections                              | 7 to 13, each with one point            |
| the whole page                        | about ten minutes, 2,000 to 3,000 words |

If you were given a length, that replaces the last row. Over it, cut the weakest section, or put the detail in a `<details>` whose summary says what is inside. Explain a new
word in the sentence that first uses it, and use one word for one thing all the way through.

**A process gets a step-through.** When the subject happens in an order (a request, a law being passed, a cell dividing), let
the reader press Next through it: one event per step, 4 to 8 steps, something in the drawing changes at each, and the caption
says what happened and **because** of what. Read without the drawing, the captions still tell the story. Start from
[`templates/step-through.html`](templates/step-through.html). It never plays by itself.

**The analogy.** Use one, drawn from the subject, and carry it down the page. Say once whose it is, yours or the source's. Don't
add a passage on where it breaks down: if it would mislead a reader, choose a better one.

**The source's words.** Quote exactly, briefly, and link each quotation to its place, as
`<a href="source#place"><q>the words</q></a>`. The rest is your own explanation, never a close paraphrase.

## 3. Give it a look of its own

- **From the subject.** Take the palette, the lead picture and the typeface from its real materials and places. Look at the last
  two or three explainers you or the repo made, and share neither palette nor lead picture with them. Avoid the two reflexes:
  cream with rust, and near-black with neon.
- **The first screen makes one point, in one look,** at 390 wide too, and at 390 × 664 with the comment bar
  on. Four things on it and no more: the headline across the
  full width, one or two short lines under it (25 words), one picture, one control.
  - **The headline uses the subject's own name** and says what is happening to it. A stranger should know what the page is
    about before reading the second line. "Why the world is retiring the leap second" does that; "The planet runs late" has to be
    explained. If the leading idea only makes sense after the page, keep it for the line below or for the end.
  - **Show the strange thing itself, large,** not a picture that stands for it: a clock that reads 23:59:60, not the Earth
    inside a pocket watch. If it needs labels or a legend, it is the wrong picture for this screen.
  - **The control does one thing in one touch** and shows the surprise at once: a button, or a choice of two or three. A slider
    that first has to be explained goes further down the page.
  - It works by touch and keyboard, and says what changed in words.
- **Colour all the way down.** Give each section its own full-width ground from the palette, light and dark in turn, and at most
  two in a row alike. Vary the layout as well: full-width stage, off-centre pair, list, quiet page of text. At 1280 no
  section leaves half its width empty, and the last screen looks as cared-for as the first.
- **Three text sizes below the headline**: heading, body, small. Everything else is weight, colour and space. Body 17 to 18 px,
  small never under 13. All running text is the same size. Figures inside a drawing or a control don't count.
- **Two typefaces at most.** One for the page, one only for the source's own words, so readers can see who is speaking. Say so
  once on the page. Host the fonts yourself, with their licence.
- **Pictures carry no words.** Labels, numbers and quotations are HTML over or beside them. Ask for the subject alone on a
  transparent ground, so the page's colour runs behind it and its parts can move. Say on the page that pictures were made by AI,
  and never let one pass for a photograph of the real thing. Charts and exact shapes are SVG or HTML from the data, not pictures.
  With `gen-image`, pass your own `--style`: its default is a mascot.
- **Leave out**: labels above headings, badges you can't press, `01 02 03`, rows of three cards, boxes in boxes, a strip of
  statistics under the headline, small capitals with wide spacing, movement that never stops.
- Motion under 240 ms, off for `prefers-reduced-motion`. The page makes sense with nothing touched.

## 4. Check it

```bash
<this skill's folder>/check_explainer.py <site>/index.html   # quotations against their sources, links, text over pictures
<ui-design's folder>/check_page.py <url>                     # tap areas, contrast, dark mode
```

Fix every line of the first. From the second take tap targets, contrast and sideways scroll; its text sizes, gaps and corners
are for working screens. Copy numbers from the source again by hand, or by a small script if they are in a table.

Then look at pictures of the whole page at 390 and at 1280, screen by screen, and ask:

- Do the headings alone tell the story?
- Is any screen only paragraphs? Is any plain, or empty on one side?
- Cover the headline: could this be the last explainer you made?
- Drag every control to both ends. Does the text beside it stay true?

## 5. Show it, then publish it

- **Private first.** Show it on a local or private address. A public repo or GitHub Pages waits for a yes.
- Start from [`templates/plain-html/`](templates/plain-html/) for the folders, `justfile` and footer, not for its look. GitHub
  Pages serves `main` as it is. Move to Vite and React only when plain JavaScript can't hold the interaction.
- **Readers can comment, and the owner can talk to it.** Every explainer, private ones too, loads
  `<script src="https://idvorkin-ai-tools.github.io/assets/annotate.js" defer></script>`. Readers get comments. Send the owner
  the https address with `?annotate=1`: that adds Chat and Talk to Larry (plain http gets no microphone). Check that the buttons
  cover nothing at 390.
- The footer names the sources and the date they were checked, says the page is unofficial if it explains somebody else's work,
  and links the repo and [idvork.in/explainers](https://idvork.in/explainers). Add the page to that list.

What this skill rests on, and when each source was last checked: [`references.md`](references.md). Before a big change here, or
when a row's date has passed, check it again.

Kinds of explainer with a repo to look at for each, runnable demos, hosting: [`methodology.md`](methodology.md).

Parts of sections 2 to 4 are adapted from Google's demolab skills (Apache 2.0): [`NOTICE.md`](NOTICE.md).
