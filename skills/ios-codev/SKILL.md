---
name: ios-codev
description: How several agent sessions build one iOS app together — one HEAD session per repo that plans, owns story ids and merges, and BUILDER machines (N Macs plus a Linux VM) that take work by free capacity and run Xcode, simulators, signing, device installs, and the Linux/wasm rungs. Use when starting a head or builder session on an iOS repo, adding a Mac to the pool, or making a repo ready to join.
allowed-tools: Bash, Read
---

# iOS co-development: one head, many builders

An iOS repo is worked by one **head** session and any number of **builders**. The head decides what gets built
and in what order; builders do the work their machine is good at. Today the setup is one Mac whose lead session
is head and builder at once, plus a Linux VM builder. More Macs (minis) join as builders; nothing about a repo
changes when they do.

Driving the Mac while the human is away (Larry's thread, relaying into panes, blocked panes becoming decisions)
is not here: it is the `mac-driver` skill, kept in the private `idvorkin/mac-driver` repo because it names one
person's machines and devices, and linked in with `ln -s ~/gits/mac-driver/skill ~/.claude/skills/mac-driver`. It
leans on this skill for lanes, the ladder, merging and installs.

Runbooks, loaded on demand: [`head.md`](head.md) for the head session, [`builder.md`](builder.md) for a builder
session and for adding a Mac. Every app's `just` recipes share one vocabulary (`fmt`, `lint`, `test`, `test-full`,
`build`, `test-sim`, `device`, `deploy`, `ota`, `pull-logs`, `bugs-check`, `pre-merge`…): [`recipes.md`](recipes.md). Signing traps are in
[`deployment/ios-device-signing.md`](../../deployment/ios-device-signing.md); where a bug-reporting bug gets fixed
is in the BugKit README ("Where a bug gets fixed").

## Terms

| Term           | Means                                                                                                                                 |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| **work lane**  | one unit of work the head hands out: one bead or issue → one branch → one PR                                                          |
| **build lane** | one xcodebuild + simulator slot on a Mac; default one per 12 GB of RAM, at most four, and `BUILD_LANES` overrides with no cap         |
| **host slot**  | one swift-format / SwiftLint / `swift test` job slot on a machine (a quarter of the cores, at most four)                              |
| **rung**       | one step of the repo's test ladder: lint → host → Mac build → simulator → device; off the Mac, the Linux rung (1L) stands in for host |
| **hub**        | the capacity dashboard every builder heartbeats to (the Cockpit, via `mate.py`)                                                       |
| **train**      | a stack of PRs pushed through the merge pipeline as one run                                                                           |

Work lanes are the head's unit; build lanes and host slots are a builder's. Don't mix them up in a hand-off.

## Roles

| Role              | Does                                                                                                                                                   | Never                                                                                                    |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------- |
| **Head** (1/repo) | splits a request into work lanes; dispatches each to a builder by capacity; owns merge order and the train; says what is on which device; triages bugs | runs a build that must sign alone beside another; lets two PRs that edit one file merge out of order     |
| **Mac builder**   | Xcode, simulators, the Mac build, signing, device installs (cable and network), the over-the-air package                                               | signs with the screen locked without the App Store Connect key; boots simulators outside its build lanes |
| **Linux builder** | Linux Swift tests (rung 1L), every wasm build and test, token-heavy work (docs, web, research), xtool device builds when every Mac is busy             | reports "no Xcode" as a blocker; it pushes the branch and asks a Mac builder for the Apple rungs         |

The Mac side never reports "no wasm SDK" as a blocker either: it pushes the branch and asks the Linux builder.

## Where work runs

Read the hub before dispatching. Dispatch only to a machine that is **up** and **admits** work, and prefer the one
with the most free slots. On top of that:

- Anything that needs Xcode, a simulator, signing or a device goes to a Mac.
- wasm and Linux Swift go to the Linux builder.
- Everything else (docs, specs, web pages, research) goes wherever has more room, which is usually the Linux VM.
  Keep Mac slots for the work only a Mac can do.
