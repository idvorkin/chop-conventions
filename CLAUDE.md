# Chop Conventions

Reusable development conventions, skills, and agent definitions, pulled into multiple projects.

**Scope.** Claude Code workflow tooling and shared dev conventions: git workflows, telegram MCP, image lifecycle, host doctors, scripting defaults, skill packaging. **NOT for**: personal/body/health content for one human, project-specific data, or anything another developer pulling these conventions into their own machine wouldn't get value from. When in doubt, file an issue with the proposal rather than a PR (prior scope discussions: #77, #83).

## Commands

```bash
just              # List available targets
just fast-test    # pytest over skills/ and dev-setup/ tests, minus @pytest.mark.slow
just test         # Same as fast-test; the gate runs this. Not covered: the slow
                  # kill-test and the bun tests in skills/harden-telegram/server/tests/
just ty           # ty type check over every .py (dev group in pyproject.toml)
```

Pre-commit hooks (biome, prettier, ruff, ty, dasel, fast tests) run on `git commit`
and **will reformat staged files in place**. If a commit fails with "files were
modified by this hook", re-stage and re-commit — don't fight the formatter.

## Git Workflow

This repo uses a fork workflow via `idvorkin-ai-tools`. Check `gh auth status`; if running as `idvorkin-ai-tools`, push to the fork:

```bash
git push -u origin <branch>
gh pr create --repo idvorkin/chop-conventions
```

**Always work in a worktree, never the primary checkout.** Several Claude sessions share `~/gits/chop-conventions`, and a checkout, rebase or edit there silently clobbers their state. Start every task with `git worktree add .worktrees/<slug> -b <branch> upstream/main`, or reuse an existing worktree. The primary checkout stays on `main` as a stable read surface.

**An installed skill is the same trap.** `~/.claude/skills/<name>` is a symlink into the primary checkout, so editing through it mutates whatever branch is checked out there. Before touching any file under `~/.claude/skills/`, run `realpath`, then create a worktree off `upstream/main` and edit there. That includes editing `delegate-to-other-repo` while using it.

### Git gotchas

- **Local-only ignores go in `.git/info/exclude`, not `.gitignore`** (worktree dirs, caches, editor state). It is untracked, branch-independent and shared across linked worktrees. A `.gitignore` entry added mid-project is missing on older branches: check one out and `git clean -fd` wipes live worktrees, `git add -A` stages them.
- **`git check-ignore` on a directory-only pattern (`.worktrees/`) needs a real directory.** Query a subpath (`git check-ignore .worktrees/x`) or `mkdir` it first; otherwise it exits 1 and a working rule looks broken.
- **`git fetch origin` does NOT refresh `refs/remotes/origin/HEAD`.** Run `git remote set-head origin --auto` before reading `git symbolic-ref --short refs/remotes/origin/HEAD`, or a renamed default branch gives a stale answer.
- **After resolving a fix-style rebase, grep the whole file for the pattern being fixed.** Conflict markers only cover regions both sides touched; a concurrent refactor can add new instances elsewhere. Fix every hit before `rebase --continue`.
- **GitHub's `mergeable: MERGEABLE` does not mean rebase-clean.** A branch that absorbed main through merge commits can still conflict on a linear rebase. For a single-commit PR: fetch the PR's original change commit, `git rebase upstream/main`, resolve, `--force-with-lease` to the fork.
- **`git branch -d` refuses rebase-merged branches** even when patch-equivalent to main, because the SHA differs. `/up-to-date`'s `absorbable_branches` (via `git cherry` patch-id) is the authoritative signal: a branch listed there is safe to `-D`.

## Process-Signaling Safety

Scripts that signal processes by pattern (cpulimit, pkill, kill by comm match) MUST exclude lifeline processes or risk wedging the VM / locking out the SSH session: `tailscaled`, `etserver`, **`etterminal`**, `tmux` (bare + `"tmux:"*`), `sshd`, init-like (`sh`, `init`, `systemd`), and kernel threads (`kthreadd`, `kworker*`, `ksoftirqd*`, `migration*`, `rcu_*`). Test the exclude list with a unit test before deploying — see `skills/machine-doctor/doctor-guards.md` for an example.

**Tests for these signalling functions MUST mock their subprocess/OS calls.** Unmocked, they match legitimate processes on the dev box and SIGTERM them, the live Telegram MCP bridge included. Patch `asyncio.create_subprocess_exec` / `subprocess.run` / `os.kill` via `monkeypatch` before invoking the target. The test verifies return-type and error-handling, never the real kill path.

**A `run=subprocess.run` default argument silently defeats that mocking**: defaults bind when the function is defined, so real subprocess calls leak through a test that looks mocked. Declare `run=None` and resolve `if run is None: run = subprocess.run` in the body. Reference: `skills/bulk/chop_bulk/*.py`.

