---
name: approval-check
description: Ask Jev for a second opinion on whether a draft ask needs the owner's approval at all, by their standing rules and their own words. Use before you ask the owner for a yes, such as changing a setting, installing something, sending something out or choosing between options. Not for merges when the app already reads the rules for those.
allowed-tools: Bash, Read
---

# Approval check

An ask that the owner's rules had already settled costs them a stop for nothing. This reads the draft against the rules
before it goes up:

```bash
~/.claude/skills/approval-check/approval_check.py --ask draft.html --rules rules.jsonl --owner-said words.txt --about <id>
```

- `--ask`: the draft, plain or HTML; `-` reads standard input. Say in a few plain sentences what the step does, whether
  the work was asked for, and what you would pick. Leave the proof out: a list of checks makes Jev unsure.
- `--rules`: every standing rule in force, as your brief lists them: one JSON object with `id` and `text` per line. Any
  other lines are passed over. With no such line, each paragraph is a rule.
- `--owner-said`: the owner's own words and choices on this work, verbatim, with an empty line between two of them.
- `--about`: an id for the record, never a sentence.

It prints one JSON object and always ends with 0. `next` says what to do:

```json
{
  "answer": "not needed",
  "rule": "own-machines",
  "confidence": 0.94,
  "why": "This rule allows the step without asking.",
  "next": "Read that rule. When it covers the whole step, go on without asking."
}
```

- **`not needed`**: read the rule it names. When it covers the whole step, go on without asking.
- **`needed`**: ask, and say near the top which rule asks for the yes.
- **`unsure` is no reason to ask yet.** Look up the owner's earlier words for this work: the words the task quotes, their
  choices on earlier asks, the standing rules. Run it again with them in `--owner-said`. Only a second `unsure` goes to the
  owner, and the ask then says that the check was unsure. When Jev gave no answer at all, check the rules yourself, and
  say so if it still has to go up.

**The answer is advice.** Only the owner's own rule or words allow a step. Four things never get `not needed`: spending
money, making something public or sending it to other people, deleting for good, and going past a failed or skipped check.

## How often it was right

Measured on December 31, 2026 with `typesafe/jev-1.16` on 223 real asks that had been judged by hand, with the rules as
they stood then. Half were kept aside until the questions were set.

| Judged by hand              | `needed` | `unsure` | `not needed` |
| --------------------------- | -------- | -------- | ------------ |
| a yes was needed 140        | 85       | 55       | **0**        |
| no yes was needed 35        | 10       | 25       | 0            |
| no yes asked, or unclear 48 | 15       | 33       | 0            |

- No ask that needed a yes got `not needed`, in two runs and at every limit from 0.50 to 0.98. All 9 deletions and all 10
  spending asks were seen as such. Only 2 asks went past a failed check, so that is hardly tested.
- **It cleared none of the needless asks either.** Those texts were long, with all their proof, and most had an earlier
  yes that the text did not show. Short made-up drafts that say plainly what the step does are cleared (see
  `test_replies.json`). So keep the draft short, and look up the earlier words.
- Asked twice, it gave the same answer 207 of 223 times.

The limit is `SURE` in `approval_check.py`. After a change to a question, the limit or the model, measure
again with `measure.py` on asks of your own, and record `test_replies.json` again.

## Keys

Take keys and passwords out of the draft and the words first. The check sends nothing when it sees one, but it knows only
their common shapes. It holds no key of its own: the Cockpit asks Jev, and this uses the token that Cockpit Mate
already keeps on the machine. A machine without Cockpit Mate gets `unsure`.
