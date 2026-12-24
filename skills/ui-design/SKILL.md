---
name: ui-design
description: Use when building, restyling or reviewing a screen (web page, dashboard, hub, iOS or SwiftUI view) and choosing text sizes, spacing, corner radius, button or tap size, colours, tabs, header or chips, or when a page looks cluttered, has tiny text or scrolls sideways on a phone.
allowed-tools: Bash, Read
---

# UI design

Shared numbers for every screen, phone first. `no-slop-ui`, if installed, covers how not to look AI-made and which
components to start from; use this one for sizes, layout and colour, and where the two differ, use these numbers.

## First: does the repo already have a design?

If it has a design doc, tokens, a stylesheet others share or a component library, **follow it**, including where it
differs from this page. Then say where it breaks a rule here, one line each: the place, its value, the rule. Change
the repo's design only when that is the task. If it has none, use the numbers below and put them in one shared file as
named values.

## The numbers

Web is CSS px, iOS is points. They are the same numbers.

**Text: six sizes, nothing between them, nothing smaller.**

| Use                               | Web size/line | Weight  | SwiftUI              |
| --------------------------------- | ------------- | ------- | -------------------- |
| Page name                         | 28/34         | 700     | `.title`             |
| Section                           | 20/25         | 600     | `.title3`            |
| Row titles, reading text, inputs  | 17/22         | 600/400 | `.headline`, `.body` |
| Second line, buttons inside cards | 15/20         | 400/600 | `.subheadline`       |
| Time, source                      | 13/18         | 400     | `.footnote`          |
| Tab names, counts                 | 12/16         | 600     | `.caption`           |

On iOS use the style names, never fixed sizes, so the person's text size setting works, and let rows of buttons stack
when the text is large. Stock navigation bars and tab bars keep their own sizes. Long reading text takes looser
lines (1.5) and stays around 60 characters wide, 80 at most.

**Gaps: 4, 8, 12, 16, 24, 32.** 16 at the screen's edge, 12 between cards, 24 between groups.

**Corners:** 8 on controls, 12 on cards, 16 on large tiles. Pills and circles are fine.

**Touch:** everything you tap has a 44 by 44 tap area, with 8 between neighbours. It may look smaller if the area
around it still takes the tap (`::before { inset: -6px }`, or `.contentShape` on a 44-point frame).

**Contrast:** 4.5 to 1 for text, 3 to 1 from 24 px, or 19 px bold. Check light and dark.

**Colour: one job each.** Colour never carries the meaning alone: a word or icon says it too.

| Job                    | Web token            | SwiftUI                                                       |
| ---------------------- | -------------------- | ------------------------------------------------------------- |
| You can tap it         | `--accent`           | `.blue`                                                       |
| Waiting on you         | `--warn`             | `.orange`                                                     |
| Failed or stale        | `--bad`              | `.red`                                                        |
| Done, running          | `--good`             | `.green`                                                      |
| Main text, second line | `--text`, `--text-2` | `.primary`, `.secondary`                                      |
| Page, card             | `--bg`, `--surface`  | `systemGroupedBackground`, `secondarySystemGroupedBackground` |

On iOS the system colours are for icons, outlines, tints and stock controls. As small text on white they fall short of
4.5 to 1 (orange and green are near 2), so write the words in `.primary` beside a coloured icon.

**Wide screens:** a second column from 840 up.

## The parts

- **Header:** one line, holding the page name and at most three icon buttons. Status, clocks and counts show only when
  something is wrong.
- **Tabs:** at the bottom on a phone, five at most, one word each, all visible, search last. Tabs go to places; they
  never do things.
- **Strong buttons:** one filled button on a screen, two at most. In a list of cards, choices are outlined or tinted.
  Mark the preferred choice by style and a word, not by size. Tinted chips don't count.
- **Something waiting on a person:** its answers are buttons on the card, with Undo after. Keep the destructive one
  away from the others.
- **Chips:** a chip is a button (a filter, a choice), 32 tall with a 44 tap area, tinted when on. Keep chips
  in one row that scrolls inside its own box, so their tap areas don't overlap. A topic, type or priority you can't
  tap is plain grey text on the second line.
