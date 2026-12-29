---
name: muse-herdr
description: Drive a Muse Code instance in a Herdr pane as a sub-agent — a precise brief in a file, a worktree of its own, a watcher that wakes you on its approval prompts, and headless `muse exec` for batch grading or image labelling. Muse is the cheap model; the heavy thinking, the decisions and anything the sandbox cannot run stay with the caller.
allowed-tools: Bash, Read, Write
---

# Muse through Herdr

Muse (Igor's Muse Code, contributor tier, model `muse-spark-*`) is the cheap sub-agent: a night of several hundred
sessions costs a few dollars. From a precise brief it writes good analysis and test code, and it can see images.
You decide, answer its prompts, review its work, and run anything heavy.

It runs sandboxed: it reads and writes the repo and `/tmp`, can neither read nor write `~/tmp`, and may not be able
to run Xcode, simulators or Core ML.

Before any Herdr command, confirm you are inside a Herdr pane (`test "${HERDR_ENV:-}" = 1`), and read the
`herdr` skill for the CLI.

## 1. Interactive Muse in a pane (design, code, refactors)

1. **Brief in a file, not in the prompt**: `/tmp/<scope>/<task>-brief.md`. Follow `brief-template.md` next to this
   file: who it is, where to work, what to read first, the steps with file:line references, what it must not
   touch, how each step lands (commit format, tests, the rung it cannot run), where to write status. State
   decisions already taken as decisions, not questions.
2. **Its own worktree, from Herdr.** `herdr worktree create --cwd <repo> --branch <name> --base main --no-focus`
   makes the checkout under `~/.herdr/worktrees/<repo>/<name>` and a pane whose shell starts there, so its commits
   cannot land on the main checkout's branch. **Copy in the gitignored assets before anything builds** (downloaded
   models, fixtures, `.env`), or run the repo's fetch recipe: without them the build still succeeds and the app
   fails in a way that looks like Muse's change.
3. **Start or reuse the pane.** `herdr agent list` names existing ones. A new one goes in the worktree's root pane
   (`root_pane.pane_id` in the create output): `herdr agent start <name> --kind muse --pane <pane-id>`
   (`--kind codex` works the same). Use the default profile; the auto-mode classifier refuses auto-approve flags
   on the agent's command line. On `agent_not_ready` or `agent_blocked`, read the pane first; a CLI self-update
   prompt (Codex) gets Skip (`send-keys <name> 2`, then `Enter`), then prompt again.
4. **Prompt with the file.** `herdr agent prompt <name> "Read /tmp/<scope>/<task>-brief.md and do what it says,
starting with step 1."` Do not `--wait` on a long job.
5. **Watch it.** Arm a persistent Monitor on `<this skill dir>/watch.py <name>`; with no names it follows every
   named Muse in `herdr agent list` (`--kind` for another agent), including new ones. It prints `BLOCKED` (a
   prompt, with the last screen lines), `FAILED` (its model call failed), `STALLED` (the screen hasn't moved for
   five minutes), a line when it settles, and `WATCHER` when a `herdr` call fails, so silence never means it went
   blind.
6. **Answer its prompts.** Read the prompt, then `herdr agent send-keys <name> y` (or the key it names). Igor: "You
   can always approve Muse." Still stop for anything destructive (`rm -rf`, `reset --hard`, a push). Never run a
   parser that types keys by itself: it can match a sub-agent's output and type into Muse's input.
7. **Read results from files.** Muse's terminal is on the alternate screen, so `herdr agent read` recovers little
   of a long answer. The brief names a status file (`/tmp/<scope>/<task>-status.md`) and an output file; copy them
   to `~/tmp/agent/notes/` when done.
8. **It verifies what it can.** Muse runs the host tests if the sandbox allows. When it can't (a simulator run, a
   device build), the brief tells it to write the exact command into the status file and pause; you or the user
   run it. One commit per step, referencing the issue, never a push from the sandbox.

## 2. Review, then merge

**Review every Muse change before it merges; green tests are not a review.** Igor: "From now on, you need to code
review Muses' changes. Especially any changes to stories, documents, or architecture. They get a lot shittier."

When the status file says committed:

1. **Read `git log main..<branch>`.** A branch can carry an older job's commits under the one you asked for.
2. **Read every prose change yourself**: `git diff main..<branch> -- docs/ '*.md'`. A Muse's story edit becomes the
   spec, and its doc edit becomes what the next agent believes. Fix wording that overstates, drops a scenario, or
   records a status the tests have not earned. Better, write stories, docs, READMEs and architecture notes
   yourself; when a Muse must touch them, rewrite its diff rather than accept it.