- **CPU admission.** Aim each machine at 90% busy. Start a lane while it is under that; pause the lowest-priority
  lane only if it stays over. Keep the number in one script that waits for room before a build, and name the script
  elsewhere, not the number. How many heavy jobs run at once follows from the machine's memory and CPU, so a small Mac
  may hold one and a larger one several: `BUILD_LANES` and `HOST_LANES` are caps on top of the CPU limit.
  The hub does not compute this threshold, so the head applies it.
- **Pool slots, not only build lanes.** A lane needs a free pool slot (treehouse) as well as a build lane, and
  slots run out first when lanes wait on review. Dispatch on free slots.
- **Lanes share a machine.** Process names, the git stash list, simulators, an app's single running copy, and any
  scratch folder are shared by every lane on it. A lane stops only PIDs it started (never `pkill` or `killall` by
  name), never uses `git stash`, names its scratch files by its bead, and resets only a simulator its own lane
  holds. A run killed by a signal (exit 143 or 137) is another lane's or a timeout's doing until shown otherwise:
  find the sender before calling it flaky, and don't blame load, which sends no signals.

A machine in state `unknown` is asleep or offline, not dead: don't dispatch to it and don't act on it.

Head and builders talk on the bead (the brief and its outcome) and on the head's hub thread (cross-machine asks,
such as "build the wasm for this branch", and build announcements). In this setup that is a Cockpit thread:
`larry post --thread <thread> --id <idempotency-key>` sends, `larry replies` reads, and a `Monitor` on the thread's
stream wakes the session when an answer lands.

## The flows

1. **Plan.** The head writes or finds the spec and the story for each change (spec first, story always) and cuts
   one work lane per bead. Two lanes that edit the same file are ordered, not parallel.
2. **Story ids.** Whoever writes a story reserves its id from the repo's shared ledger (`reserve <journey> [n]`),
   never "the next free id" on their branch. The ledger is a ref on the canonical remote, so any machine can
   reserve. Reserve when the story is written: an unused reservation lapses after a day. A full journey stops the
   lane: say so to the human; nobody adds a range by hand.
3. **Build and verify.** The builder climbs the ladder cheapest rung first, through the repo's lane wrappers, and
   says which rung verified what. Phone-only behaviour (sensors, audio session, widgets, HealthKit) is verified only
   on the device.
4. **Merge.** Every change goes through the no-mistakes pipeline. One run per train; don't push while a run is in
   flight. At `checks-passed`, run the repo's pre-merge check in the branch's own checkout (it refuses
   unless HEAD is the pushed branch): story ids against main as it is now, plus, when the branch touches the core
   package, a Release (`-O`) build of it, because an optimizer crash once showed up only in the archive. Judge it by
   its exit code; never pipe it through `tail`, which hides a FAIL. Then merge and confirm the commits reached the canonical main. Merge a ready PR before anything that touches its files. The
   pipeline is the review: nobody waits for PR comments.
5. **Install.** Every install goes through a recipe that records it in the deploys ledger. A **branch** build goes
   through the `device` recipe (context-grabber: `just device phone`, ledger `cable`). The all-devices deploy
   (`just deploy`) builds the checkout BugKit's `apps.json` names (main), not the one it runs in, so from a pool
   slot it installs main. After a merge batch, a Mac publishes a development-signed package for over-the-air
   install. Before telling anyone which build a device runs, `pull-logs`, then run the build check: it reads the
   newest **pulled** session log and answers MATCH, MISMATCH (exit 1), NO SESSION YET or UNKNOWN. `just deploy`
   pulls and polls up to 120 s itself. Never answer from memory.
   A shared-package feature that only a device can show (an install prompt, a system sheet, audio routing, a
   notification) is adopted by one app first and seen working on a device. Only then do the other apps take that
   version: host tests and builds stay green while a button that does nothing on the device ships everywhere.
