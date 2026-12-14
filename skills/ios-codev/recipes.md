# One recipe vocabulary for every app

Every iOS and Mac app repo offers the same `just` recipe names for the same jobs, so a person, an agent or a
script can build, test and install any app without reading its justfile first (Igor, 2026-12-14: "one shared
recipe vocabulary across the apps (same just recipe names for build, test, deploy, ipad, etc.). Write it down
once and align each app to it"). This is that one copy; each repo's AGENTS.md lists its own recipes under these
names and links here.

## The names

A repo offers a name only when it does that job; it never adds an empty recipe to fill the table. Each job has
exactly one name.

| Job             | Recipe       | Arguments                                                                | Must do                                                                                                                        |
| --------------- | ------------ | ------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------ |
| tools           | `setup`      | none                                                                     | Install what the recipes need (swiftlint, xcbeautify, xcodegen…), skipping what is there. Safe to rerun.                       |
| format          | `fmt`        | none                                                                     | Rewrite the Swift files in place to the repo's house style. Changes no behaviour, checks nothing.                              |
| lint            | `lint`       | none                                                                     | The style and smell checks. Changes no file, exits non-zero on a finding.                                                      |
| host tests      | `test`       | repo-specific                                                            | The first rung: host tests on the Mac in seconds to a few minutes. No simulator, no device, no signing.                        |
| whole host rung | `test-full`  | none                                                                     | Every lint, then every host test, over the whole tree: no selection.                                                           |
| Linux           | `test-linux` | repo-specific                                                            | The host rung on a Linux Swift toolchain (rung 1L), for the Linux builder.                                                     |
| compile         | `build`      | none                                                                     | The quickest full compile of the main target: the Mac app, or the iOS app for the simulator. Unsigned.                         |
| open            | `run`        | none                                                                     | Build and open it: the Mac app, or the iOS app on the simulator.                                                               |
| Mac install     | `install`    | none                                                                     | Put the Mac app where it is used (`/Applications`). Only where there is a Mac app.                                             |
| simulator rung  | `test-sim`   | repo-specific                                                            | Build for the simulator and run the app's smoke or self-test there, judged from its session log.                               |
| UI tests        | `test-ui`    | an optional class                                                        | The XCUITest classes, through the repo's simulator wrapper.                                                                    |
| Mac lab         | `selftest`   | repo-specific                                                            | Script the Mac app off-screen and pass or fail from its own log.                                                               |
| one device      | `device`     | `target`: `phone`, `ipad` or a UDID; the default is the app's own device | Signed build of this checkout, installed and launched on that one device. A target the app doesn't build fails with a message. |
| every device    | `deploy`     | repo-specific                                                            | main, installed over the network on every reachable paired device (BugKit's `deploy-all.sh`).                                  |
| over the air    | `ota`        | none                                                                     | This commit, development-signed, on the Cockpit's `/builds` page (BugKit's `ota-build.sh`).                                    |
| logs            | `pull-logs`  | an optional device                                                       | Session logs, bug reports and crashes from the device into `~/tmp/agent/<app>-logs/`.                                          |
| reports         | `bugs-check` | none                                                                     | Exit 1 when a plugged-in device holds bug reports nobody filed yet.                                                            |
| merge gate      | `pre-merge`  | an optional branch                                                       | The repo's check right before `gh pr merge`. Judge it by its exit code.                                                        |

Rules that go with the names:

- **`test` stays fast.** A repo whose `test` picks the checks a branch needs (context-grabber) still offers
  `test-full` for everything. Elsewhere `test-full` is `lint` and `test` back to back (plus `fmt-check` where
  `lint` leaves the formatter out).
- **`build` and `run` take no arguments** and work on a Mac with only Xcode and the simulators (the older
  [running-commands](../../dev-inner-loop/running-commands.md) rule).
- **`device` is one device, `deploy` is every device.** `device` installs the checkout it runs in, a branch
  included; `deploy` installs main. Device ids never go in a public repo: `device phone` and `device ipad` read
  the id from a gitignored `*.local` file or the environment (`DEVICE=`). A repo that records installs (a deploys
  ledger) records `device` installs there too.
- **The signing lock.** The target is that `device` and `ota` take `~/tmp/agent/locks/xcode-signing.lock`
  themselves, so nobody wraps them. Not every app does yet; until it does, its AGENTS.md says who holds the lock,
  and the table below marks it.
- **Not a vocabulary job** (a repo's own name is fine): the scripts the vocabulary recipes call
  (context-grabber's `native-lint-format`, `native-build-device`), and the app's own tools (`analyze`, `score`,
  `head`, `screenshots`, `timer-cues`), and a Mac app's reads of its own log (audio-debugger's `session-log`,
  `logs`).

## Renaming a recipe

Aliases come in two kinds:

- **A standard name over a descriptive one** (`alias build := app`). Keep it when the descriptive name is
  still used.
- **A retired name.** The standard name takes the body. The old name stays for one release (a month; remove it on
  or after 2027-01-14) as a recipe that prints the rename to stderr and passes its arguments through:

  ```just
  # Renamed to `fmt` (2026-12-14); this name goes on or after 2027-01-14.
  [private]
  [positional-arguments]
  format *args:
      @echo "just format: renamed to just fmt" >&2
      @just fmt "$@"
  ```

  A just `alias` can't print, so it can't tell anyone the name moved. The repo's own scripts, recipes and docs
  call the new name in the same PR. The gate config (`.no-mistakes.yaml`) is read from the default branch, so it
  moves to the new name only after the rename has merged and the old name still works.

## The apps today

After the 2026-12-14 alignment. `—`: the app doesn't do that job. A retired name is in brackets after the new one.

| Recipe                          | context-grabber                   | exercise-analyzer    | think-a-card-trainer                                | magic-monitor-native        | audio-debugger       | hand-control | voice-keyboard |
| ------------------------------- | --------------------------------- | -------------------- | --------------------------------------------------- | --------------------------- | -------------------- | ------------ | -------------- |
| `setup`                         | yes                               | —                    | —                                                   | —                           | —                    | —            | —              |
| `fmt`                           | yes [`native-format`]             | yes [`format`]       | yes                                                 | yes                         | yes                  | yes          | —              |
| `lint`                          | yes                               | yes                  | yes (SwiftLint only; `fmt-check` is swift-format's) | yes                         | yes                  | yes          | —              |
| `test`                          | yes (picks what the branch needs) | yes                  | yes                                                 | yes                         | yes                  | yes          | yes            |
| `test-full`                     | yes [`native-test`]               | yes                  | yes                                                 | yes                         | yes                  | yes          | —              |
| `test-linux`                    | yes                               | yes                  | yes                                                 | yes                         | —                    | —            | —              |
| `build`                         | iOS sim                           | iOS sim              | iOS sim                                             | Mac app                     | Mac app              | Mac app      | —              |
| `run`                           | Mac app                           | sim                  | sim                                                 | Mac app                     | Mac app              | Mac app      | —              |
| `install`                       | —                                 | —                    | —                                                   | yes                         | yes                  | yes          | —              |
| `test-sim`                      | yes [`native-test-sim`]           | yes                  | —                                                   | yes, iPad [`ipad-selftest`] | yes [`ios-selftest`] | —            | yes            |
| `test-ui`                       | through `test-ladder`             | yes                  | —                                                   | —                           | —                    | —            | —              |
| `selftest`                      | —                                 | —                    | —                                                   | yes                         | yes                  | yes          | —              |
| `device`                        | phone, ipad [`native-run-device`] | phone [`run-device`] | phone [`run-device`]                                | ipad [`ipad`]               | phone [`iphone`]     | —            | phone          |
| `deploy`                        | yes                               | —                    | —                                                   | —                           | —                    | —            | —              |
| `ota`                           | yes                               | yes                  | —                                                   | —                           | yes                  | —            | yes            |
| `pull-logs`                     | yes                               | yes                  | yes                                                 | —                           | —                    | —            | yes            |
| `bugs-check`                    | yes                               | yes                  | yes                                                 | —                           | —                    | —            | —              |
| `pre-merge`                     | yes                               | —                    | —                                                   | —                           | —                    | —            | —              |
| `device` holds the signing lock | itself                            | the caller           | the caller                                          | itself                      | itself               | —            | the caller     |

Each app's own PR is the record of what moved; its AGENTS.md lists the recipes. An empty cell is a gap, not a
decision: fill it with the job's name above when the app gains the job.