3. **Run a read-only reviewer agent over the code** (findings with file:line, scenario, fix, and a verdict line, to
   `~/tmp/agent/notes/<date>-<topic>-review.md`). Fix the real findings or send them back to the Muse.
4. **Test and merge.** Host tests on the branch, `git merge --ff-only <name>`, then the simulator or phone run for
   what the host cannot see. Expect about one compile fix per branch: Muse cannot build the app or a second
   module, so anything crossing a module boundary (access levels, an `init(from:)` that clashes with `Decodable`,
   an implicit `self` in a closure) only shows on your build.
5. **Close out.** `herdr worktree remove`, and close the issue with what was verified where and that the review
   happened.

## 3. Several Muses

The panes are yours to run. Igor: "Feel free to use multiple Muses. Remember you can manage all Herdr panes. You're
the manager. Drive it."

- One pane per job, with its own name, brief, worktree and status file. Reuse an idle Muse for the next brief before
  starting another; otherwise split a pane (`herdr pane split --pane <id> --direction right --cwd <repo>
--no-focus`). Close panes whose agent is done and whose output is saved.
- **Never restart the user's own interactive Muse pane**, not even to change its profile.
- They share the machine: run as many heavy processes at once as its memory and CPU hold, and headless graders count
  against the same memory.

## 4. Headless Muse for grinding (grading, labelling, anything with an image)

```bash
muse exec --image <png> --reasoning-effort low --prompt-file <rubric.txt>
```

- About 15 s a frame; the answer's JSON is the last `{…}` line.
- **Two or three in parallel at most** on a 16 GB Mac beside an interactive Muse; more get killed for memory.
- Make the grader resumable (skip frames already in the CSV) and print a per-clip summary. Reference:
  `exercise-analyzer/scripts/model-trials/grade-dots.sh` with `grade-dots-rubric.txt`.
- Decide on 30 graded frames or more; ten are noise. The count still moves by one or two between runs of identical
  frames.
- **Never route this to Sonnet or the Claude API.** Igor: "No, I don't want you to use Sonnet. I want you to use
  Muse. It's way cheaper."

Scanned book pages are the exception to that cap. They are short independent `muse exec --image` calls:
`--reasoning-effort low`, `--max-model-steps 8`, `--user-input-auto-resolve`, a transcription prompt, and a
JSON schema whose only field is `markdown`. Fan them out 30 at a time, skip a page whose JSON already parses,
and lower the fan-out only if the machine starts killing `muse`. The raw-ebooks tool that does this is
`tools/muse-ocr-pages.py`; the ebook-to-md skill has the steps. Do not apply the two-or-three cap to that job.

## 5. A dead session

"◆ keychain item for meta is unreadable (os status -67701)" after a prompt, with no work following, means the
session's keychain access expired. Kill it and resume the same conversation, which holds everything it read:

1. `herdr agent send-keys <name> ctrl+c`, three or four times, until the shell prompt is back.
2. `muse resume --last` in that pane. If that isn't the right conversation, use the resume option and pick the one
   whose first prompt matches your brief.
3. Re-send the last prompt. Give the brief to another Muse only if the resume fails.

## What goes wrong

| Symptom                                                                          | Cause                                     | Fix                                                                                                                    |
| -------------------------------------------------------------------------------- | ----------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| Muse's next prompt starts with a stray `y`                                       | an auto-approver typed into its input     | stop the approver, backspace the input, use the watcher + `send-keys`                                                  |
| `agent_prompt_stalled`                                                           | the pane was not at an interactive prompt | `herdr agent get <name>`, read the screen, clear a dialog first                                                        |
| a long answer is not in `agent read`                                             | alternate screen                          | ask for the answer as a file under `/tmp`                                                                              |
| "keychain item for meta is unreadable (os status -67701)" and nothing follows    | the session's keychain access expired     | §5                                                                                                                     |
| the sandbox cannot run `xcodebuild` / the simulator                              | sandbox                                   | the status file names the command; the caller runs it                                                                  |
| "Reviewing approval request (N min · esc to interrupt)" for minutes              | Muse's own approval reviewer, stalled     | send `enter` (it approves); `y` lands in the input line; `esc` cancels the command and the turn, so re-prompt after it |
| `herdr agent prompt` fails with `agent_blocked` on an idle pane                  | a leftover task-selection state           | `herdr pane run <pane> "<prompt>"` types it in raw                                                                     |
| prompts truncated in the watcher's output                                        | three panes side by side                  | one tab per Muse: `herdr pane move <pane> --new-tab --workspace <ws> --no-focus`                                       |
| `herdr agent get` says blocked, the screen says "(ctrl+b to send to background)" | a long command running                    | nothing to answer                                                                                                      |
