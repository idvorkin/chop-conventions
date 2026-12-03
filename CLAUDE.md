# Chop Conventions

Reusable development conventions, skills, and agent definitions designed to be pulled into multiple projects.

**Scope.** Claude Code workflow tooling and shared dev conventions: git workflows, telegram MCP, image lifecycle, host doctors, scripting defaults, skill packaging. **NOT for**: personal/body/health content for one human, project-specific data, or anything another developer pulling these conventions into their own machine wouldn't get value from. When in doubt, file an issue with the proposal rather than a PR. See open issues #77 (skill grouping) and #83 (back-care wrong-repo proposal) for prior scope discussions.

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

This repo uses fork workflow via `idvorkin-ai-tools`. Check `gh auth status` — if running as `idvorkin-ai-tools`, push to the fork:

```bash
git push -u origin <branch>
gh pr create --repo idvorkin/chop-conventions
```

## Git Inner-Loop

- **Always work in a worktree, never the primary checkout.** Multiple Claude sessions may share `~/gits/chop-conventions` at once — any branch checkout, rebase, or edit on the primary silently clobbers their state. Start every task with `git worktree add .worktrees/<slug> -b <branch> upstream/main` (or re-use an existing worktree) and do the work there. The primary checkout stays on `main` as a stable read surface for other sessions. This generalizes the global "Editing Skills: Symlink Trap" rule from skill files to all work in this repo — rebases, conflict resolution, feature branches, everything. Worktree dirs live under `.worktrees/` and are ignored via `.git/info/exclude`, so they never pollute branch history.
- **`.git/info/exclude` for local-only ignores.** Ephemeral or per-machine ignore entries (worktree dirs, caches, editor state) that must NOT touch branch history go in `.git/info/exclude`, not `.gitignore`. Untracked, branch-independent, shared across linked worktrees via `git rev-parse --git-common-dir`. `git check-ignore` respects it the same as `.gitignore`.
- **Adding personal-workflow entries to `.gitignore` mid-project is branch-dependent and bites on checkout.** If `.worktrees/` (or any similar dir) is ignored on branches that include the addition but not on older branches, checking out an older branch makes the dir show as untracked: `git status` noise, `git clean -fd` will wipe live worktrees, `git add -A` will stage them. Acceptable when the entry was present from the initial commit (every branch has it); otherwise prefer `.git/info/exclude`.
- **`git fetch origin` does NOT refresh `refs/remotes/origin/HEAD`.** Run `git remote set-head origin --auto` before reading `git symbolic-ref --short refs/remotes/origin/HEAD` or you'll get stale values when the default branch was renamed (e.g. master → main) since clone. Idempotent no-op if origin/HEAD already matches.
- **Fix-style PR rebases: grep after resolving.** Conflict markers only cover regions both sides touched — a concurrent refactor can introduce new instances of the anti-pattern the fix PR was replacing in non-conflicting code the PR author never saw. After clearing `<<<<<<<` markers, grep the whole file for the pattern and fix every hit before `rebase --continue`.
- **GitHub `mergeable: MERGEABLE` does not mean rebase-clean.** When a PR branch absorbed main via `git merge main` commits, GitHub's mergeability check reports MERGEABLE because the PR's recorded history already has the conflict resolution baked in — but a linear rebase onto the current base (dropping those merge commits) can still hit genuine conflicts. To deliver a single-commit PR: fetch the PR's original change commit, `git rebase upstream/main`, resolve, `--force-with-lease` to the fork. Don't trust `gh pr view`'s `mergeable` field as a proxy for "clean to rebase."
- **`git branch -d` refuses rebase-merged branches even when patch-equivalent to main.** After an upstream rebase-merge assigns a different SHA, the local branch's commit isn't literally an ancestor of `main`, so `-d` balks with "not fully merged." The `/up-to-date` skill's `absorbable_branches` (via `git cherry` patch-id) is the authoritative safety signal; when a branch is listed there, `-D` is safe regardless of merge style, and the skill's `-d || -D` loop relies on exactly that.
- **Pre-commit `test` hook can corrupt the outer repo.** `skills/up-to-date/test_diagnose.py` shells out to `git` in a tempdir but inherits `GIT_INDEX_FILE` / `GIT_WORK_TREE` from the enclosing pre-commit, writing stub content to the real index AND injecting `core.worktree = /tmp/...` into `.git/config` (breaks every subsequent git command with `fatal: Invalid path`). After any failed `test` hook run, check `git status` and `grep /tmp .git/config`. Workaround: `SKIP=test git commit ...` for changes that don't exercise `up-to-date`. Tracked in #109.
- **`git check-ignore` on directory-only patterns needs a real directory.** A trailing-slash pattern (`.worktrees/`) only matches when the target exists on disk as a directory — git can't classify a non-existent path as a directory, so `git check-ignore -q .worktrees` returns exit 1 and the rule looks broken when it's fine. Verify by querying a concrete subpath (`git check-ignore .worktrees/x`) or `mkdir` the dir first; plain patterns without trailing slash match non-existent paths normally.

