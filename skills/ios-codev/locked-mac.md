# A locked Mac, iPhone or iPad: what works

Loaded on demand from [`SKILL.md`](SKILL.md). This is the one copy: other repos link here and keep only what is their
own, such as what a script checks. Change a line only when a new try proves it.

**In short:** a locked Mac still signs, builds, installs and runs simulator tests, also with its lid closed. Only a build
that signs through Xcode's Apple ID must wait for an unlock. A locked iPhone takes an install; only opening the app waits.
When sound is missing, suspect dark wake before the lock.

## Three states that get mixed up

| State      | Check                                                                                      | What it stops                                                             |
| ---------- | ------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------- |
| Locked     | `ioreg -n Root -d1 \| grep CGSSessionScreenIsLocked` says `Yes`                            | Xcode's Apple ID, and anything a person must approve or see in front      |
| Lid closed | `ioreg -r -k AppleClamshellState -d1 \| grep AppleClamshellState` says `Yes`               | the built-in microphone, which Apple disconnects in hardware              |
| Dark wake  | `pmset -g systemstate` lists `CPU Network` only; fully awake it lists `Graphics Audio` too | every microphone tried; a Mac with its lid closed drops into it by itself |

`caffeinate -u -t <seconds>` wakes the Mac fully while it stays locked. Hold it for the whole test: after a short wake the
Mac falls back within seconds. In full sleep nothing runs
([keeping a Mac awake](../machine-doctor/doctor-macos.md#caffeinate-modes)).

## On a locked Mac

| Job                                                       | Locked          | What is known                                                                                                                                                                      |
| --------------------------------------------------------- | --------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Sign an iPhone or iPad app with the App Store Connect key | works           | lid closed and dark wake too. BugKit's `signing-guard.sh` adds the Mac's key by itself and doesn't wait                                                                            |
| Sign a Mac app with plain `codesign`                      | works           | lid closed and dark wake too, as long as the login keychain never closes by itself (`security show-keychain-info` says `no-timeout`)                                               |
| Sign through Xcode's Apple ID (no key)                    | **never**       | Xcode is refused its login (`-25308`) and drops the account ([bug-kit #53](https://github.com/idvorkin/bug-kit/issues/53)). The guard waits 2 minutes for an unlock, then exits 80 |
| Install on a device                                       | works           | needs no Apple credential. The one install on record didn't note the lid                                                                                                           |
| Host tests                                                | work            | except a file write with `.completeFileProtection`: macOS refuses it (Cocoa error 513), 3 of 3. `.completeFileProtectionUntilFirstUserAuthentication` works                        |
| Simulator UI tests                                        | work            | lid closed and dark wake too: 285 passed that way in one night                                                                                                                     |
| Simulator microphone                                      | works           | fully awake, through a USB microphone as the Mac's input: 3 of 3                                                                                                                   |
| USB microphone on the Mac                                 | works           | fully awake only: in dark wake it doesn't start                                                                                                                                    |
| Built-in microphone                                       | no, lid closed  | it gives exact zeros; with the lid open it is untried                                                                                                                              |
| A Mac app that must be in front, or simulated clicks      | needs an unlock | the login window stays in front. The app does open, draw, and answer calls made from inside it                                                                                     |
| A password or permission window                           | needs a person  | it opens unseen behind the lock. Apple's UI tests of a Mac app ask for one                                                                                                         |

**Untried:** the simulator's sound in dark wake (earlier silent runs and crashes blamed on the lock may be this); a locked
build that registers a device or a capability; anything after a restart and before the first login, when the disk and the
login keychain are still closed.

## On a locked iPhone or iPad

- **Installing works** (tried on an iPhone, with the Mac locked too; an iPad is untried). Two exceptions need an unlock:
  a device nobody has unlocked for a while, which `devicectl` can't use (10003), and a new device or a new Xcode, until
  the developer disk image is mounted once (12040).
- **Opening the app doesn't:** the launch is refused (10002). Report "installed, opens when unlocked" and don't rebuild.
  `devicectl device process launch --no-activate` did start an app in the background on a locked iPhone.
- **Building for it usually works,** so don't wait for an unlock first. `xcodebuild` once timed out on a locked iPad
  ("needs to be unlocked to continue"); BugKit's `deploy-all.sh` then exits 79 with nothing built.
- **Copying files off it works** once it has been unlocked since its last restart.

## Where this comes from

Tries and logs from one MacBook Pro and its devices, October to December 2026; the lid, dark wake and microphone results
are from 2026-12-31. The page
[What works on a locked Mac](https://idvorkin-ai-tools.github.io/locked-mac.html) explains each try for people, once
[its pull request](https://github.com/idvorkin-ai-tools/idvorkin-ai-tools.github.io/pull/77) is merged.
