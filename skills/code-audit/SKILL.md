---
name: code-audit
description: Use when asked to audit a repo or folder's code or architecture, "find hidden state machines", "what isn't tested", "which slow tests could be fast", "find options for property testing", or "find logic to pull out of views and handlers", in any language, iOS included. Reports only, changes nothing.
allowed-tools: Bash, Read, Glob, Grep
---

# Code audit

Read the code, report a short ranked list, change nothing. Four parts. Do only the part asked for; do all four when asked for "an audit".

Where installed, use `architect-review` for a design spec, `repo-doctor` for whether a repo has the house files, `ui-design` for how a screen looks, a code review for a diff. Use this for code that already exists.

## How to work

1. Read the instruction file, the test commands and the list of tests. Note the commit. If the target is too big to read whole, pick the parts with the most state or the most fixes in `git log`, and say which you picked.
2. Collect candidates with the part guides below.
3. Try to refute each candidate before it goes in the list:
   - Search for every reader and writer of the thing. A flag that looks stuck is often cleared in the caller, a `finally` or a reset.
   - "No test" means you searched the tests for the behaviour, including tests that reach it through another function.
   - Read the comments and docs for "on purpose". A comment that says a case is harmless is a claim: check it too.
   - Find how a person or a caller gets there. No route, no finding.
4. Prove what you can. Run a few lines against the real code, from a scratch folder outside the repo. Query real data only read-only.
5. Measure, don't quote. Times and test counts in docs and comments go stale. Run it, or write "estimate".

## 1. Hidden state machines

Several flags, optionals, timestamps or strings that together are one thing with a few named states.

Look for:

- A flag that every exit must remember to clear. List the exits and find the one that doesn't: the error path, cancel, a timeout, a second start.
- One fact stored twice (a name beside a flag, a cached copy, client and server). Find a path that updates one.
- One slot with several writers, where clearing yours wipes someone else's: an error line, a busy flag, keep-awake.
- A state guessed from something else: "no filename, so it was recorded here", "last run" that means "last attempt".
- A wait between the check and the write: a slow answer lands on a screen that has moved on. Check after every `await`, not only the first.
- An event with no end: asked, sent or locked, and nothing that expires it.

To prove one exists: write the fields as a table, mark the combinations that make no sense, then give the shortest list of calls that reaches one. If no calls reach one, there is no finding.

Report the states by name, the moves between them, and the one place that would write it. The test is every state against every event.

Not findings: settings that are free to combine, one flag with one writer and a `finally`, an optional that only means "not yet", a state that is already an enum.

## 2. Test ladder

Rungs run from fast to slow: plain function, database or process, simulator or browser, real device. Each behaviour belongs on the lowest rung that can fail for it.

- **No test:** rank by what breaks for a person, not by coverage. Money, lost data and permissions first.
- **Too slow:** a browser or simulator test whose assertion is about a value. Name the function to call instead, and the one slow case that stays to prove the wiring. Sleeps longer than what they wait for count too. A shortened wait must still let the test fail.
- **Proves nothing:** it mocks the thing under test, matches text in the source instead of running it, checks a second copy of the rule, builds by hand a record the real code would write differently, or has no assertion. Say which line you could delete with the test still green, and try it on a scratch copy.
- **Never runs:** no command, hook or CI starts it. Run it: it may be red.

Before calling a test a duplicate, name the lower test that covers the same case. Leave on the slow rung what needs it: focus, scroll, layout, gestures, video, permissions, the system's own screens. A source-text check is right when the text is the rule, such as "no outside links".

## 3. Property tests

A rule that holds for every input beats a list of examples when inputs are many and the rule is short.

| Rule                 | Where to look                                       | Generator must include                  |
| -------------------- | --------------------------------------------------- | --------------------------------------- |
| Round trip           | save/load, encode/parse, URLs, migrations           | the separator, empty, zero, Unicode     |
| Order doesn't matter | merges, sync, sets of events                        | ties and duplicates: tiny ranges of ids |
| Same result twice    | retries, imports, normalising, clean-up jobs        | a second run on its own output          |
| Limits               | prices, layout, paging, clamps                      | both sides of every threshold           |
| Never gets worse     | more input never lowers the result (or raises it)   | neighbouring values                     |
| Model against real   | caches, stores, queues, anything with several calls | random call sequences, time moving on   |

For each option give the rule as one line of code, the generator, the library, and the input you expect to break it. Try that input by hand first. If it fails, it is a bug and goes in the ranked list; if it holds, it is an option and goes under "Rules worth adding".

Libraries, checked December 2026; use what the repo already has:

- Python: Hypothesis (`RuleBasedStateMachine` for call sequences).
- JavaScript, TypeScript: fast-check (`fc.commands` with `fc.modelRun` for call sequences).
- Swift: `x-sheep/swift-property-based`, Swift 6.2 or later, works in Swift Testing and on Linux. For call sequences `nesevis/exhaust`, which needs Swift 6.4. Avoid SwiftCheck: last release 2019.
- Anything else: look up the current docs first.

Not findings: an input set already tested whole or at each edge, a rule that would only repeat the code, order that matters by design (first one wins).

## 4. Humble objects

Decisions stuck where only a slow test can reach: a SwiftUI `body`, a view model holding a camera, a request handler, a SQL loop, a timer callback. The fix is a plain function or value that decides, and a thin shell that does.

- Name the cut: function name, inputs, output, and what stays in the shell. Pass the clock, the random source and the network in.
- Say what becomes testable, and which slow test can go.
- Compare the rule with its other copies: the client and the server often disagree.

Not findings: a handler that reads, calls one function and writes; a branch that only picks a colour. If the cut would need more inputs than the code has lines, leave it.

## The report

At most seven findings, most harm for least work first. One cause is one finding, even when it shows up in two parts. Two causes are two findings, even in one file: if the title needs an "and", split it, and let the eighth fall to "Also seen". Each one has exactly these lines, one or two sentences a line:

```text
1. <what goes wrong, as a plain sentence>            [state | ladder | property | humble]
   Where:    src/door.py:21, :38
   Evidence: <the calls or the output that show it>
   Matters:  <who notices, and how often>
   Fix:      <the change and its test> · small (hours) | medium (a day) | large
   Sure:     ran it | traced it | suspect, and <what would settle it>
```

Then four short lists, one line per entry:

- **Rules worth adding:** property options that hold today: rule, generator, library. No more than five.
- **Also seen:** real but small. No more than five.
- **Looked fine:** what you checked and would leave alone, with the reason. Nothing here also appears above.
- **Not looked at:** folders not read, tests not run, tools you don't have.

If nothing survives, say so. An empty list is a good result.