## Scripting Language Defaults

**Default to Python for any non-trivial script, not shell.** Shell is for one-liners and the occasional `just` target. Anything with branching, data structures, or more than ~20 lines should be Python.

- **Self-bootstrapping**: a `uv run --script` shebang with an inline PEP 723 dependency block, so there is no venv, `pip install` or setup. Default to `requires-python = ">=3.13"`, without `from __future__ import annotations` or compatibility shims. See [`python/uv-shebang-deps.md`](python/uv-shebang-deps.md) and [`python/python-cli.md`](python/python-cli.md).
- **Type-annotate everything; `just ty` must pass.** A new third-party import goes in both the script's PEP 723 block and the `dev` group in `pyproject.toml`; a script that imports its siblings needs its directory in `[tool.ty.environment] extra-paths`.
- **Dependencies must earn their keep.** If a human will type `--help`, use Typer (`typer>=0.12`; Rich comes with it). If only Claude or a pipeline calls it, stay stdlib-only and emit JSON.
- **Typer subcommands replace manual mutual exclusion.** Batch-vs-single mode and flags that can't combine are subcommands, not `parser.error()` calls.
- **Lazy-import deps that tests don't need.** Tests and pre-commit hooks import the module in system Python, without `uv`. Put `import typer` and the like inside `_build_app()`, called only from `if __name__ == "__main__":`.
- **Put pure logic behind functions** that can be unit-tested without subprocess mocking, and shell out to `git`, `gh` and the rest through a thin wrapper.

References: [`skills/up-to-date/diagnose.py`](skills/up-to-date/diagnose.py) (stdlib-only, parallel subprocess calls, tested pure functions) and [`skills/harden-telegram/tools/telegram_debug.py`](skills/harden-telegram/tools/telegram_debug.py) (Typer, `_build_app()`, `app.callback(invoke_without_command=True)` for a default mode).

## Parsing Claude Session Data

- **Subagents live at `~/.claude/projects/<proj>/<session-uuid>/subagents/agent-*.jsonl`**, NOT inside the main session JSONL. Glob `**/subagents/*.jsonl`, or you undercount tokens by about 18%.
- **One assistant message spans several lines; dedupe on `message.id`.** Claude Code writes one line per content block and repeats `message.usage` on each, so summing per line overcounts. Reference: `dev-setup/tools/cost_per_task.py`.
- **Advisor tokens are missing from the top-level usage.** With the advisor tool, `message.usage.iterations[]` holds one entry per model call, and the `advisor_message` entries carry their own `model`. Price each iteration at its own model whenever `iterations` is present.
- **Bash `tool_use.input.command` is frequently compound** (`cd ~/gits/foo && gh pr create …`). Use `re.search(r"\bcmd\b", command)`; an anchored `re.match` drops about 25% of real invocations.

## Diagnostics: Code Over Prose

**Diagnostic checks belong in scripts, not in skill/doc prose.** Skills describe WHEN to diagnose and HOW to recover; code describes WHAT to check. Paths move: code errors loudly, prose rots silently. If you catch yourself writing "check X at path Y" in a skill, move it to the doctor.

- **Vendor the doctor _into_ the skill** (`skills/<name>/tools/`), never into the source repo it diagnoses; it must run on a machine without that repo checked out.
- Parameterize runtime/source paths with env vars (e.g. `LARRY_TELEGRAM_DIR`, `TELEGRAM_SOURCE_DIR`), not constants.
- Reference: `skills/harden-telegram/tools/telegram_debug.py`: `doctor` with `ok`/`warn`/`fail`/`note` accumulators, `paths` for the file inventory, inline log tails.

## Diagnostics: Out-of-Band Notification

**A diagnostic tool must not depend on the thing it's diagnosing.** A watchdog that notifies through the MCP bridge it's watching, a healthcheck inside the process it's checking, or a backup verified by the backup system all go silent exactly when they need to scream. Reference: the `skills/harden-telegram` watchdog alerts with `telegram_debug.py direct-send` (straight to the Telegram Bot API), never the MCP `reply` tool.

## Report Generators: Measure, Don't Hardcode

**Factual claims in generated output must be computed from the actual data, not hardcoded as constants.** LLM-written report code reaches for footnotes that _sound_ measured ("0 X observed", "no errors found") but are string literals, and turn false without anyone noticing. If you can't derive a number or category from the input, drop the assertion or phrase it as a question the reader must answer.

