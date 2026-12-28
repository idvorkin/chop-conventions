---
name: explainers
description: Use when making or redoing a web page or site that explains something to a curious reader - an explainer, breakdown, deep dive, field map, "help me understand X", "make a page about this paper", "turn this course, lecture or video into a site" - or when an explainer reads as a wall of text or looks like a template.
allowed-tools: Bash, Read, Edit, Write, Glob, Grep, WebFetch, Agent
---

# Explainers

A page that people play with first, read to the end, and come away from able to do something new. Static HTML, no build step.

Other skills: `ui-design` for screens people work in (its checker is used here), `gen-image` for the pictures.

## 1. Pick the kind

Ask what the reader wants, and take the first row that fits. Say which one you picked. [More on each](https://idvorkin-ai-tools.github.io/kinds.html).

| Kind              | When the reader wants             | The first screen                                                          | Example                                                                                                                     |
| ----------------- | --------------------------------- | ------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| **One question**  | an answer, or what to do          | The answer as the headline, and one tap that shows it's true              | [Rating a feeling](https://idvorkin-ai-tools.github.io/measuring-explainer/)                                                |
| **Case study**    | to fix the same bug               | The symptom in the words they'd search for; the bad and good side by side | [AirPods](https://idvorkin-ai-tools.github.io/airpods-mic-explainer/)                                                       |
| **Post-mortem**   | to skip somebody's costly mistake | What was believed, and that it died                                       | [Plan mode is dead](https://www.aymannadeem.com/artificial/intelligence,/developer/tools/2026/09/24/plan-mode-is-dead.html) |
| **Bake-off**      | to choose                         | The winner, and every result from the same input, same size               | [Image models](https://idvorkin-ai-tools.github.io/gutter-model-playground/)\*                                              |
| **Close reading** | to know what a famous text says   | The famous words, large; tap a phrase for what it means                   | [The Man in the Arena](https://idvorkin-ai-tools.github.io/man-in-the-arena/)\*                                             |
| **Atlas**         | to see when and where             | The map or time strip itself, set to its most telling moment, never empty | [Robert Moses](https://idvorkin-ai-tools.github.io/robert-moses-atlas/)\*                                                   |
| **Parable**       | several ideas that lock together  | Scene one: somebody with a problem, and Next                              | [Hierarchy of Money](https://idvorkin-ai-tools.github.io/hierarchy-of-money-field-map/)\*                                   |
| **Field map**     | a whole course, book or author    | What the whole thing argues, one picture, and "start here"                | [CS336](https://idvorkin-ai-tools.github.io/cs336-field-map/)\*                                                             |

\* Copy its structure, not its look or its first screen.

A field map is many pages: read [`field-map.md`](field-map.md) too. Its pages follow everything below.

## 2. What makes a page look good

Open [Rating a feeling](https://idvorkin-ai-tools.github.io/measuring-explainer/), [Give a tired voice a straw](https://idvorkin-ai-tools.github.io/voice-care-explainer/)
and, for contrast, [Why we invented clowns](https://idvorkin-ai-tools.github.io/clowns-explainer/), at 390 and 1280 wide. The first
does all of this, the second all but the control on the first screen, and the third none of it, though its text is just as good.

1. **The headline is the answer.** "Rating a feeling 1 to 10 tells you little more than 1 to 5", not "Scales, explained" and not a
   riddle. It uses the subject's own name, and a stranger gets it without the next line.
2. **The first screen shows the thing itself, and you can play with it.** Four things on it and no more: the headline, at most 25 words,
   one picture, one control. The picture is the strange thing, large: a clock reading 23:59:60, not the Earth in a pocket watch. If it
   needs labels, it is the wrong one. The control does one thing in one touch, shows the surprise at once, and says in words what
   changed. A button that only scrolls down is not a control. Plan it at 390 × 664 first: about 200 px of words, 300 px of picture, 110 px
   for the control, its name and its result.
3. **One picture idea for the whole page**, from the subject: a pen on a ruler, a paper-cut straw. It comes back further down. Same
   for the comparison in the words: one, carried all the way. If it would mislead, choose a better one.
4. **Real pictures over boxes and arrows.** A photograph of the real thing beats everything, if there is one free to use. Then a made
   picture of a real object: a thermometer, two pears. Draw a diagram only for how parts move or connect,
   and a chart only from data.
5. **Its own colours and letters.** Take them from the subject's real materials. Share neither with the three newest explainers
   on [our index](https://idvorkin-ai-tools.github.io/): open them and look. Not
   near-black with neon, not cream with rust, not the default system font.
6. **Colour all the way down.** Each section has its own full-width ground, light and dark in turn, at most two alike in a row. Vary the
   layout too. No section leaves half of 1280 empty, and the last screen is as cared-for as the first.

The details:

- Text: three sizes below the headline. Body 17 to 18 px, small never under 13, one size for all running text. Two typefaces at most:
  one for the page, one only for the source's own words. Host the fonts yourself, with their licence.
- Photographs: public domain or Creative Commons, with maker and licence beside them. Wikimedia Commons, museums and old reports have many.
- Made pictures: the subject alone on a transparent ground, so the page's colour runs behind it; no words in it, labels are HTML. Say on the
  page that AI made them, and never pass one off as a photograph. Call `openrouter-image.py` and `recraft_bg_remove.py` in `gen-image`
  directly, with your own prompt: its main script draws a mascot. They cost money, so settle how many at the start. No picture tool? Draw
  the object in SVG.
- Leave out: small labels above headings, badges you can't press, `01 02 03`, rows of three cards, boxes in boxes, a strip of
  statistics, small spaced capitals, movement that never stops.
- Motion under 240 ms, off for `prefers-reduced-motion`. Everything works by touch and keyboard, and the page makes sense untouched.

## 3. Understand it, then write it

**Notes first**, in `docs/research/findings.md`: each fact with its link, the exact words, the date checked, and its kind. _Measured_:
somebody counted; say who and on whom. _Claimed_: the only source has a stake. _Disputed_: good sources disagree; give both. The page
says which **inside the sentence**: "probably", "the maker says", "by our sum". If the subject can be run or tried, do that first. A scanned
PDF needs OCR, one column at a time.

**Then two lines on top of the notes.** _Afterwards the reader can_ … something you could watch them do: "spot an unfair comparison", not
"understand confounding". Cut a section that doesn't help with it. _The wrong idea they arrive with_, and where you saw people hold it;
"none" if you didn't, never an invented one.

**Then the headings, before any text.** Each says what its section shows. Read alone, they tell the whole story. Start from what the
reader already knows. Two exceptions: over a guess the heading asks and the next one answers; over a pair it doesn't say what to notice.

**Then each section**: the claim (its heading); the plainest case of it, a person, an object or a number; why it is so; something that
isn't a paragraph (a thing to play with, a picture, a short table, the source's words set large).

**Four things teach.** One section can do two of them. Give each a place, or say in the notes why this page does without:

| What                      | How                                                                                                                                                                                                         | Not when                                                                |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| **One guess**             | Before the idea the page hangs on: a real case, two or three answers, the right one hidden until a tap ([`guess.html`](templates/guess.html)). The next section explains it anyway, for those who scroll by | They need the answer now (a bug, a health risk), or could have no hunch |
| **The wrong idea**        | As people say it, that it's wrong, and why; in the running text, not in a list of tips                                                                                                                      | Good sources disagree                                                   |
| **A pair**                | Two cases alike in all but one thing, then what the difference means                                                                                                                                        | It takes a paragraph to say what the two are                            |
| **A check**, near the end | A new case that needs the same idea, not a fact from above; answer and reason in a `<details>`                                                                                                              | A page to look things up in or choose from                              |

The headline, and a pair on the first screen, still give their answer at once. So the guess is about the reason behind it, or a case it doesn't settle.

**Limits.** A paragraph: 65 words, usually 15 to 30. Prose before something else breaks it: 130 words. A line: 65 characters. A page, or each page
of a field map: 7 to 13 sections and 2,500 words; 1,200 is fine.

- Explain a new word in the sentence that first uses it. One word for one thing, all the way.
- **A process gets a step-through**: one event per step, 4 to 8 steps, the drawing changes at each, and the caption says what happened
  and **because** of what. Start from [`templates/step-through.html`](templates/step-through.html).
- **Credit.** Your own explanation, never a close paraphrase. Quote briefly and exactly, linked to the place:
  `<a href="source#place"><q>the words</q></a>`. A video is cited to the second: `https://youtu.be/<id>?t=<sec>`.
- **Captions get names wrong.** Check every name and number from a transcript against another source, or drop it.

## 4. Check it

```bash
<this skill>/check_explainer.py <site>/index.html   # quotations, links, text over pictures; takes a minute, silently
<ui-design>/check_page.py <url>                     # tap areas, contrast, sideways scroll; ignore its text sizes and gaps
```

Fix every line of the first; for a scan or a site that blocks scripts, give it your text with `--source URL=FILE`. In the second, skip lines
about the comment buttons (`annotate.js`): they aren't yours. Then look at pictures of the whole page at 390 and 1280, and of the first screen at 390 × 664:

- Cover the headline: could this be the last explainer you made?
- Is any screen only paragraphs, plain, or empty on one side?
- Does anything above the guess give it away? With JavaScript off, can you read its answer?
- Drag every control to both ends. Does the text beside it stay true?

## 5. The last cut, by a second reader

Give a fresh helper, or a person, only the page: not your notes, not this skill. Ask:

> What does this page claim, in one sentence? What did you touch first, and what did it show you? Where did you start skimming? Which
> words did you not know? What confused you, or what didn't you believe? Which sentences, controls or sections would you not miss? Name at least a seventh of the words.

Then ask them the page's check, its answer removed. A miss means the page or the question needs fixing. A right answer counts only from
a person new to the subject; a helper knew it already.

If the first answer isn't your headline, fix the first screen. Fix what confused or wasn't believed before you cut: it is worth more. Then
make the cuts, except a source, a doubt that keeps a claim true, or the one thing a section shows, the guess or the check. Run section 4 again.

## 6. Show it, then publish it

- **Private first**, on a local or private address. A public repo or GitHub Pages waits for a yes.
- A subject with commands readers can run: start from [`templates/plain-html/`](templates/plain-html/), for its scripts, not its look. Any other
  page needs only `index.html`, its pictures and fonts, and `docs/research/`.
- Every explainer loads `<script src="https://idvorkin-ai-tools.github.io/assets/annotate.js" defer></script>`, so readers can comment.
  `?annotate=1` on an https address adds Chat and Talk to Larry for the owner. Its
  buttons stay top right while you scroll: keep that corner of the first screen clear.
- The footer names the sources and the date checked, says the page is unofficial if it explains somebody else's work, and links the
  repo and [idvork.in/explainers](https://idvork.in/explainers). Add the page to that list.

More, only when you need it: [`methodology.md`](methodology.md), for demos that run, pages that need a build, and hosting. [`references.md`](references.md), what these rules
rest on; check it before a big change here. [`NOTICE.md`](NOTICE.md), what is adapted from Google's demolab skills (Apache 2.0).
