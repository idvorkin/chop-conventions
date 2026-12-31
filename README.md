# Chop Conventions

> Development conventions, best practices, and standardized workflows for productive AI-assisted coding

## Intro

This repository contains codified development practices, conventions, and setup guidelines designed to maximize productivity when working with AI coding assistants. **These conventions are designed to be pulled into many projects**—copy, symlink, or reference them as needed.

The magic of "vibe coding" lies in AI's ability to infer intent from minimal input, but that magic becomes fragile without proper specifications and verification processes.

This collection of conventions serves as the **specifications layer** that makes AI-assisted development consistent, reliable, and scalable across projects. Use this repo as a central source of truth, pulling in the conventions you need for each project.

## Why These Conventions Matter

As explained in [Vibe Coding: Best Practices for Flow, Fun, and Results](https://idvork.in/vibe), successful AI-assisted development requires:

- **Specifications**: Clear constraints and guidelines for business logic, architecture, code style, and environment setup
- **Verification**: Robust testing and validation processes

Without these foundations, AI coding can lead to inconsistent results and frustrating debugging sessions. These conventions provide the scaffolding needed to harness AI's power effectively.

## Getting Started

Paste this into Cursor.

Read the directions in https://github.com/idvorkin/chop-conventions/tree/main/dev-setup and then apply it

## What's Included

### 🛠 Development Environment

- Comprehensive `.gitignore` configurations covering 10+ programming languages
- Editor and IDE setup guidelines (VSCode, IntelliJ, Vim, etc.)
- Platform-specific configurations (macOS, Windows, Linux)
- Security best practices for credentials and sensitive files

### 📋 Code Standards

- Language-specific best practices
- Clean code guidelines
- Architecture decision frameworks
- Testing and verification strategies

### 🔧 Tooling & Automation

- Build tool configurations
- CI/CD pipeline templates
- Pre-commit hooks and automated checks
- Development workflow optimization
- **[Beads](./dev-setup/beads.md)** - Git-backed issue tracking for AI agents
- **[External Tools](./dev-setup/external-tools.md)** - Binaries, npm packages and third-party agent skills this setup depends on, plus a doctor that checks them

## Philosophy

These conventions embody the principle that **constraints enable creativity**. By establishing clear guidelines upfront, you free AI (and human developers) to focus on solving problems rather than making endless micro-decisions about formatting, structure, and tooling.

The goal is to create a feedback loop where:

1. **Specifications** guide AI output toward desired outcomes
2. **Verification** catches issues early and validates results
3. **Iteration** refines both specs and verification based on learnings

## Skills

Reusable Claude Code skills live in `skills/`. Each skill is a directory with a `SKILL.md` file.

### Installing Skills

Skills are installed by symlinking into Claude Code's skill directories:

```bash
# Machine-level (available in ALL projects):
ln -s /path/to/chop-conventions/skills/<skill-name> ~/.claude/skills/<skill-name>

# Project-level (available in one project):
ln -s /path/to/chop-conventions/skills/<skill-name> <project>/.claude/skills/<skill-name>
```

Machine-level skills go in `~/.claude/skills/` and are available everywhere. Project-level skills go in `<project>/.claude/skills/` and are scoped to that repo.

### Available Skills

| Skill                    | Scope   | Description                                                                                                          |
| ------------------------ | ------- | -------------------------------------------------------------------------------------------------------------------- |
| `ammon`                  | machine | Look up the current time in Denmark for Ammon                                                                        |
| `approval-check`         | machine | Ask Jev whether a draft ask needs the owner's approval at all, by their standing rules and words                     |
| `architect-review`       | machine | Iterative architect review passes on design specs, tracking convergence                                              |
| `background-item`        | machine | Install, show or remove a macOS background item under its own small signed app, so macOS shows its real name         |
| `background-usage`       | machine | Show Claude plan usage (week, per model, pace) via quota-axi                                                         |
| `build-bd-static`        | machine | Build a static `bd` fallback when Homebrew is unavailable or not portable enough                                     |
| `bulk`                   | machine | Bulk-parallel CLIs — fan out N `gh`/`bd`/`up-to-date`/file calls in one command                                      |
| `cartoonist`             | machine | Wake Gutter, the cartoonist seat, for raccoon art on the blog                                                        |
| `clock`                  | machine | Schedule recurring session tasks (time checks, reminders)                                                            |
| `code-audit`             | machine | Read-only audit: hidden state machines, test ladder, property tests, humble objects                                  |
| `cost-per-task`          | machine | Median API-equivalent $ per task (bead) from transcripts; 7-day sliding trend                                        |
| `delegate-to-other-repo` | machine | Delegate cross-repo work to a subagent with an isolated context; ends with a PR                                      |
| `docs`                   | machine | Fetch fresh library/framework docs via Context7 (`ctx7`)                                                             |
| `explainers`             | machine | Make an explainer page or a whole field map: pick the kind, design it, check it, cut it                              |
| `gen-image`              | machine | Generate illustrations via OpenRouter (Muse Image default, GPT Image opt-in) + per-panel comic recipe                |
| `gen-stt`                | machine | Transcribe audio locally via Parakeet TDT ONNX (single or batch)                                                     |
| `gen-tts`                | machine | Synthesize speech via Gemini Flash TTS with voice and style presets                                                  |
| `gist-image`             | machine | Host images on GitHub gists for PRs/issues                                                                           |
| `herdr`                  | machine | Drive herdr workspaces/agents headlessly; keep claude/codex integrations healthy                                     |
| `image-explore`          | machine | Brainstorm and compare visual directions                                                                             |
| `image-read`             | machine | Describe inbound images via a Haiku subagent, keeping pixel payload out of context                                   |
| `ios-codev`              | machine | One head session per iOS repo plus builder Macs and a Linux VM: roles, dispatch, merges, joining                     |
| `call-larry`             | machine | Get ready for a voice call: mic, a second listener, screen, Larry told on a new thread                               |
| `larry-voice`            | machine | Speak text in Larry's voice via ElevenLabs → a Telegram voice note (opus/ogg)                                        |
| `learn-from-session`     | machine | Extract durable lessons from a session into the right CLAUDE.md files                                                |
| `machine-doctor`         | machine | Diagnose system health, kill rogue processes                                                                         |
| `muse-herdr`             | machine | Drive Muse in a Herdr pane as a sub-agent (brief file, worktree, approval watcher); headless `muse exec` for grading |
| `outline-editor`         | machine | Drag-and-drop outline page for restructuring posts/docs (contents tree + cards, sends the arrangement back)          |
| `pr-hygiene`             | machine | Surface open PRs with unaddressed review feedback (filters CodeRabbit/CI noise)                                      |
| `showboat`               | machine | Create executable demo documents with screenshots                                                                    |
| `ui-design`              | machine | Shared UI rules as numbers for web and iOS, plus a phone-width page checker                                          |
| `up-to-date`             | machine | Sync git repo with upstream                                                                                          |
| `walk-the-store`         | machine | Test every implemented story in `docs/stories` (nightly or on demand): per-story green/red/untestable, diff, beads   |
| `yolo`                   | machine | What `--dangerously-skip-permissions` does and does not bypass                                                       |

### Skill Usage

`just skill-usage` counts how often each skill here was invoked (Skill tool calls and typed slash commands), from this machine's Claude Code transcripts in `~/.claude/projects`. Claude Code prunes transcripts (`cleanupPeriodDays`, 30 days by default), so the report prints the window it covers. Add `--json` for machine-readable output.

## Usage

1. **Start with Setup**: Follow the [dev-setup guides](./dev-setup/) to establish your foundation
2. **Customize for Your Project**: Adapt the conventions to your specific needs
3. **Iterate and Improve**: Update conventions based on what you learn
4. **Share Across Projects**: Reuse successful patterns in new codebases

## Learn More

- 📖 **[Vibe Coding Practices](https://idvork.in/vibe)** - Deep dive into AI-assisted development philosophy
- 🛠 **[Dev Setup Guide](./dev-setup/)** - Practical implementation instructions
- 💡 **[Contributing](./CONTRIBUTING.md)** - How to improve these conventions _(coming soon)_

## Referenced Repositories

External repos we pull conventions from. Periodically check for updates.

| Repository                                                                                                    | What We Use              | Last Reviewed          |
| ------------------------------------------------------------------------------------------------------------- | ------------------------ | ---------------------- |
| [misc_coding_agent_tips_and_scripts](https://github.com/Dicklesworthstone/misc_coding_agent_tips_and_scripts) | Safety hooks, beads tips | 2025-12-21 @ `02e68d8` |

---

_Part of [idvork.in](https://idvork.in)'s ecosystem for thoughtful technology practices._