## Process-Signaling Safety

Scripts that signal processes by pattern (cpulimit, pkill, kill by comm match) MUST exclude lifeline processes or risk wedging the VM / locking out the SSH session: `tailscaled`, `etserver`, **`etterminal`**, `tmux` (bare + `"tmux:"*`), `sshd`, init-like (`sh`, `init`, `systemd`), and kernel threads (`kthreadd`, `kworker*`, `ksoftirqd*`, `migration*`, `rcu_*`). Test the exclude list with a unit test before deploying — see `skills/machine-doctor/doctor-guards.md` for an example.

**Tests for these signalling functions MUST mock their subprocess/OS calls.** An unmocked "smoke test" that invokes the real `pkill`/`os.kill`/`create_subprocess_exec` against the dev box's real process table will match legitimate running processes and SIGTERM them — this nuked a live Telegram MCP bridge mid-session on 2026-04-12. Patch `asyncio.create_subprocess_exec` / `subprocess.run` / `os.kill` via `monkeypatch` before invoking the target. The test verifies return-type and error-handling, never the real kill path.

**`run=subprocess.run` default-arg pattern silently defeats test mocking.** Defaults bind at function-def time, so `patch("mod.subprocess.run", ...)` doesn't affect calls that captured the default. Symptom: tests appear to pass the mock-injection path but real subprocess calls leak through. Fix: declare `run=None` and resolve `if run is None: run = subprocess.run` in the body — the module-global lookup at call time is what makes patching work. Reference: `skills/bulk/chop_bulk/*.py`.

## Scripting Language Defaults

**Default to Python for any non-trivial script, not shell.** Shell is for one-liners and the occasional `just` target. Anything with branching, data structures, or more than ~20 lines should be Python.

- Use the `uv run --script` shebang with an inline PEP 723 dependency block so scripts self-bootstrap — no venvs, no `pip install`, no setup steps for the user. Default to `requires-python = ">=3.13"` — no need for `from __future__ import annotations` or compatibility shims. See [`python/uv-shebang-deps.md`](python/uv-shebang-deps.md) and [`python/python-cli.md`](python/python-cli.md).
- **Type-annotate everything; `just ty` must pass.** A new third-party import goes in both the script's PEP 723 block and the `dev` group in `pyproject.toml`; a script that imports its siblings needs its directory in `[tool.ty.environment] extra-paths`.
- Stdlib is enough for most helpers. Only add dependencies when they earn their keep (Typer + Rich for user-facing CLIs; plain stdlib for programmatic JSON-emitting helpers).
- Put pure logic behind functions that can be unit-tested without subprocess mocking. Shell out to external tools (`git`, `gh`, etc.) through a thin wrapper so the business logic stays testable.
- Working example: [`skills/up-to-date/diagnose.py`](skills/up-to-date/diagnose.py) — stdlib-only, `uv run` shebang, parallelized subprocess calls, unit-tested pure functions.
- **Lazy-import PEP 723 deps that tests don't need.** Scripts with `uv run --script` shebangs self-bootstrap their deps at runtime, but tests and pre-commit hooks import the module in system Python (no `uv`). Put the dep-specific import inside a builder function (e.g. `_build_app()`) called only from `if __name__ == "__main__":`. Tests import the pure-function layer without `ModuleNotFoundError`. Reference: `skills/harden-telegram/tools/telegram_debug.py`.

## Python CLI Apps

**User-facing CLIs use Typer + Rich; programmatic JSON-emitting helpers stay stdlib-only.** The dividing line: if a human will type `--help`, use Typer. If only Claude or a pipeline calls it, argparse (or nothing) is fine.

