---
name: approval-check
description: Ask Jev for a second opinion on whether a draft ask needs the owner's approval at all, by their standing rules and their own words. Use before you show the owner a card or message that asks for a yes, such as changing a setting, installing something, sending something out or choosing between options. Not for merges when the app already reads the rules for those.
allowed-tools: Bash, Read
---

# Approval check

An ask that the owner's rules had already settled costs them a stop for nothing. This reads the draft against the rules
before it goes up:

```bash
~/.claude/skills/approval-check/approval_check.py --ask draft.html --rules rules.jsonl --owner-said words.txt --about <id>
```

- `--ask`: the draft, plain or HTML; `-` reads standard input. Say in it what the step would do.
- `--rules`: every standing rule in force, as your brief lists them: one JSON object with `id` and `text` per line. Any
  other lines are passed over. With no such line, each paragraph is a rule.
- `--owner-said`: the owner's own words and choices on this work, verbatim. Leave it out when there are none.
- `--about`: an id for the record, never a sentence.

It prints one JSON object and always ends with 0:

```json
{ "answer": "not needed", "rule": "own-machines", "confidence": 0.95, "why": "This rule allows the step without asking." }
```

| Answer       | What you do                                                                                              |
| ------------ | -------------------------------------------------------------------------------------------------------- |
| `not needed` | Read the rule it names. When it does cover the whole step, go on without asking.                         |
| `needed`     | Ask, and say near the top which rule asks for the yes.                                                   |
| `unsure`     | Weigh the rules yourself. When in doubt, ask, and say that the check was unsure or could not be reached. |

**The answer is advice.** Only the owner's own rule or words allow a step. Four things never get `not needed`: spending
money, making something public or sending it to other people, deleting for good, and going past a failed or skipped check.

## Keys

Take keys and passwords out of the draft and the words first. The check sends nothing when it sees one, but it knows only
their common shapes. It holds no key of its own: the Cockpit asks Jev, and this uses the token that Cockpit Mate
already keeps on the machine. A machine without Cockpit Mate gets `unsure`.