6. **Bugs.** BugKit's listener files shake reports and crashes as GitHub issues. The head finds or writes the
   story, hands the fix out as one work lane, and closes the issue when its fix is on main, saying what was
   verified where and what is still to try on the device. Other work, review leftovers and flaky tests are beads, not issues. A bug in BugKit itself is
   fixed in bug-kit.

## Machine time, and working through the night

From one measured night (2026-12-25 to 26, one Mac, 18 changes, 7.5 hours; Igor: "This should probably go in the iOS
build skill"). Tests ran 435 of the 450 minutes. About a sixth of that was avoidable, and waiting cost more than testing.

- **iPhone and iPad tests run side by side** when a build lane is free. 43 times one device waited for the other. Don't
  add lanes for it before looking at memory: it ran short before the CPU did. Look first at what holds it. On this Mac
  it was macOS's file watcher, `fseventsd`, with 35 of 48 GB after 36 days without a restart.
- **Check before every start:** the test list fits the device, it holds more than zero tests, and failures already known
  on main are looked up, not measured again (72 min).
- **Test main in full only for a version about to be installed** (65 min went to two versions nobody installed).
- **A change waiting for its own fix gives up its review place** (84 of 99 min of waiting for a place).
- **The review keeps its quick checks, and keeps the built files between rounds.** Starting from nothing cost 57 min.
- **At night, batch the last step.** Each change still runs its own tests while it is built. About every two hours,
  everything that is ready gets one final check together, then one merge batch and one install. If a batch fails, split
  it in half. By day, merge as before.
- **Ask for the night's yes in the evening.** One list: every change that may pass overnight, and the few minutes of real
  keyboard or device testing only the human can do. Nine finished changes waited up to 5 h 48 min for a yes. The list
  asks; it never stands in for the answer.

## Every step in the trace viewer

A repo that follows this skill sends its build and pipeline work to Igor's trace viewer on its own, with nobody
remembering to (Igor, 2026-12-13: "we should include them in my iOS skill so that we automatically get them all").

- **One trace per bead.** Its id is the first 32 hex characters of the SHA-256 of the bead id, so any machine that
  knows the bead lands in the same trace: a Mac lane finds it itself, and the Linux builder's Linux and wasm rungs
  join when the ask names the bead. Look at `https://c-5004.squeaker-teeth.ts.net:8686/trace/<trace id>` (Jaeger
  on Larry's VM, tailnet only, no `/jaeger` prefix; its search page lists service `pipeline`). The viewer's address
  is already public in context-grabber's TESTING.md; the collector's is not, and stays out (item 2 below).
- **What lands there.** Host tests, each build lane and host slot job, every Xcode build and UI test run, the
  simulator smoke, the pre-merge check, the pipeline run with its steps, review rounds, agent turns and parked
  waits nested under it, the merge, and each install the deploys ledger records (an install lands in the trace of
  every PR it brought to that device). Spans carry names, times, exit codes, machine, lane, device and commit;
  never command lines, prompts, diffs or file contents.
- **Never fails a step.** No bead or no collector means nothing is sent and the step runs as before; a down or
  slow collector costs at most about 2 s and never changes the exit code.
- **Lesson: nothing that depends on an agent remembering.** Context-grabber's spans first needed the agent to
  export `BEAD` by hand. Agents stopped, and nothing reached the store from 2026-12-10 to 12-13 with no error
  anywhere. So the bead is found automatically (the bead id the branch name ends with, else the first bead the
  pipeline run's intent names; never on main), and the pipeline report is started by the merge recipe, not by
  a worker's memory.

A repo joins with four things (context-grabber is the reference: the "A bead's steps in the trace viewer" section
of its [docs/TESTING.md](https://github.com/idvorkin/context-grabber/blob/main/docs/TESTING.md) and its
[pipeline spans spec](https://github.com/idvorkin/context-grabber/blob/main/docs/superpowers/specs/2026-12-04-pipeline-spans-design.md)):

1. **A span emitter**: vendor context-grabber's `scripts/native/span.py` (stdlib only), or call it from there. It
   wraps a command as a span, finds the bead, and sends OTLP over HTTP.
2. **The collector address in a gitignored file**, never in the repo (context-grabber:
   `scripts/native/pipeline-spans.local`; copy its first line from context-grabber's main checkout). The main
   checkout's copy serves every pool slot and the pipeline's own checkouts; an environment variable overrides it,
   empty for off.
3. **The pipeline report wired into pre-merge**: the pre-merge recipe starts it in the background; it waits for
   the branch's no-mistakes run to end (at most an hour), reads `~/.no-mistakes/state.sqlite` read-only, and sends
   the run once. A run still going after the hour is sent by the next pre-merge; an older one is sent by run id
   (context-grabber: `pipeline-report.py --run <id>`).
4. **The lanes and recipes wrapped**: the build-lane and host-slot wrappers, the UI test wrapper, the host test,
   deploy and install recipes (the report above sends the merge). Branches end with the bead's short id
   (`native/pipeline-report-vlnk`), so every wrapped step finds its bead.

## Signing without Xcode's Apple ID: an App Store Connect key

Xcode keeps its Apple ID login in the data-protection keychain, which macOS won't read while the screen is locked. A
`-allowProvisioningUpdates` build then fails and Xcode drops the account ("No Accounts"; bug-kit #53). An App Store
Connect API key replaces that login for provisioning, and the screen lock doesn't affect it.

- **A Team key, not an Individual one.** Apple's docs say individual keys can't use the provisioning endpoints. Create
  it at App Store Connect → Users and Access → Integrations → App Store Connect API → Team Keys (it needs an Admin
  account). Give it the least role that works: start with Developer, and raise it only if Apple refuses.
- **One key per team, not per app.** It covers every app and the TestFlight upload.
- **The `.p8` is the secret.** Apple lets you download it only once. Keep it outside any repository, mode 600 (the
  machine's `~/secrets/`). If it's lost or leaked, revoke the key and make a new one. The Key ID and Issuer ID only
  identify it. Keep all three out of public repos anyway: a repo reads them from a gitignored local file (Context
  Grabber: `scripts/native/testflight.local` with `ASC_KEY_ID`, `ASC_ISSUER_ID`, `ASC_KEY_PATH`). The human's
  assistant holds the ids and the file's location.
- **Use:** on every call that touches provisioning (archive and export):
  `xcodebuild … -allowProvisioningUpdates -authenticationKeyPath <p8> -authenticationKeyID <id> -authenticationKeyIssuerID <issuer>`
- **What it doesn't cover:** codesign uses the development certificate in the login keychain. Installing on a device
  needs no Apple credential, only a profile that lists the device. A brand-new device has to be registered once.
- **Status (2026-12-01, proven):** on a locked Mac, a keyed archive and export succeeded and published (Context
  Grabber 4259 and 4273), and Xcode's Apple ID survived. BugKit's `signing-guard.sh` (v0.3.21) lets a build that carries
  all three key flags through on a locked screen; "No Accounts" still stops any build. Builds without the key (cable
  and network installs through Xcode's Apple ID) still wait for an unlock.
- **Keyed builds sign side by side.** With a guard whose `scripts/VERSION` is 3 or later, only a build without the key
  or one that must sign alone takes the Mac-wide signing lock, and the guard takes it. An app that pins an older BugKit
  keeps the lock around its build
  ([which lock a signing build takes](../../deployment/ios-device-signing.md#which-lock-a-signing-build-takes)).

## Look things up, don't guess

This is the one copy; each repo's AGENTS.md points here.

- **CLIs, not MCP servers** (Igor, 2026-11-24: "I don't like MCPs"). Every tool below is a command an agent runs
  and reads; none is added with `claude mcp add`.
- **Apple APIs: read [Sosumi](https://sosumi.ai/) first.** Before writing or changing code that uses an Apple API,
  especially iOS 26/27 or anything new, fetch its docs through Sosumi (Apple's developer docs, HIG and WWDC
  transcripts as Markdown; developer.apple.com needs JavaScript, so a plain fetch sees nothing). Swap
  `developer.apple.com` for `sosumi.ai` in the URL and fetch it, e.g.
  `curl -s https://sosumi.ai/documentation/swiftui/view`. Every builder, Mac or Linux, does this.
- **Previews first, Simulator second, both from the CLI. Mac builders only**; the Linux VM has no Simulator or
  Xcode, so a Linux builder hands this work to a Mac builder. Source:
  [Natasha the Robot, "I gave Claude a Mac mini"](https://www.natashatherobot.com/p/claude-mac-mini).
  - Verify UI with a SwiftUI Preview; boot the simulator only for what a preview can't show (screen transitions,
    animations).
  - Every view an agent changes gets a `#Preview` on fixture data (no network, no live server), so it can be
    rendered without the app. Point the healthy previews at an in-process stand-in for the server (a
    `URLProtocol` that answers a fake address from the fixtures), not at "no address": a missing address leaks
    a real error banner into the picture. Add one preview that shows the error state on purpose, so a reviewer
    can tell "looks broken" from "is broken". Keep previews and their fixtures in Debug builds only.
  - Previews without opening Xcode, first choice: Xcode 27.2's own `xcrun mcpbridge`, a stdio JSON-RPC
    bridge driven from a shell script. Nothing is registered as an MCP server in the agent. Its
    `RenderPreview` tool takes a source file and returns a snapshot. One-time setup per Mac, by the human with
    sudo: `sudo xcrun mcp-server allow-folder <dir>` for each checkout and each worktree pool (e.g.
    `~/.treehouse`), then `xcrun mcp-server status` lists the pending caller id to approve. Keep the caller
    stable (Context Grabber always puts `/usr/bin/timeout` in front of the bridge) so one approval covers every
    run. A project under `/private/tmp` is refused outright, so render from a checkout, not a scratch folder.
    Context Grabber wraps it as `just render-preview <file.swift> [out.png] [index]`
    (scripts/native/render-preview.sh, #1451). Measured 2026-11-24 on its six previews (#1465): the first
    render waits for a build lane and a cold build (822 s that night, 35–105 s with a free lane), then about
    1 s each, about 19 s for a file that just changed. Copy that script for another repo; the sudo steps are
    in its docs/TESTING.md.
  - Fallback: [axe](https://github.com/k-kohey/axe)
    (`curl -fsSL https://raw.githubusercontent.com/k-kohey/axe/main/install.sh | sh`, then
    `axe preview report <File>.swift` for PNG, Markdown or HTML; Apple Silicon, needs `idb_companion`, pre-1.0).
    If both fail, run the app in the simulator and take a screenshot.
  - The simulator itself: Apple's own CLIs. `xcodebuild` builds and runs the app and its tests;
    `xcrun simctl` boots, installs, launches and screenshots (`xcrun simctl io booted screenshot out.png`).
  - Write small, targeted tests and run only those, not the full UI suite.
  - One simulator per agent, deleted when it finishes. Slim it through the repo's wrapper with
    [simslim](https://github.com/MobAI-App/simslim) (`brew install mobai-app/tap/simslim`).
    It stops daemons and saves memory, not time or disk. Measured paired on one iPad simulator (2026-11-25,
    slim and stock alternated): idle processes 214 → 120 and summed RSS 29.9 → 16.6 GB (about -45%), test
    wall time unchanged, disk unchanged. So it buys more booted simulators per Mac, not faster tests. Context
    Grabber lost three UI test classes in one night when `widgets` and `linkd` (the App Intents index, inside
    `other`) were off.
  - **Run each test on the slimmest simulator it can pass on** (Igor, 2026-11-30: "split tests for what it needs so
    that we can maintain minimum size"). One fat keep-list for every lane wastes the saving. Instead:
    - The repo keeps a **needs manifest**: each test group (a UI test class, or a named set of them) maps to the
      simslim categories and daemons it needs (`widgets` plus `com.apple.linkd` for widget intents, `health`,
      `siri` for dictation, `icloud`, `photos`). Commit each profile as a simslim JSON.
    - Groups with no service needs use the **fully slim** default profile with empty `except` and `keep` lists.
      Most tests belong there. A service profile keeps only the categories and daemons its groups declare.
      Batch groups that share a profile so they can test on the same boot.
    - The repo's wrapper applies the batch's profile with `simslim on <udid> --profile <file>`, then runs the
      tests on that same UDID, passing `-parallel-testing-enabled NO` to `xcodebuild`. Xcode's parallel workers
      boot stock clones.
    - Declare every service a new test uses in its group's manifest entry. The host rung fails a service-using
      test if its group's entry or the profile it runs on omits any required category or daemon. Follow the lead
      of context-grabber's `mic-tests.txt` check for tests that open the mic.
  - A repo's own one-simulator and build-lane rules still apply on top.

## A repo joins: checklist

A repo is ready for head and builders when it has each of these. The table maps them onto the three repos that
practice this today; `—` is a gap, not a decision.

| Capability                                                   | context-grabber (reference)              | exercise-analyzer                      | audio-debugger                 |
| ------------------------------------------------------------ | ---------------------------------------- | -------------------------------------- | ------------------------------ |
| AGENTS.md naming the ladder, the rules below and the recipes | yes                                      | yes                                    | yes                            |
| host rung, one command                                       | `just test`                              | `just test`                            | `just test`                    |
| Linux rung (portable tests, Apple sources compiled)          | `just test-linux`, `wasm`, `wasm-test`   | `just test-linux`                      | —                              |
| one-command climb of the ladder                              | `just test-ladder`                       | —                                      | —                              |
| simulator rung inside a build lane                           | `test-sim` via `build-lane.sh`           | `test-sim` (one sim)                   | `test-sim` (build lock)        |
| device install recorded in a deploys ledger                  | `just deploy`, `device`                  | `device` (no ledger)                   | `device` + `record-deploy`     |
| which build a device runs                                    | `device-build-check`                     | —                                      | —                              |
| over-the-air package after merges                            | `ota`, `ota-watch`                       | `ota`                                  | `ota`                          |
| logs and reports back from the device                        | `pull-logs`, `bugs-check`                | `pull-logs`, `bugs-check`, `file-bugs` | — (Mac: `session-log`, `logs`) |
| story-id ledger and pre-merge check                          | `story-ids.py reserve`, `just pre-merge` | —                                      | —                              |
| no-mistakes gate, host-only test step                        | yes                                      | yes                                    | yes                            |
| device ids out of the repo (gitignored `*.local` or env)     | yes                                      | —                                      | —                              |
| BugKit linked; reports filed by its listener, not by hand    | listener                                 | `bugs-monitor.sh` + `file-bugs`        | listener (`mac_dir`)           |
| AGENTS.md points at this skill                               | yes                                      | yes                                    | —                              |
| simulator needs manifest; tests split by what they need      | partial: one keep-list for every lane    | —                                      | —                              |
| steps sent to the trace viewer, bead found automatically     | `span.py`, `pipeline-report.py`          | —                                      | —                              |

The scripts are per-repo, not shared tools: `story-ids.py` names its canonical remote, and the lane scripts know
the repo's schemes. Copy and adapt the reference; extract a shared version when a second repo needs the same one.

## Not settled

These have not run with more than one Mac yet. Decide before the second Mac takes signing or install work.

- **The deploys ledger is a file on one Mac.** A second Mac's installs are invisible to the build check there.
- **One BugKit listener per device.** Which Mac runs it, and how the others see its inbox.
- **One over-the-air watcher per repo.** Which Mac runs it.
- **Where the head sits** once it stops being the Mac's lead session (a Mac, or the Linux VM).
- **Device pairing.** A network install needs the device paired with that Mac; whether every Mac pairs every
  device or only one Mac installs.
- **xtool installs from Linux** are not in any deploys ledger.
- **BugKit's `apps.json` per Mac.** It names the checkout `deploy` builds; each Mac is another copy to keep right,
  beside its own deploys ledger (`~/tmp/agent/notes/lead-times/deploys.jsonl`).