- **Typer subcommands replace manual mutual exclusion.** Batch-vs-single mode, action flags that can't combine — these are subcommands, not `parser.error()` calls. Typer enforces "exactly one subcommand" for free; argparse requires hand-written validation that rots.
- **`_build_app()` lazy-import pattern.** `import typer` goes inside a `_build_app()` function called only from `if __name__ == "__main__":`. Tests and pre-commit hooks import the pure-function layer in system Python without `ModuleNotFoundError`. See "Scripting Language Defaults → Lazy-import PEP 723 deps" above.
- **PEP 723 shebang with `typer>=0.12` dependency.** Scripts self-bootstrap via `#!/usr/bin/env -S uv run --script` — no venv, no pip, no setup. Typer is the only runtime dep; Rich comes transitively.
- **Reference implementation:** [`skills/harden-telegram/tools/telegram_debug.py`](skills/harden-telegram/tools/telegram_debug.py) — 6 subcommands, `_build_app()` pattern, `app.callback(invoke_without_command=True)` for a default mode.

## Parsing Claude Session Data

- **Subagents live at `~/.claude/projects/<proj>/<session-uuid>/subagents/agent-*.jsonl`**, NOT inside the main session JSONL. Scripts scanning session data must glob `**/subagents/*.jsonl` or undercount tokens by ~18% (measured against ~40k assistant messages).
- **One assistant message spans several lines; dedupe on `message.id`.** Claude Code writes one line per content block and repeats `message.usage` on each, so summing usage per line overcounts (about 1.4 lines per message in a measured main session). Keep one usage per `message.id`. Reference: `dev-setup/tools/cost_per_task.py`.
- **Advisor tokens are missing from the top-level usage.** With the advisor tool, `message.usage.iterations[]` holds one entry per model call, and the `advisor_message` entries carry their own `model`. Their tokens are not in the top-level `input_tokens`/`output_tokens`, so price each iteration at its own model whenever `iterations` is present.
- **Bash `tool_use.input.command` is frequently compound** (`cd ~/gits/foo && gh pr create …`, `git push && …`). Use `re.search(r"\bcmd\b", command)`, not `re.match(r"^\s*cmd", command.lstrip())` — anchored match drops ~25% of real invocations. Word boundary handles both standalone and chained forms.

## Diagnostics: Code Over Prose

**Diagnostic checks belong in scripts, not in skill/doc prose.** Skills describe WHEN to diagnose and HOW to recover; code describes WHAT to check. Paths move — code errors loudly, prose rots silently. Reference implementation: `skills/harden-telegram/tools/telegram_debug.py` (`doctor` subcommand with `ok`/`warn`/`fail`/`note` accumulators, `paths` subcommand for file-map inventory, inline log tails). **Vendor the doctor _into_ the skill** (`skills/<name>/tools/`), never into a source repo it diagnoses — source-repo coupling kills portability on any machine without that repo checked out. Parameterize runtime/source paths via env vars (e.g. `LARRY_TELEGRAM_DIR`, `TELEGRAM_SOURCE_DIR`), not constants. If you catch yourself writing "check X at path Y" prose in a skill, stop and move it to the doctor.

## Report Generators: Measure, Don't Hardcode

**Factual claims in generated output must be computed from the actual data, not hardcoded as constants.** LLM-written report code naturally reaches for narrative footnotes that _sound_ measured ("0 X observed", "no errors found") but are string literals that rot silently and can flip from true to false without anyone noticing. A TTL-bug footnote in a since-removed cost report unconditionally claimed `0 ephemeral_5m_input_tokens observed` — real data was 10.5M / $57.70. If a report asserts a number or category, derive it from the input; if you can't derive it, drop the assertion or phrase it as a question the reader must answer, not a fact. **Same rule for transform skills** (chroma-key, resize, transcript scrub, audio strip): compute a quality metric after the transform, print to stderr, exit nonzero on threshold violation under `--strict`. Visual inspection misses silent failures — the alpha channel, diff, or numeric check is the ground truth. See `skills/gen-image` for the `flood-fill + eval_alpha` pattern.

## Compiled-Tool Staleness Check

