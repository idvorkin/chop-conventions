# iOS device builds: signing when Xcode loses its account

How agents build, sign and install on Igor's iPhone and iPad from the command line, and what to do when
Xcode's Apple ID session is gone. Collected 2026-10-07 from the exercise-analyzer, context-grabber,
magic-monitor-native and voice-keyboard sessions, which hit (or dodged) this several times that month.

## The recipe every repo uses

Projects come from XcodeGen (`project.yml` with `DEVELOPMENT_TEAM: 45P6D3439T`, `CODE_SIGN_STYLE: Automatic`).
No fastlane, no manual profiles. The credential is an App Store Connect Team key, which BugKit's guard adds, or else the
Apple ID session the Xcode GUI holds. For the key, see
["Signing without Xcode's Apple ID"](../skills/ios-codev/SKILL.md#signing-without-xcodes-apple-id-an-app-store-connect-key)
in the `ios-codev` skill.

```sh
xcodegen generate   # after any project.yml change, or the build silently uses the old project
"$BUG_KIT/scripts/signing-guard.sh" \
  xcodebuild -project App.xcodeproj -scheme App -derivedDataPath Build/ \
  -destination "platform=iOS,id=<udid>" \
  -allowProvisioningUpdates -allowProvisioningDeviceRegistration build
xcrun devicectl device install app --device <udid> Build/Build/Products/Debug-iphoneos/App.app
xcrun devicectl device process launch --device <udid> <bundle-id>
```

- The locks around these steps: ["Which lock a signing build takes"](#which-lock-a-signing-build-takes).
- Run the signing build outside the Claude Code sandbox (`dangerouslyDisableSandbox: true`).
- `devicectl` needs no account. A launch error "device was not, or could not be, unlocked" (10002) means a
  locked device; the install already succeeded.

## Which builds need the account

**No account needed:** the cached profiles in `~/Library/Developer/Xcode/UserData/Provisioning Profiles/`
already cover the device and every entitlement. `-allowProvisioningUpdates` is then a no-op. The wildcard
"iOS Team Provisioning Profile: \*" even covers a brand-new bundle id with no special capabilities.

**Account needed:** anything that changes the developer portal:

- a device not yet in the profile (the first iPad build), or
- a new capability or entitlement (App Groups, iCloud, HealthKit).

Without the account these fail with:

```
error: No Accounts: Add a new account in Accounts settings.
error: Provisioning profile "iOS Team Provisioning Profile: <id>" doesn't include the <X> capability.
```

## Checking whether the account is there

- **Don't trust** `defaults read com.apple.dt.Xcode DVTDeveloperAccountManagerAppleIDLists`. It has been
  populated while builds failed with No Accounts, and empty while builds signed and registered devices. On 2026-10-09 it was empty, an agent told Igor he had
  to sign in, and the next `-allowProvisioningUpdates` build added the iCloud capability and succeeded.
- **Don't** go looking in the keychain. There is no Xcode token item to find, and the permission classifier
  refuses `security` lookups anyway.
- **The only reliable check** is a build that needs the portal, with its output grepped for `No Accounts`.

## Fixing it

A build that carries the key needs no sign-in. For one that must use the account, there is no CLI sign-in. Ask Igor
to sign in at **Xcode → Settings → Accounts**, then right away run the
build that needs the portal, **first and alone**, with the Mac unlocked: `BUGKIT_SIGN_ALONE=1`, and `BUGKIT_ASC_KEY=0`
so the guard uses the account, not the key. It registers the device and adds the capability, and
Xcode caches the new profile. From then on, builds that need no new portal changes keep working even if the
account drops again.

Don't strip entitlements out of `project.yml` to get a build through. It has been done (App Groups,
restored with `git checkout`), but the app ships without the capability (the widget showed only its
placeholder), and the iPad still fails because it isn't in any cached profile.

## What drops the account: Apple ID builds on a locked Mac

A build that uses Xcode's Apple ID while the screen is locked can't read the account from the keychain, and Xcode
then drops it. BugKit traced the losses of 2026-10-11 and 12 to this
([bug-kit #53](https://github.com/idvorkin/bug-kit/issues/53)); one of those builds ran alone.

An earlier loss, on 2026-10-07, was blamed on two signing builds running together, and one lock for all signing
builds followed. Those two builds did not overlap: the first ended at 06:40, the second started at 06:40:37 and
failed with No Accounts. That loss was never traced.

A build that carries the App Store Connect key doesn't use the Apple ID. On 2026-12-30 two apps signed with the key at
the same moment, four times out of four, with nothing broken.

## Which lock a signing build takes

**Builds signed with the key may run side by side. BugKit's guard takes the Mac-wide lock itself, and only when a
build needs it.** Run every signing build through the guard, and install only after it succeeds. `$BUG_KIT` is the
BugKit checkout the app uses, usually its pinned one:

```sh
"$BUG_KIT/scripts/signing-guard.sh" \
  xcodebuild … -allowProvisioningUpdates -allowProvisioningDeviceRegistration build
```

| Build                          | What it waits for                                                                     |
| ------------------------------ | ------------------------------------------------------------------------------------- |
| carries the key                | only a build that must sign alone                                                     |
| no key (uses Xcode's Apple ID) | `~/tmp/agent/locks/xcode-signing.lock`, which the guard takes, and an unlocked screen |
| adds a device or a capability  | every other signing build: set `BUGKIT_SIGN_ALONE=1`                                  |

- **The guard adds the key itself** when the Mac has one in `~/.config/bug-kit/asc-key.local`. A missing or unreadable
  key file makes it a build without the key.
- **Never wrap a build in `xcode-signing.lock`.** It holds back every build without the key, and waits for them.
- **This needs a guard whose `scripts/VERSION` is 3 or later.** Some apps still pin an older BugKit, whose guard takes
  no lock. There, keep the lock around the build until the pin moves, or a build without the key runs unprotected:

  ```sh
  lockf -k -t 3600 ~/tmp/agent/locks/xcode-signing.lock "$BUG_KIT/scripts/signing-guard.sh" xcodebuild …
  ```

  Take it once: a recipe that already takes it must not be wrapped again, or it waits for itself.

  An older guard also ignores `BUGKIT_SIGN_ALONE`. Before a build that adds a device or a capability, check that
  nothing else is signing (anchor the pattern: a bare `pgrep -f xcodebuild` also matches other agents' shells):

  ```sh
  pgrep -fl '^[^ ]*xcodebuild .*-allowProvisioningUpdates'
  ```

- **An install recipe (`just device`) holds two locks of its own:** `~/tmp/agent/locks/install-<bundle-id>.lock` from
  project generation to launch, so an older build never lands last, and `~/tmp/agent/locks/device-<udid>.lock` while
  it installs.
- **Use `lockf -k`.** The system drops the lock when the process ends, so a crashed build leaves no stale lock (a
  `mkdir` lock can). With `-t`, it gives up with exit 75. It prints nothing while it waits.

BugKit has the whole list and a recipe to copy:
[docs/ops/deploying.md, "Which lock a build takes"](https://github.com/idvorkin/bug-kit/blob/main/docs/ops/deploying.md#which-lock-a-build-takes).

An install via `devicectl` that ends with CoreDeviceError 10002 ("device was not, or could not be, unlocked")
succeeded. The device was locked, so only the launch failed. Report "installed, launches when unlocked" and
don't rebuild.
