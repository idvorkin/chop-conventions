# Beads: Issue Tracking for AI Agents

> A lightweight, local-first issue tracker designed for AI-assisted development workflows

## Why Beads?

Traditional issue trackers (GitHub Issues, Jira) weren't designed for AI agents. Beads provides:

- **Dependency tracking** with 4 types: `blocks`, `related`, `parent-child`, `discovered-from`
- **Ready work detection** - instantly find unblocked tasks with `bd ready`
- **Sync through git remotes** - issues live in a local Dolt database and push to `refs/dolt/data` on your git remote
- **Agent-friendly** - `--json` output for programmatic access
- **Offline-first** - all queries run locally, sync when online

## Installation

```bash
brew install beads
```

## Quick Start

```bash
# Initialize in your project
bd init --prefix myproject

# Create issues
bd create --title="Implement feature X" --type=feature
bd create --title="Fix bug Y" --type=bug

# Add dependencies
bd dep add myproject-2 myproject-1  # myproject-2 blocked by myproject-1

# Find ready work
bd ready

# Claim and work
bd update myproject-1 --claim
# ... do the work ...
bd close myproject-1 --reason "Implemented in commit abc123"

# Pull and push issues through the Dolt remote
bd sync
```

**Before the first `bd sync` or `bd dolt push` in a public repo:** with no Dolt remote configured, both can
adopt the git `origin`, which makes the issues public. `bd dolt remote list` shows where they go, and
`BD_NO_REMOTE_ADOPT=1` turns the adoption off.

## Best Practices

### 1. Use All Four Dependency Types

| Type              | Use When                                | Example                                |
| ----------------- | --------------------------------------- | -------------------------------------- |
| `blocks`          | Work cannot start until blocker is done | "Tests blocked by feature impl"        |
| `related`         | Issues share context but don't block    | "Similar bug in another module"        |
| `parent-child`    | Epic/subtask hierarchy                  | "Auth epic → login task"               |
| `discovered-from` | Found during other work                 | "Bug found while implementing feature" |

**The `discovered-from` type is critical for agent workflows** - it maintains audit trails when agents discover new work during implementation:

```bash
# Working on swing-48b, found a bug
bd create --title="Found memory leak in cache"
bd dep add swing-new swing-48b --type discovered-from
```

### 2. Claim Work with Assignees

Prevent duplicate work in multi-agent setups:

```bash
# Claim work: sets you as assignee and the status to in_progress in one step
bd update myproject-1 --claim

# Find only your work
bd ready --assignee agent-name
bd list --assignee agent-name --status in_progress
```

### 3. Session Start Protocol

```bash
# 1. Check for work
bd ready

# 2. Review specific issue
bd show myproject-1

# 3. Claim it
bd update myproject-1 --claim

# 4. Check blocked issues (might be unblocked now)
bd blocked
```

### 4. Session End Protocol

**Never skip this - work isn't done until pushed:**

```bash
# 1. Check what changed
git status

# 2. Stage code changes
git add <files>

# 3. Commit and push code
git commit -m "feat: implement feature X"
git push

# 4. Sync issues
bd sync
```

### 5. Install Git Hooks

With prek already installed, add the bd hooks next to it (see [githooks.md](./githooks.md)):

```bash
prek install
bd hooks install
```

Do NOT use `core.hooksPath` — it conflicts with prek.

### 6. Trim Closed Issues

```bash
bd prune --older-than 90d           # preview: issues closed more than 90 days ago
bd prune --older-than 90d --force   # delete them for good
```

`bd compact` squashes old Dolt commits; it does not remove issues.

### 7. Hierarchical IDs for Epics

Use dot notation for epic subtasks:

```bash
# Create epic
bd create --title="Auth System" --type=epic
# Creates: myproject-a3f

# Create subtasks: numbered myproject-a3f.1, .2, .3
bd create --title="Design login UI" --parent=myproject-a3f
bd create --title="Implement OAuth" --parent=myproject-a3f
bd create --title="Add tests" --parent=myproject-a3f
```

## CLAUDE.md Integration

Add this to your project's CLAUDE.md:

```markdown
## Task Tracking (Beads)

This project uses [beads](https://github.com/gastownhall/beads) for issue tracking.

**Core workflow:**

1. `bd ready` - Find unblocked work
2. `bd update ID --claim` - Claim task
3. Do the work
4. `bd close ID --reason "why"` - Complete task
5. `bd sync` - Pull and push issues

**When discovering new work:**
\`\`\`bash
bd create --title="Found issue X"
bd dep add NEW-ID PARENT-ID --type discovered-from
\`\`\`

**Session end checklist:**

- [ ] `git status` - check changes
- [ ] `git add <files>` - stage code
- [ ] `git commit` - commit code
- [ ] `git push` - push to remote
- [ ] `bd sync` - sync issues
```

## Common Commands Reference

```bash
# Finding work
bd ready                    # Unblocked tasks
bd list --status=open       # All open issues
bd list --status=in_progress # Active work
bd blocked                  # See what's stuck

# Creating & updating
bd create --title="..." --type=task|bug|feature|epic|chore
bd update ID --claim
bd update ID --assignee=name
bd close ID --reason="explanation"
bd close ID1 ID2 ID3       # Close multiple at once

# Dependencies
bd dep add ISSUE DEPENDS_ON                    # Default: blocks
bd dep add ISSUE DEPENDS_ON --type=related
bd dep add ISSUE DEPENDS_ON --type=parent-child
bd dep add ISSUE DEPENDS_ON --type=discovered-from

# Inspection
bd show ID                  # Full issue details
bd stats                    # Project health metrics

# Sync
bd sync                     # Pull, check for conflicts, push
bd dolt remote list         # Where issues sync to
```

## Troubleshooting

**Issues not syncing**

- Run `bd sync` manually; exit code 2 means a conflict to resolve by hand
- Check `bd dolt remote list` and `bd doctor`

**Stale `in_progress` issues**

- Review with `bd list --status=in_progress`
- Close completed ones: `bd close ID --reason="done"`

## Claude Code Integration

### Status Line Configuration

Show current branch, in-progress issue ID, and truncated title in Claude Code's status line.

Add to `~/.claude/settings.json`:

```json
{
  "statusLine": {
    "type": "command",
    "command": "input=$(cat); cwd=$(echo \"$input\" | jq -r '.workspace.current_dir'); cwd_short=$(echo \"$cwd\" | sed \"s|^$HOME|~|\"); branch=\"\"; bd_issue=\"\"; if [ -d \"$cwd/.git\" ]; then branch=$(cd \"$cwd\" && git branch --show-current 2>/dev/null); fi; if command -v bd >/dev/null 2>&1 && [ -d \"$cwd/.beads\" ]; then bd_line=$(cd \"$cwd\" && bd list --status=in_progress 2>/dev/null | head -1); if [ -n \"$bd_line\" ]; then bd_id=$(echo \"$bd_line\" | awk '{print $1}'); bd_title=$(echo \"$bd_line\" | sed 's/.*- //' | cut -c1-30); bd_issue=\" [${bd_id}: ${bd_title}]\"; fi; fi; printf '\\033[01;32m%s@%s\\033[00m:\\033[01;34m%s\\033[00m \\033[33m(%s)\\033[00m%s' \"$(whoami)\" \"$(hostname -s)\" \"$cwd_short\" \"$branch\" \"$bd_issue\""
  }
}
```

**Requires:** `jq` installed, `bd` in PATH, project has `.beads/` directory.

### Session Hooks

Auto-prime beads context on session start and before compaction:

```json
{
  "hooks": {
    "PreCompact": [
      {
        "matcher": "",
        "hooks": [{ "type": "command", "command": "bd prime" }]
      }
    ],
    "SessionStart": [
      {
        "matcher": "",
        "hooks": [{ "type": "command", "command": "bd prime" }]
      }
    ]
  }
}
```

## Resources

- [GitHub: gastownhall/beads](https://github.com/gastownhall/beads)
- [Beads FAQ](https://github.com/gastownhall/beads/blob/main/docs/FAQ.md)
- [Steve Yegge's Beads for Blobfish](https://steve-yegge.medium.com/beads-for-blobfish-80c7a2977ffa)