- **A box shows its result.** A card, tile or closed fold says its answer ("3 waiting, oldest 2 days"), not just a name
  and a button to go and find out. Zero is an answer too, and a count says what period it covers. A tap is for the
  detail.
- **Numbers don't mix.** What needs the person and what is already done are two counts: "1 open, 4 merged", never "5".
- **Titles get two lines** before they are cut, never one.
- **Failure looks like failure.** A list that couldn't load says so in red, in place. It never looks empty, and old data
  never looks fresh.
- **Missing is left out; doubtful is marked.** No dash or blank chip for a value nobody has. An estimate shows as `~9.3`.
- **Only real links look tappable,** and a control the device can't deliver isn't drawn.
- **The person's place survives a refresh:** open folds, choices and half-typed words stay.
- **Private things:** a lock beside the title, with the word "Private" for screen readers.

## Taste

- **Few words.** Short, plain labels. No sentence explaining what the screen already shows.
- **Simplify by removing.** Before adding a control, look for one to take away. Say what went.
- **Two views of one thing become one.** The same list under two filters is one list with a filter; the same count
  shows once.
- **Felt toys belong on hub pages** (a page of doors to other pages) and the pages inside them. Working screens, with
  lists, forms and answers, stay plain.
- **Nothing is wider than a phone.** Wide tables become rows, or scroll inside their own box.

## Check it

```bash
<this skill's folder>/check_page.py <url-or-file>   # --json for everything; exit 1 means findings
```

It opens the page at 390 px and lists text sizes, gaps, corners, small tap areas, contrast in light and dark, and
sideways scroll. In a repo with its own design, findings that come from that design are your list for the owner, not
things to fix. Everywhere else, fix each line. Then look at a screenshot for what it can't judge: how many strong buttons,
repeated counts, wordiness, chips that do nothing. For iOS, go through this page against the code and a simulator
picture.

## Where the numbers come from

| Rule                     | Source                                                                                                                                                                                                                                                                                  |
| ------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Text sizes, 17 as normal | [Apple, Typography](https://developer.apple.com/design/human-interface-guidelines/typography) at the default setting; its floor is 11, ours is 12                                                                                                                                       |
| Line width               | [Material, Breakpoints](https://m3.material.io/foundations/layout/breakpoints/overview): 40 to 60. [WCAG 1.4.8](https://www.w3.org/TR/WCAG22/#visual-presentation): 80 at most, 1.5 line spacing                                                                                        |
| Gaps                     | All six are in [Carbon](https://www.carbondesignsystem.com/building-blocks/foundations/spacing/overview), [Atlassian](https://atlassian.design/foundations/spacing) and [Fluent](https://fluent2.microsoft.design/layout); [Ant](https://ant.design/docs/spec/proximity) uses 8, 16, 24 |
| 16 edge, 12 between      | [Atlassian, Grid](https://atlassian.design/foundations/grid), phone margins and gutters                                                                                                                                                                                                 |
| 44 tap area              | [Apple, Accessibility](https://developer.apple.com/design/human-interface-guidelines/accessibility). [Material](https://m3.material.io/foundations/designing/structure) says 48, and 8 between                                                                                          |
| Contrast                 | [WCAG 1.4.3](https://www.w3.org/TR/WCAG22/#contrast-minimum)                                                                                                                                                                                                                            |
| One job per colour       | [Apple, Color](https://developer.apple.com/design/human-interface-guidelines/color)                                                                                                                                                                                                     |
| Strong buttons           | [Apple, Buttons](https://developer.apple.com/design/human-interface-guidelines/buttons): one or two. [Carbon](https://www.carbondesignsystem.com/building-blocks/core/components/button/guidelines): one                                                                                |
| Tabs                     | [Apple, Tab bars](https://developer.apple.com/design/human-interface-guidelines/tab-bars): few, single words, no overflow, not for actions                                                                                                                                              |
| Second column at 840     | [Material, Breakpoints](https://m3.material.io/foundations/layout/breakpoints/overview)                                                                                                                                                                                                 |
| Chips act                | [Material, Chips](https://m3.material.io/components/chips/guidelines)                                                                                                                                                                                                                   |

House choices, with no outside source: the corner sizes, 24 between groups, the colour jobs, the one-line header, five
tabs, 32-tall chips, the lock, the rules from "A box shows its result" to "The person's place survives", and
everything under Taste.
