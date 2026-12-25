---
name: call-larry
description: 'Get ready for a voice call: switch to the external mic if one is connected, check Larry can be reached, and open a new Larry thread for the call. Use when the user says "call Larry", "start a call" or "get ready for a call".'
allowed-tools: Bash
---

# Call Larry

Run this skill's script (it needs the `larry` command; `mic`, from the settings repo, is Mac-only):

```bash
~/.claude/skills/call-larry/call_larry.py
```

It prints `mic`, `larry`, `thread` and `ready`. Then:

- **Ready:** say which mic is in use and that Larry knows, in one sentence, and ask the user to type `/voice call`.
  A skill can't start the call itself.
- **Not ready:** say what failed in plain words. A call still works without Larry; let the user choose.
- **`mic_ok` is false:** name the mic problem, but go on.

During the call:

- Send Larry the call's requests on `thread` (`larry post --thread <thread>`), and read its answers there
  (`larry replies --thread <thread>`). Never reuse an earlier call's thread.
- Keep spoken answers to a sentence or two, and do long work in the background.

When the call ends, post one short message on the thread: what was decided, what is still running, and what is
waiting on the user.
