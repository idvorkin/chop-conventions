# Pull Request Workflow

> **Note:** This workflow applies to **Human-Supervised Mode** (primary repos like `idvorkin/*`).
> For AI-tools repos (`idvorkin-ai-tools/*`), see [repo-modes.md](./repo-modes.md) for different guardrails.

## Core Principles

- **Never make changes directly on the main branch** (in human-supervised repos)
- Ask the user only when the request isn't clear
- Use the `gh` CLI for all GitHub operations
- Include a test plan in every PR

## Workflow Steps

### 1. Create Feature Branch

An issue is optional; start once the request is clear:

```bash
# Create and switch to a new branch
git checkout -b feature/brief-description

# Or if you prefer separate commands
git branch feature/brief-description
git checkout feature/brief-description

# If there is an issue, say on it that you're working on it
gh issue comment NUMBER --body "Working on this in branch feature/brief-description"
```

### 2. Development Process

- Make changes following clean-code.md guidelines
- Commit frequently following clean-commits.md guidelines
- Run tests after each significant change
- Keep commits atomic and logical

### 3. Create Pull Request

When ready to create the PR:

```bash
# Push branch to remote
git push -u origin feature/brief-description

# Create the PR. Shape the body per the details-summary rule in
# claude-md/global.md: a short human summary on top, this template inside the fold.
gh pr create --title "Brief description" --body "$(cat <<'EOF'
## Summary
[1-3 bullet points summarizing the changes]

## Related Issue
[Fixes #NUMBER, or leave this section out if there is no issue]

## Changes Made
- Specific change 1
- Specific change 2
- ...

## How to Test
[Steps to run, and what they should show]

## Checklist
- [ ] Tests pass
- [ ] Code follows project conventions
- [ ] Documentation updated (if applicable)
EOF
)"
```

### 4. PR Review Process

During code review:

1. **Check PR comments regularly**

   ```bash
   gh pr view --comments
   ```

2. **After fixing review comments**

   - Respond to the comment explaining what was changed

   ```bash
   gh pr comment --body "Fixed: [explanation of change]"
   ```

3. **Always verify tests pass**

   ```bash
   # Run tests before pushing fixes
   just test  # or appropriate test command

   # Check CI status
   gh pr checks
   ```

### 4a. When an agent merges its own PR

The "Merging a pull request" line in [guardrails.md](./guardrails.md) says when a merge needs Igor's yes first. When the
agent merges without a human review:

1. **Check that CI exists.** Run `ls .github/workflows` and confirm there are workflows. CodeRabbit reports "pass" even when its
   review was rate-limited or skipped, and Copilot can say "unable to review" on quota, so a green or quiet
   check can mean nothing was checked. With no CI, run the local tests on the final tip and say so in the merge note.
2. **Run one independent review agent** on the branch diff, unless the no-mistakes pipeline has reviewed it. Brief it on what must not regress (behaviour on
   the old platform, threading, privacy rules, scripts), and ask for file:line, input → wrong outcome, and
   whether each finding is verified or only suspected. On 2026-10-07 one review pass found three real bugs
   after every test had passed.
3. Fix the findings, review your own fixes, then merge. For stacks, follow the stacked-PR rule in
   `claude-md/global.md`.

### 4b. Closing issues

Close with the evidence. The closing comment names the fixing commit or PR, the level it was verified at (unit, integration, or on
the real target; for iOS see `ios-test-ladder.md`), and the log line or number that proves it. Put `Fixes #N` in a commit only when that
verification has already run. Close the issue when its fix is on main, with a note of anything still to try on a
device. An issue with no evidence at all stays open.

### 5. Keeping PR Updated

- Keep the PR branch up to date with main

  ```bash
  git checkout main
  git pull origin main
  git checkout feature/brief-description
  git merge main  # or rebase if preferred
  ```

- Update PR description if scope changes
  ```bash
  gh pr edit --body "Updated description"
  ```

## Important Reminders

- **Include "How to Test" section** in every PR
- **Use `gh` commands** for all GitHub interactions
- **Check test output** before and after making changes
- **Never merge without passing tests**, a yes where the merge line in [guardrails.md](./guardrails.md) asks for one, and
  either an approved human review or the self-merge checklist in 4a

## Quick Reference

```bash
# Common gh commands for PR workflow
gh pr create                # Create PR
gh pr view                  # View current PR
gh pr checks                # Check CI status
gh pr comment               # Add comment to PR
gh pr review                # Start a review
gh pr merge                 # Merge PR (as guardrails.md says)
```
