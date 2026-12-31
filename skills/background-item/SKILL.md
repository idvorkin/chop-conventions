---
name: background-item
description: Install, show or remove a macOS background item (a launch agent) under its own small signed app, so that macOS names it for what it is instead of uv, python, sh or a script's file name. Use when adding or changing a launch agent, or when a "can run in the background" notice or Login Items shows a name nobody recognizes.
allowed-tools: Bash, Read
---

# Background item

macOS names a background item after the first program in its plist, so a job that starts `uv` shows as uv. This gives the
job an app of its own, such as Cockpit Mate.app, whose program starts the real command.

```bash
~/.claude/skills/background-item/background_item.py install --name "Cockpit Mate" job.plist
~/.claude/skills/background-item/background_item.py status                       # every item it made, or name labels
~/.claude/skills/background-item/background_item.py uninstall com.example.mate   # stops it, removes plist and app
```

`job.plist` is an ordinary launch agent plist: `Label`, the real command in `ProgramArguments` (uv and scripts are fine
there), and any other launchd keys. `-` reads it from standard input. A Python installer can import `background_item` and
call `install(name, job)`; `skills/call-larry/infinitary_call_receiver.py` does.

`install` loads the item at once and restarts one that is already there. macOS may post a notice, so ask first unless the
user already said yes.

## What it does

1. Builds `~/Applications/Background items/<name>.app` and signs it with this Mac's Apple Development signature. The
   bundle id is the item's label. It builds again only when the launcher, the name or the label changes.
2. Puts the app's program first in the plist and names the app in `AssociatedBundleIdentifiers`. macOS needs both: without
   the second it shows the signer's name, and it ignores the second when the program and the app are not signed by one team.
3. Writes the plist to `~/Library/LaunchAgents` and loads it. A new name replaces the old app.

It refuses uv, python, node, sh, bash, zsh and env as names, and a name another item has.

## Good to know

- **No new item has been loaded this way yet.** The way is Apple's documented one, and macOS already names an app of ours by
  it. Look at the first notice before moving more items over.
- It needs Xcode's command line tools and an Apple Development signature. On a Mac without the signature, copy the
  finished app there first: `install` uses it as it is while the launcher, name and label match.
- The program hands over with `exec`, so the process, its restarts and its signals stay the real command's. A macOS
  permission question can therefore still say uv or python.
- It is for launch agents only. Never use it for a job with administrator rights: the app is in a folder the user can write.
- `status` can't ask macOS which name it shows. It checks what decides the name, and exits 1 when something is wrong.