**Same rule for transform skills** (chroma-key, resize, transcript scrub, audio strip): compute a quality metric after the transform, print to stderr, exit nonzero on threshold violation under `--strict`. Visual inspection misses silent failures. See `skills/gen-image` for the `flood-fill + eval_alpha` pattern.

## Compiled-Tool Staleness Check

**When a user reports "I don't see the new feature" after code changes to a compiled tool, first check the installed binary's mtime, not the source.** Compare `ls -la $(which <tool>)` or `stat` against the commit time. `cargo test` / `cargo build` does NOT replace `~/.cargo/bin/<tool>`; use `cargo install --path . --force`. Don't open the debugger until you've confirmed the binary contains the change.

## Environment Primitives: Use `rmux_helper`

**For tmux, `/proc`, or system-introspection primitives, call `rmux_helper <subcommand>` — do NOT hand-roll shell/Python equivalents.** It is the Rust utility at `~/gits/settings/rust/tmux_helper/`; `rmux_helper --help` lists the subcommands. Highlights:

- `rmux_helper side-edit [file]` / `side-run <cmd>` — open a file in the side nvim pane, or run a command there.
- `rmux_helper parent-pid-tree` — which tmux pane am I in? It walks the caller's parent processes, so it stays right from a backgrounded or reparented process. **Don't use `tmux display-message -p '#{pane_id}'` there**: with a stale `TMUX_PANE` it falls back to the most recently active pane, which can be another session's.

**When a primitive you need doesn't exist, add a subcommand to `rmux_helper`** rather than duplicating the logic in every caller. Follow the `Subcommand` enum pattern in `rust/tmux_helper/src/main.rs`, add unit tests, rebuild with `cargo install --path . --force`. The dependency on `idvorkin/settings` is accepted.

## Abstractions: Wait for N=2

**Don't generalize a pattern into templates or a framework until you have at least two concrete instances.** With one, write it directly and point at it as a _reference implementation_, not a template to clone.

## GitHub Actions + Claude Code SDK

