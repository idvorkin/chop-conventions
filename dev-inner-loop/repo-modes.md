# Repository Mode Guardrails

Claude Code operates differently depending on which repository it's running in. This document defines two modes and their respective guardrails.

## Two Modes of Operation

### 1. AI-Tools Mode (Autonomous Agents)

**Applies to:** Repositories in the `idvorkin-ai-tools` organization (forks for agent work)

**Characteristics:**

- Agents work autonomously with minimal human intervention
- Multiple agents may work in parallel on different branches
- Speed and throughput are prioritized

**Guardrails:**

- ✅ Merge PRs as the merge line in `guardrails.md` says
- 🚫 NEVER push directly to main
- ✅ Can make architectural decisions within established patterns
- ⚠️ Must run tests if merge had conflicts
- ⚠️ Must revert quickly if main is broken

### 2. Human-Supervised Mode (Primary Repos)

**Applies to:** Primary repositories owned by humans (e.g., `idvorkin/*`, `night-work/*`)

**Characteristics:**

- Human explicitly runs Claude Code
- Changes go through a pull request; `guardrails.md` says which merges wait for a yes
- Quality and correctness are prioritized over speed

**Guardrails:**

- 🚫 NEVER push directly to main
- 🚫 Merge PRs only as the merge line in `guardrails.md` says
- 🚫 NEVER force push without explicit "yes" from user
- ✅ Always use feature branches
- ✅ Always create PRs for review
- ✅ Wait for human approval where `guardrails.md` asks for it

## Detecting Repository Mode

Check the git remote URL to determine mode:

```bash
# Get the remote URL
remote_url=$(git remote get-url origin 2>/dev/null || echo "")

# Check if it's an AI-tools repo
if [[ "$remote_url" == *"idvorkin-ai-tools"* ]]; then
    # AI-Tools Mode - more permissive
    MODE="ai-tools"
else
    # Human-Supervised Mode - more restrictive
    MODE="human-supervised"
fi
```

## Pre-Push Hook

Use this hook to block direct pushes to main, in both modes:

```bash
#!/bin/bash
# Block direct pushes to main

protected_branch="main"

while read local_ref local_sha remote_ref remote_sha; do
    if [[ "$remote_ref" == "refs/heads/$protected_branch" ]]; then
        echo ""
        echo "🚫 Direct push to '$protected_branch' is blocked!"
        echo ""
        echo "   Instead:"
        echo "   1. Create a feature branch: git checkout -b fix/my-change"
        echo "   2. Push the branch: git push -u origin fix/my-change"
        echo "   3. Create a PR: gh pr create"
        echo ""
        exit 1
    fi
done

exit 0
```

## Actions Requiring Explicit "YES" (Human-Supervised Mode)

In human-supervised repositories, these actions require the user to type "YES" (uppercase):

| Action                               | Why                                      |
| ------------------------------------ | ---------------------------------------- |
| Force pushing                        | Can destroy history and lose work        |
| Deleting branches with unmerged work | Prevents accidental work loss            |
| Major refactoring                    | Architectural decisions need human input |

**Note:** For these actions, phrases like "go ahead" or "do it" are NOT sufficient. The user must explicitly type "YES". Merges follow `guardrails.md`, where any plain yes counts.

## Actions Allowed Without Approval (AI-Tools Mode)

In AI-tools repositories, agents can:

| Action                         | Condition           |
| ------------------------------ | ------------------- |
| Merge to main                  | After tests pass    |
| Create/delete feature branches | As needed for work  |
| Revert broken commits          | To quickly fix main |

## Syncing Between Modes

When changes need to flow from AI-tools repo to human-supervised repo:

```bash
# From AI-tools repo, create PR to human repo
gh pr create --repo idvorkin/repo-name --head idvorkin-ai-tools:main --base main

# Merge it as the merge line in guardrails.md says
```

## Quick Reference

```
┌─────────────────────────────────────────────────────────────┐
│                    REPOSITORY MODE                          │
├─────────────────────────────────────────────────────────────┤
│  idvorkin-ai-tools/*     │  idvorkin/* (or other human)    │
│  ─────────────────────   │  ────────────────────────────   │
│  AI-Tools Mode           │  Human-Supervised Mode          │
│  • Agents work freely    │  • Human runs Claude Code       │
│  • PRs required for main │  • PRs required for main        │
│  • Speed prioritized     │  • Quality prioritized          │
│  • Self-healing (revert) │  • Merges: see guardrails.md    │
└─────────────────────────────────────────────────────────────┘
```
