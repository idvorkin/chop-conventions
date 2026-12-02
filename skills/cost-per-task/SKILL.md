---
name: cost-per-task
description: Median API-equivalent $ cost per task (Kun Chen's health metric for a codebase that agents mostly write) from Claude Code transcripts, with a 7-day sliding median, p75/p90, the costliest tasks and the unattributed share. Use when asked "what does a task cost", "$ per task", "is this codebase getting more expensive for agents", or in a weekly retro.
allowed-tools: Bash, Read
---

# Cost per task

Announce: "I'm using cost-per-task for the last N days."

## What it measures

Kun Chen [counts](https://x.com/kunchenguid/status/2125378087689068798) median $ cost per task as one of the most important health metrics for a codebase that agents mostly write. Bad code is code that raises the future cost per task for no benefit. A task is ["the most common unit of completed work in a project, as long as it's a consistent definition"](https://x.com/kunchenguid/status/2125393088415977746).

Here a task is a **bead** (a bd issue), and the metric covers beads that **closed** in the window. Cost is every token in the Claude Code transcripts under `~/.claude/projects` (main sessions and subagents), priced at API list prices from `dev-setup/tools/prices.toml`.

**The dollars are API-equivalent.** On a subscription nobody pays them. They are what the same tokens would cost on the API. They are comparable only within one setup: the same person, models, harness and task definition. Do not compare them with anyone else's numbers. Only the trend means anything.

## Run

The tool lives in this repo, so resolve the skill's symlink to find it:

```bash
CHOP="$(realpath ~/.claude/skills/cost-per-task)/../.."
nice -n 19 "$CHOP/dev-setup/tools/cost_per_task.py" --days 14
```

From the chop-conventions checkout, `just cost-per-task --days 14` does the same.

| Flag                 | Default | Use                                                                            |
| -------------------- | ------- | ------------------------------------------------------------------------------ |
| `--days N`           | 14      | Window: tasks that closed in it count.                                         |
| `--lookback N`       | 30      | Also price N days before the window, so early closers keep their earlier cost. |
| `--min-cost $`       | 0.50    | Drop tasks under this cost (stray mentions). Pick one floor and keep it.       |
| `--repo PATH`        | none    | Add a bd store. Stores under every transcript `cwd` are found anyway.          |
| `--hide REGEX`       | none    | Mask matching task titles as `[hidden]`. Also `$COST_PER_TASK_HIDE`.           |
| `--top N` / `--json` | 10      | How many costliest tasks to list; machine-readable output.                     |

It reads every transcript in the window plus the lookback, so a run takes a minute or two. Wrap it in `nice`.

## Reading the output

- **Window cost and tiers.** Every dollar lands in one tier, from most to least trusted:
  - `task`: a `Task: <id>` line in the prompt or brief;
  - `brief`: any other bead id in the prompt or brief;
  - `branch`: the bead id in the git branch;
  - `turn`: ids the turn's tool calls named;
  - `parent`: a subagent inherits from the turn that spawned it;
  - `none`: unattributed.
- `task` + `brief` + `branch` is explicit. `turn` + `parent` is inference.
- **Closed in window** is the metric. **Still open** is reported apart so a long task can't skew it. **Closed earlier** counts tasks that closed before the window but still cost something inside it.
- **Median, not mean.** A few runaway tasks dominate the mean. Read p75 and p90 for the tail.
- **7d sliding median.** Each row is the median of the tasks that closed in the 7 days up to that date (UTC). Read the slope, not the level: a steady climb while the codebase grows is the signal Kun watches for. A `--days 7` run prints one row. Run `--days 30` for a trend.
- **Prices as of** and **unpriced tokens** are printed, never assumed. A non-zero unpriced count means a model is missing from `prices.toml`. Add it instead of trusting the total.

## The convention that makes it work

Attribution is only as good as the task ids in the transcripts. The shared rule in `claude-md/global.md`:

- every agent brief opens with `Task: <bead-id>` on its own line (fan-out agents for one task carry the same id);
- branches carry the bead id (`<bead-id>-slug`).

## When the unattributed share is high

Fix the briefs, not the heuristics. Look at which sessions land in `none` or `turn` and make their briefs open with `Task: <id>`. A rising `task` share over the weeks shows the convention taking hold.

## Privacy

The tool prints bead ids and titles, never transcript text. Titles can still name private work: set `$COST_PER_TASK_HIDE` in your own environment, never in this repo, before sharing output.

## Caveats

- **Transcripts are pruned.** Claude Code deletes transcripts after `cleanupPeriodDays` (30 by default), so a task older than that loses its early cost, and so does one that began before `--lookback`. The `Priced ... since` line shows how far back the data goes.
- **Parent and child beads are separate tasks.** Briefs that name an epic and a child attribute to the deepest child named.
- **Tracking beads soak up cost.** A long-lived "session" or tracking bead named in every brief becomes the costliest "task". Name the real task in the `Task:` line.
- **Codex and other harnesses are not covered.** Only `~/.claude/projects` is read.
- **Prices change.** Update `prices.toml`, which carries its own date. Haiku's cache prices are assumed, not documented.
- **Goodhart.** Splitting tasks smaller lowers the median too. Read the median together with the task count and the total.
