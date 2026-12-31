# mac CLAUDE.md fragment — macOS laptops

Rules here apply only on macOS. Paths, shells, and toolchain defaults that
encode Apple-specific facts live here.

Loaded via `@~/.claude/claude-md/machine.md`, where the symlink points at
this file when `classify_machine` returns `"mac"`.

## The unified log: call it as `/usr/bin/log`

In zsh, `log` is a shell builtin. `log show …` runs the builtin and prints nothing, which looks like "nothing was logged". Always write `/usr/bin/log show`. The unified log keeps routine info only about a day and errors a few days, so capture it within the hour of the event.

## Destructive commands: confirm before running

**Never run destructive commands without confirmation** — `rm -rf`, `git reset --hard`, `DROP TABLE`, force-push, etc. Show the command and ask before running.

## iOS device builds: sign with the key, through BugKit's guard

**Run every `xcodebuild … -allowProvisioningUpdates` through BugKit's `scripts/signing-guard.sh`, and never wrap it in `xcode-signing.lock` yourself.** Builds signed with the App Store Connect key may sign side by side. The guard takes the Mac-wide signing lock itself, and only for a build without the key or one that must sign alone. Set `BUGKIT_SIGN_ALONE=1` for a build that adds a device or a capability.

**This needs a guard whose `scripts/VERSION` is 3 or later; some apps still pin an older BugKit.** With an older one, keep `~/tmp/agent/locks/xcode-signing.lock` around the build, once: many recipes already take it. An older guard also ignores `BUGKIT_SIGN_ALONE`: before a build that adds a device or a capability, check that nothing else is signing: `pgrep -fl '^[^ ]*xcodebuild .*-allowProvisioningUpdates'`.

A build without the key uses Xcode's Apple ID. On a locked Mac it can empty Xcode's account list, and only Igor can sign back in (Xcode → Settings → Accounts). With no account, such builds still sign from cached profiles unless they need a new device or a new capability. After a sign-in, run the build that needs the portal first and alone, with the Mac unlocked. Don't trust the `defaults` account key. Details: `~/gits/chop-conventions/deployment/ios-device-signing.md`. What a locked Mac, iPhone or iPad can still do: `~/gits/chop-conventions/skills/ios-codev/locked-mac.md`.