**When a user reports "I don't see the new feature" after code changes to a compiled tool, first check the installed binary's mtime, not the source.** `ls -la $(which <tool>)` or `stat` — compare against commit time. `cargo test` / `cargo build` validates fresh source but does NOT replace `~/.cargo/bin/<tool>`; use `cargo install --path . --force`. Don't open the debugger until you've confirmed the binary you're running contains the change.

## Environment Primitives: Use `rmux_helper`

**For tmux, `/proc`, or system-introspection primitives, call `rmux_helper <subcommand>` — do NOT hand-roll shell/Python equivalents.** `rmux_helper` is the Rust utility at `~/gits/settings/rust/tmux_helper/` (canonical home for environment tooling). Run `rmux_helper --help` for the current subcommand list. Highlights:

- `rmux_helper side-edit [file]` / `side-run <cmd>` — open a file in the side nvim pane, or run a command there.
- `rmux_helper parent-pid-tree` — resolve the caller's owning tmux pane by walking `/proc/<pid>/stat` ppid chain and matching ancestors against `tmux list-panes -a -F '#{pane_pid}'`. **Use this for "which pane am I in" lookups from backgrounded subprocesses.** The obvious alternative — `tmux display-message -p '#{pane_id}'` — only does the right thing when it runs _inside_ the caller's tmux client context AND `TMUX_PANE` is honored (or `-t "$TMUX_PANE"` is passed explicitly). From a long-lived backgrounded process whose `TMUX_PANE` env var has gone stale (disowned, reparented, or forked across multiple tmux clients on the same box), unscoped `display-message` falls back to the session's most-recently-active pane and can silently target the wrong one. The parent-PID walk doesn't depend on env-var hygiene at all; it derives the answer from the kernel process tree, which survives reparenting and backgrounding intact. Observed 2026-04-14: `harden-telegram` watchdog hit the wrong pane for ~45 min under exactly this scenario (two concurrent Claude sessions, backgrounded watchdog) before the correct primitive was factored out.

**When a primitive you need doesn't exist, add a new subcommand to `rmux_helper`** rather than duplicating walk/parse logic in every caller. Follow the existing `Subcommand` enum pattern in `rust/tmux_helper/src/main.rs`, add unit tests, rebuild with `cargo install --path . --force`. The cross-repo dependency (chop-conventions → `idvorkin/settings`) is explicit and accepted — the alternative is N copies of the same subtle logic drifting out of sync.

## Diagnostics: Out-of-Band Notification

**A diagnostic tool must not depend on the thing it's diagnosing.** A watchdog that notifies via the MCP bridge it's watching, a healthcheck running inside the process it's checking, backup verification using the backup system itself — all foot-guns that go silent at exactly the moment they need to scream. Notify out-of-band. Reference: `skills/harden-telegram` watchdog uses `telegram_debug.py direct-send` (POSTs straight to Telegram Bot API) for alerts, never the MCP `reply` tool, so it works even when `server.ts` is dead.

## Abstractions: Wait for N=2

**Don't generalize a pattern into templates or a framework until you have at least two concrete instances.** One-instance abstractions are copy-paste bait — they fork on day one, rot, and rediscover the same bugs on every downstream consumer. When a single instance is all you've got, write it directly and point at it as a _reference implementation_, not a template to clone. Extract at N=2 minimum.

## GitHub Actions + Claude Code SDK

Before modifying any workflow that uses `anthropics/claude-code-action@v1`, read [`dev-inner-loop/github-action-claude-code-action-gotcha.md`](dev-inner-loop/github-action-claude-code-action-gotcha.md). Critical traps: the YAML must byte-match the default branch or token exchange 401s, `show_full_output` defaults to `false` (hiding Claude's activity), fork PRs can't get OIDC tokens (use `pull_request_target`), and Node 20 forced to Node 24 on June 2, 2026.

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
- **Editing an installed skill: always use a worktree, never the symlink.** Because `~/.claude/skills/<name>` points directly into the primary `chop-conventions` checkout, editing through that path mutates whichever branch is currently checked out — silently mixing skill-fix work with any unrelated in-flight branch. Before touching any file under `~/.claude/skills/`, run `realpath` to confirm where it resolves, then create a worktree off `upstream/main` (`git -C ~/gits/chop-conventions worktree add .worktrees/<slug> -b delegated/<slug> upstream/main`) and edit there. The self-referential case (editing `delegate-to-other-repo` while using it) does NOT get a free pass.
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
