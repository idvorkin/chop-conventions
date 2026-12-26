---
name: background-usage
description: Show how much of the Claude plan is used - percent used this week, per-model week, reset time and pace - from the quota-axi CLI, in under a second. Use when asked about Claude usage, quota, plan limits or how much is left this week.
allowed-tools: Bash
---

# Usage Check

Run the script next to this file, inline. No subagent and no throwaway Claude session:

```bash
TZ=America/Los_Angeles ~/.claude/skills/background-usage/usage.sh
```

```
week: 89% used, resets Sat Dec 26, 12:00 PM PST (83% of the window gone)
  at this pace it runs out Sat Dec 26, 12:48 AM PST
Fable week: 0% used, resets Sat Dec 26, 12:00 PM PST (83% of the window gone)
read Fri Dec 25, 7:33 AM PST
```

Set `TZ` to the reader's time zone. Then tell the user, in a sentence or two: percent **used** this week, when it resets, and whether it runs out before that.

- **`STALE`** means the vendor refused the read and these are the last known numbers. Say how old they are. Don't retry in a loop: the refusal is a rate limit, and it clears in a few minutes.
- **A reading is reused for 10 minutes.** `USAGE_MAX_AGE=1m` asks for a newer one.
- **`quota-axi is not installed`**: `npm i -g quota-axi`. It reads the login Claude Code already has.
- **Other providers** (Codex, Grok, Cursor and more): plain `quota-axi`.
- **Never paste `quota-axi --full` output.** It lists account emails; the script leaves them out.