Before modifying any workflow that uses `anthropics/claude-code-action@v1`, read [`dev-inner-loop/github-action-claude-code-action-gotcha.md`](dev-inner-loop/github-action-claude-code-action-gotcha.md). Critical traps: the YAML must byte-match the default branch or token exchange 401s, `show_full_output` defaults to `false` (hiding Claude's activity), fork PRs can't get OIDC tokens (use `pull_request_target`), and Node 20 actions are forced onto Node 24.

## Shared CLAUDE.md Fragments

`claude-md/global.md` holds rules that are **both universally applicable AND ones the user intends to share.** When migrating a flat `~/.claude/CLAUDE.md` bullet into fragments, confirm per-rule — a rule being _defensible_ on every machine doesn't mean the user _wants_ it on every machine. Personal-preference rules (caution defaults, push-handling conventions) belong in `machines/<name>.md` or stay flat, even when the rule reads as universally good practice. Scrub project-specific identifiers (project names, issue IDs) when migrating — shared fragments propagate to every opted-in machine.

## Structure

- `dev-setup/` - Development environment configuration (beads, hooks, gitignore, justfile, tailscale)
- `dev-inner-loop/` - Development workflow conventions (clean code, commits, PRs, guardrails)
- `skills/` - Reusable Claude Code skills (each is a directory with a `SKILL.md`)
- `claude-agents/` - Agent definitions (code-review, conversation-log-publisher, image-content-analyzer, etc.)
- `deployment/` - Deployment guides (surge.sh, iOS device signing)
- `copied_prompts/` - Reference prompts from other sources
- `python/` - Python-specific conventions
- `pwa/` - PWA-specific specifications and patterns
- `ios-app/` - iOS app conventions: `libraries.md` (recommended libraries, tools and agent skills; canonical; `libraries.html` is the Lavish review snapshot it came from, and `libraries-review-astra.md` the Codex second opinion)
- `useful-snippets/` - Reusable patterns for cross-project tasks
- `docs/` - Design specs and documentation
- `zz-chop-logs/` - Session logs

## Skills

Skills are Claude Code slash commands that live in `skills/<name>/SKILL.md`.

### Conventions

- Each skill is a directory containing at minimum a `SKILL.md` with YAML frontmatter (`name`, `description`, `allowed-tools`)
- Skill names must not collide with Claude Code built-in commands (e.g., use `machine-doctor` not `doctor`)
- **Pure markdown is the default.** Helpers (Python, shell) only earn their place when they (a) parallelize subprocess calls AND (b) need unit-tested classification logic. For "figure out which thing the user means" reasoning, use the markdown prompt. Reference: `up-to-date` earned its `diagnose.py`; `learn-from-session` and most others stay pure markdown.
- Skills are installed by **symlinking** into Claude Code's skill directories:
  - Machine-level (all projects): `~/.claude/skills/<name>` -> `<chop-conventions>/skills/<name>`
  - Project-level (one project): `<project>/.claude/skills/<name>` -> `<chop-conventions>/skills/<name>`
- After adding a skill, create the symlink and document it in the README skills table
- After `/up-to-date` pulls new commits, check the pull delta for newly-added `skills/<name>/` dirs and offer to symlink them into `~/.claude/skills/`. If the delta added no skills, say nothing. Never link automatically.
- **Never edit an installed skill through its symlink**: see "Git Workflow".
- **Third-party skills and external binaries are tracked in [`dev-setup/external-tools.yaml`](dev-setup/external-tools.yaml), not in `skills/`** — `skills/` is for skills this repo authors and symlinks out. `/up-to-date` may run `dev-setup/tools/tool_doctor.py` and OFFER the install command for anything missing; it never runs one. See [`dev-setup/external-tools.md`](dev-setup/external-tools.md).

### Size Guideline

When a skill's `SKILL.md` exceeds ~500 lines, or a single tier's detail exceeds ~100 lines, factor the tier into a supplementary `.md` in the same directory with a "loaded on demand" note at the top. `SKILL.md` stays navigable at a glance; detailed runbooks live next door. See `skills/machine-doctor/doctor-guards.md` as a reference.

## Agents

Agent definitions live in `claude-agents/`. These are markdown files that define specialized agents for use with the Agent tool. See `AGENTS.md` for beads integration and session workflow.

## Plugins

Marketplace plugins I rely on across projects (user scope). Install with `/plugin install <name>@<marketplace>`.

**`claude-plugins-official`** — `anthropics/claude-plugins-official`

- `superpowers` — core skills framework: brainstorming, TDD, debugging, planning, etc.
- `claude-md-management` — audit and improve CLAUDE.md files
- `code-simplifier` — review and simplify changed code
- `pyright-lsp`, `typescript-lsp`, `rust-analyzer-lsp` — language servers for the LSP tool

**`claude-code-plugins`** — `anthropics/claude-code`

- `frontend-design` — distinctive, production-grade UI generation
- `pr-review-toolkit` — specialized agents for PR review (comments, tests, silent failures, type design)

**`beads-marketplace`** — `steveyegge/beads`

- `beads` — AI-supervised issue tracker; hooks into `SessionStart` / `PreCompact` to prime context

<!-- BEGIN BEADS INTEGRATION v:1 profile:minimal hash:970c3bf2 -->

## Beads Issue Tracker

This project uses **bd (beads)** for issue tracking. Run `bd prime` to see full workflow context and commands.

### Quick Reference

```bash
bd ready              # Find available work
bd show <id>          # View issue details
bd update <id> --claim  # Claim work
bd close <id>         # Complete work
```

### Rules

- Use `bd` for ALL task tracking — do NOT use TodoWrite, TaskCreate, or markdown TODO lists
- Run `bd prime` for detailed command reference and session close protocol
- Use `bd remember` for persistent knowledge — do NOT use MEMORY.md files

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/SYNC_CONCEPTS.md for details and anti-patterns.

## Agent Context Profiles

The managed Beads block is task-tracking guidance, not permission to override repository, user, or orchestrator instructions.

- **Conservative (default)**: Use `bd` for task tracking. Do not run git commits, git pushes, or Dolt remote sync unless explicitly asked. At handoff, report changed files, validation, and suggested next commands.
- **Minimal**: Keep tool instruction files as pointers to `bd prime`; use the same conservative git policy unless active instructions say otherwise.
- **Team-maintainer**: Only when the repository explicitly opts in, agents may close beads, run quality gates, commit, and push as part of session close. A current "do not commit" or "do not push" instruction still wins.

## Session Completion

This protocol applies when ending a Beads implementation workflow. It is subordinate to explicit user, repository, and orchestrator instructions.

1. **File issues for remaining work** - Create beads for anything that needs follow-up
2. **Run quality gates** (if code changed) - Tests, linters, builds
3. **Update issue status** - Close finished work, update in-progress items
4. **Handle git/sync by active profile**:

   ```bash
   # Conservative/minimal/default: report status and proposed commands; wait for approval.
   git status

   # Team-maintainer opt-in only, unless current instructions forbid it:
   git pull --rebase
   bd dolt push
   git push
   git status
   ```

5. **Hand off** - Summarize changes, validation, issue status, and any blocked sync/commit/push step

**Critical rules:**

- Explicit user or orchestrator instructions override this Beads block.
- Do not commit or push without clear authority from the active profile or the current user request.
- If a required sync or push is blocked, stop and report the exact command and error.

<!-- END BEADS INTEGRATION -->
