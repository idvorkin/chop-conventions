# Machine Doctor — macOS runbook

Loaded from SKILL.md when the host is a Mac and something is slow, full, hot, or
asleep when it should not be. Start with the tool; this file is for reading its
findings and fixing them.

```bash
~/.claude/skills/machine-doctor/tools/machine_doctor.py snapshot        # everything below, checked
~/.claude/skills/machine-doctor/tools/machine_doctor.py sleeps --since 24h
```

---

## 1. Memory: read pressure, not free pages

macOS keeps free pages near zero by design, so `vm_stat`'s "Pages free" says
nothing. What says something:

| Signal                    | Where                                          | Bad when                  |
| ------------------------- | ---------------------------------------------- | ------------------------- |
| Pressure level            | `sysctl kern.memorystatus_vm_pressure_level`   | 2 = warn, 4 = critical    |
| Compressor size           | `top -l 1 -n 0` → `PhysMem: … (N compressor)`  | many GB, growing          |
| Swap                      | `sysctl vm.swapusage`                          | used near total           |
| Per-process **footprint** | `top -l 1 -o mem -n 15 -stats pid,command,mem` | one process holds many GB |

**Rank memory by footprint, never RSS.** Footprint counts compressed pages; RSS
does not. A VM whose guest memory sits in the compressor shows ~3 GB RSS and a
12 GB footprint. `snapshot`/`watch`/`report` on macOS already use footprint (the
column is labelled `MEM`, not `RSS`).

**Swap "free" can fall while things improve.** macOS shrinks the swap file as
pressure eases (8 GB → 6 GB → 4 GB), so free swap drops with it. Trust the
pressure level and swap _used_, not free.

**Per-process `top` hides fan-out.** An iOS Simulator spreads 10+ GB over 200+
small processes; none ranks in `top`, but `mem` shows it as one row. On macOS `mem`
groups by the outermost `.app` bundle (Edge and CapCut helpers count toward their
app) and puts everything under `CoreSimulator` in one `iOS Simulator` row;
`xcrun simctl shutdown <udid>` returns it, so check first that no agent is using it.

Symptoms of memory pressure look like CPU trouble: high `sys` CPU (the kernel
compressing and swapping), load averages in the dozens or hundreds, and
beach-balls, while no single user process is especially hot.

---

## 2. VMs and containers (OrbStack, Docker)

The most common cause of a slow Mac running dev containers: **the VM is allowed
most of the host's RAM**, the guest fills it (builds, test runners, file
watchers), and the host swaps. `snapshot` warns when a VM cap exceeds half of
host RAM.

`snapshot` never starts OrbStack: it runs `orb status` first and reads the cap
(`orb config show`) and `docker stats` only when that says Running. A stopped
VM is skipped silently. Those commands can boot it, so run them by hand only
when a running VM is acceptable.

```bash
orb config show | grep -E '^(cpu|memory_mib):'     # the caps
docker stats --no-stream                           # which container
docker exec <name> ps -eo pid,etime,rss,args --sort=-rss | head -20   # what inside it
```

**Look inside the container for stale servers.** One container can hold a
dozen forgotten dev servers — e.g. `jekyll serve --incremental --livereload`
per worktree, days old. Each keeps watching its tree, which keeps the guest's
file-metadata cache (slab) growing. List them with their age and port:

```bash
docker exec <name> sh -c 'for p in $(pgrep -f "jekyll serve"); do echo "$p $(ps -o etime= -p $p) $(readlink /proc/$p/cwd)"; done'
```

### Handing guest memory back to the Mac (balloon reclaim)

The VM returns memory to macOS only in large free, contiguous blocks, and only
gradually. Two guest-kernel knobs speed it up. They are kernel-wide, so any
privileged container works; it must run as root:

```bash
docker run --rm --privileged --user root --entrypoint sh <any-local-image> -c \
  'sync; echo 3 > /proc/sys/vm/drop_caches; echo 1 > /proc/sys/vm/compact_memory'
```

- `drop_caches=3` frees page cache and reclaimable slab (dentries/inodes). Safe:
  files are re-read on demand. `sync` first so nothing dirty is lost.
- `compact_memory=1` moves in-use pages together so free memory forms the
  contiguous blocks the VM's free-page reporting can hand back.
- Measured effect: guest slab 2.2 GB → 0.2 GB, host VM footprint 9.1 → 7.9 GB
  within a minute.

**It is temporary.** A workload that scans files refills slab in minutes. Two
follow-ups, in order of permanence:

1. `echo 200 > /proc/sys/vm/vfs_cache_pressure` (same privileged container) —
   the guest reclaims dentry/inode cache harder. Resets when the VM restarts.
2. **Lower the cap** (the real fix): `orb config set memory_mib <≈ half of host RAM>`.
   This **restarts the VM and every container in it** — ask first, and name what
   is running there (agents, servers, test runs) that will be interrupted.

### Booted iOS/watchOS simulators

Each booted simulator is a whole OS — its own `launchd_sim` and a copy of every
daemon (healthd, assistantd, siriactionsd…). Eight booted sims meant 2,400
processes, 665 runnable, load ~980 and swap full; no single row in `ps -r` looks
guilty. Signature: dozens of `xpcproxy_sim` / `SimMetalHost` in a count by name.
`snapshot` warns at 3 or more booted simulators and names them, or when
everything under `CoreSimulator` holds 6 GB or more of footprint (`mem` shows
it as one `iOS Simulator` row).

```bash
/bin/ps -Ao comm | awk -F/ '{print $NF}' | sort | uniq -c | sort -rn | head
xcrun simctl list devices booted
/bin/ps -Ao args | grep -E 'xcodebuild|XCTest' | grep -v grep   # which sim a build is using (-destination id=)
xcrun simctl shutdown <udid>     # each one not in use; `shutdown all` once builds finish
```

Test pipelines that create a throwaway device per run and never shut it down
are the usual source; the devices pile up across runs. Shutting them down dropped the box to
~1,000 processes and normal pressure within two minutes.

### Simulator wallpaper caches (iOS 27)

The opposite habit, shutting a device down after every run and booting it again next time, costs disk.
Each boot of an iOS 27 simulator adds about 300 MB of Lock/Home Screen wallpaper snapshots (`Composite.atx` textures)
under `data/Library/Application Support/PRBPosterExtensionDataStore`, and nothing evicts them. One measurement went
from empty to 324 MB after one boot and 621 MB after two. One iPad simulator reached 17.8 GB after a month of test-ladder boots,
31 boots in one day. Each boot also starts PosterBoard and the poster extensions (Mercury, Emoji, Gradient, Collections), which adds load.
`snapshot` warns once the caches total 5 GB.

```bash
~/.claude/skills/machine-doctor/tools/machine_doctor.py sims                                  # poster cache per device
~/.claude/skills/machine-doctor/tools/machine_doctor.py sims --prune --lock ~/tmp/agent/locks/build.lock --below-free-gb 30
```

`--prune` removes only the poster store of devices whose `device.plist` says Shutdown and that have no `launchd_sim`.
It reads each device again just before deleting, never follows a symlinked store, and keeps the device, its UDID and its apps.
PosterBoard rebuilds the store on the next boot. `--lock` takes a flock(2) file and gives up at once if another job holds it;
it only excludes jobs that take the same file with flock, such as `lockf -k <file> <cmd>`. The lasting fix is fewer boots: leave the device booted between runs.

To keep them from piling up, run the watcher with `--prune-sims 10m`: every 10 minutes, starting with the first sample, it does the same `--prune` pass, whatever the free space and without a lock.
It prints what it cleared, and any device it kept for a reason other than being booted. It is off (`0s`) by default.

```bash
~/.claude/skills/machine-doctor/tools/machine_doctor.py watch --prune-sims 10m
```

---

## 3. Freeing memory on the host

Report first, ask, then act (Safety Rules in SKILL.md).

| Target             | How                                                   | Note                                                                                                           |
| ------------------ | ----------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| Any app            | `osascript -e 'tell application "X" to quit'`         | Under pressure a swapped-out app can time out (AppleEvent -1712); then `kill -TERM <pid>` — still a clean quit |
| Finder             | `killall Finder`                                      | Relaunches itself                                                                                              |
| Browser            | quit, or `pkill -9 -f '/Applications/<Browser>.app/'` | Force-kill only on request; it offers tab restore on relaunch                                                  |
| WindowServer (GBs) | log out and back in                                   | Long-uptime leak; killing it logs the user out anyway                                                          |
| fseventsd (GBs)    | `sudo killall fseventsd` (the user types it)          | Between builds. macOS restarts it at once; no reboot. See below                                                |

**`fseventsd` that only grows.** macOS's file watcher normally takes tens of MB. On a Mac that runs many builds and
simulator tests it can climb to tens of GB, keep a core busy and fill the swap, and it does not come down when the load
ends. One Mac went from 10 MB to 35 GB within five days. `ps` hides most of it, because it is compressed; measure with
`/usr/bin/top -l 1 -pid $(pgrep -x fseventsd) -stats command,mem`. `launchctl kickstart` is refused by SIP. If `killall`
leaves the same PID running after ten seconds, `sudo kill -9` that PID. Apple has no fix as of macOS 27.2. More
measurements: [fseventsd-runaway](https://github.com/talkstream/fseventsd-runaway).

Bash-tool note: an `osascript quit` that hangs blocks the whole command until its
timeout. Run app quits one per command, or give them a short `timeout`.

---

## 4. Disk

**Check `/System/Volumes/Data`, not `/`.** On modern macOS `/` is the sealed,
read-only system snapshot (tens of percent); user data lives on the Data volume.
`df -h /` alone reports a healthy disk on a full machine. `snapshot` checks the
Data volume and every top-level `/Volumes/<drive>`.

**First step: Plonge** ([mattt/plonge](https://github.com/mattt/plonge), MIT,
`brew install mattt/tap/plonge`). It finds the caches that dev tools and agent
worktrees leave behind (`node_modules`, `.build`, `DerivedData`, `target`,
`.venv`) and deletes only the ones that pass its Git checks: Git-ignored, no
tracked files, no nested repository with unpushed work, not used by a running
process, and in a project quiet for 24 hours. `clean` without `--apply` only
lists what it would delete.

```bash
plonge scan --no-mise $(for r in ~/gits/*/; do printf -- '--root %s ' "$r"; done)
plonge clean --no-mise --root ~/gits/<repo>            # report only
plonge clean --no-mise --root ~/gits/<repo> --apply    # after the user approves the list
plonge scan --global                                   # shared package-manager caches
```

By default it scans only projects that mise has loaded, so pass `--no-mise` and
one `--root` per repo unless the machine uses mise. A root must be inside a Git
work tree. Show the user the `clean` list and get a yes before `--apply`.
Activity comes from the Git HEAD log and Claude Code transcripts, so an
uncommitted build in progress can still look quiet; the `xcodebuild` check below
still applies. On macOS it runs `lsof` once per scan, so if `lsof` is already
hanging on a wedged file system (see the deleted-cwd note in `snapshot`), a scan
will hang too; clear that first. The tool is new (Nov 2026), so the manual steps below stay the
fallback and cover what it skips.

Usually safe to clear (re-downloaded or rebuilt on demand) — still list sizes
and ask:

```bash
du -sh ~/Library/Caches/* 2>/dev/null | sort -hr | head -10
du -sh ~/.cache/* 2>/dev/null | sort -hr | head -10
du -sh ~/.npm
brew cleanup -s            # Homebrew downloads
uv cache prune             # uv
npm cache clean --force    # npm
```

Ask about anything whose owner you cannot name from its path.

**`~/.cache/uv` is often the single biggest item** (44 GB seen); `uv cache clean`
empties it, `prune` only drops unreferenced entries. `~/.cache/huggingface/hub`
holds multi-GB models — list them, let the user pick.

**Xcode is the other big one** (~70 GB seen). Everything but the last row is re-downloaded or rebuilt on demand:

| Path under `~/Library/Developer/`        | Clear                                                                                                                                                                 |
| ---------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Xcode/iOS DeviceSupport/*` (~6 GB each) | every OS version except the one the user's device runs                                                                                                                |
| `Xcode/DerivedData/*`                    | all; next build is a full rebuild                                                                                                                                     |
| `CoreSimulator` runtimes                 | `xcrun simctl runtime list`, `xcrun simctl runtime delete <id>` for old ones; deletion is async                                                                       |
| sim devices                              | `xcrun simctl delete <udid>` / `delete unavailable` — **deletes the device's installed apps and their data for good**; confirm each is a disposable test device first |

**Per-worktree build output adds up fast** (24 GB seen: ~75 worktrees, each
with its own `native/Build`). Every worktree rebuilds from scratch, so the
caches above don't catch it. Size it by repo:

```bash
for r in ~/gits/*/; do
  find "$r" -maxdepth 5 -type d \( -name Build -o -name build -o -name DerivedData \
    -o -name node_modules -o -name target -o -name .build -o -name dist \) -prune \
    -exec \du -sk {} + 2>/dev/null
done | sort -nr | head -20 | awk -F'\t' '{printf "%6.1f GB  %s\n", $1/1048576, $2}'
```

`-maxdepth 5` keeps the scan fast; raise it for deeply nested build trees.

Before deleting:

- **Skip worktrees with a build in progress.** Check `pgrep -x xcodebuild` and
  `lsof +D <dir>`; deleting a live build's folder breaks the build.
- **Then remove the worktrees themselves.** Worktrees on branches that are
  fully merged into main are the real hog, and pruning them takes their build
  folders too. List them with `git branch --merged main` and check each with
  `git -C <wt> status --porcelain`. Never prune one with uncommitted changes.

**Don't `du` all of `~/Library/Developer`** — `CoreDevice/DeviceFS` is a connected
iPhone's filesystem; walking it hangs for many minutes. Size the subfolders and
skip `CoreDevice`. Likewise `du` of `~/.Trash` and some `~/Library` folders fails or hangs on TCC
(privacy protection); scan targets one per command rather than one big `du` list,
and leave `~/.Trash` to Finder.

---

## 5. Sleep: "the Mac keeps falling asleep" (or waking)

### caffeinate modes

| Flag | Keeps awake             | Notes                                           |
| ---- | ----------------------- | ----------------------------------------------- |
| `-i` | the system (idle sleep) | the default with no flags; **screen may sleep** |
| `-d` | the display             | also keeps the system up                        |
| `-s` | the system, on AC only  |                                                 |

`pmset -g assertions` shows who holds what (`PreventUserIdleSystemSleep`,
`PreventUserIdleDisplaySleep`) — confirm the intended mode is actually held.

**caffeinate cannot block a forced sleep.** It only prevents _idle_ sleep. A
process calling `pmset sleepnow` (or `IOPMSleepSystem`), and thermal
emergencies, go straight through it. A forced sleep is not a problem in itself —
a process asked, and that is often the user (the Apple menu, a sleep shortcut,
their own `pmset sleepnow` alias). `snapshot` lists forced sleeps as a neutral
note; only thermal sleeps are a warning.

### Reading why it slept

```bash
~/.claude/skills/machine-doctor/tools/machine_doctor.py sleeps --since 24h
```

It parses `pmset -g log` and prints every sleep except maintenance ones:

| Reason in `pmset -g log`          | Meaning                                                   |
| --------------------------------- | --------------------------------------------------------- |
| `Idle Sleep`                      | nothing held an assertion — expected                      |
| `Software Sleep pid=N`            | forced: process N asked — often the user; listed, neutral |
| `Dark Wake Thermal Emergency`     | too hot to stay awake during a dark wake — check CPU load |
| `Clamshell Sleep`, `Power Button` | the user                                                  |
| `Maintenance Sleep`               | returning to sleep after a network dark wake — noise      |

`sleeps` marks thermal sleeps `⚠` (and exits 1 only for those) and forced
sleeps `·`. For a forced sleep it names pid N from the unified log (`log show
--predicate 'processID == N'`). It is often `bash`: a `bash -c "... pmset
sleepnow"` execs `pmset` in place, keeping bash's pid. The _parent_ that ran
that bash is what you want, and it is gone by the time anyone looks. If the
user did not ask for the sleep, that parent is the thing to find.

### Catching the next one live

`tools/sleep-catcher.sh` is a launchd agent that streams powerd's sleep events.
powerd posts `kIOMessageSystemWillSleep` ~25 ms after the request and seconds
before the actual sleep; the catcher snapshots the whole process table at that
instant, then resolves pid N against it and logs the parent chain. `sleeps`
folds those catches into its output.

```bash
~/.claude/skills/machine-doctor/tools/sleep-catcher.sh install   # agent + copy on the internal disk
~/.claude/skills/machine-doctor/tools/sleep-catcher.sh status
```

- `install` copies the script to `~/.local/share/machine-doctor/`: a launchd
  agent cannot exec a script on an external volume without a TCC grant (exit
  126, "Operation not permitted"), and a checkout or worktree may move.
- If the requester still exits before the snapshot, the catcher logs every
  process started in the preceding 10 s instead. The definitive escalation is
  `sudo eslogger exec` (Endpoint Security; the terminal needs Full Disk Access),
  which records every exec with its parent.

### Things that are _not_ forcing sleep (rule out fast)

Display-fix watchers (e.g. a BetterDisplay-based refresh-rate fixer), Hammerspoon
`hs.caffeinate.lockScreen()`, and screen locks do not put the system to sleep.
Grep automation configs for the calls that do: `pmset sleepnow`,
`systemSleep`, `IOPMSleepSystem`, `tell application "System Events" to sleep`.

---

## 6. Watching over time on a Mac

`machine_doctor.py watch` works on macOS (Mach CPU ticks, ps/top, sysctl). Igor's home
Macs already run it from login (launch agent `com.idvorkin.machine-doctor`, from settings'
`py/install_repos.py`), so check with `launchctl list` first. Elsewhere hand it to a
Monitor for the session; it prints only on transitions. On macOS a
spike also fires on **critical** memory pressure; warn-level pressure alone does
not (it can last for hours and would bury real spikes).

---

## 7. Leftovers of deleted apps

```bash
~/.claude/skills/machine-doctor/tools/machine_doctor.py stale
```

Lists login items, launch agents/daemons and privacy grants whose program is gone.
A grant left behind is worth removing: anything that later installs under the same
bundle ID may inherit it. `snapshot` warns about the same items, except denials.

It also lists **rogue** background programs: launchd starts them, they still exist, but
no app in Applications and no Homebrew package owns them. That is what a `curl | sh`
installer leaves (example: `lume`, a VM server nobody had used for nine months). To
keep one, add its vendor to `KNOWN_VENDORS` in `tools/md_stale.py`. Before removing
one, look for its data too: VM images can be tens of GB. Cron jobs are checked the same
way: `lume` had one, and neither Login Items nor `launchctl` shows them.

Ownership is judged by name: a background program whose label shares its first two parts with
an installed app (`com.google.…`) counts as that app's. Something hiding on purpose can pick such
a label, so this is a tidiness check, not a malware scan.

**Ask first, and check that the item is really dead.** A missing program can also
mean a script that moved or a branch that was never merged; then restore it instead.

| Leftover              | Remove with                                                                                |
| --------------------- | ------------------------------------------------------------------------------------------ |
| Login item            | `osascript -e 'tell application "System Events" to delete login item "X"'`                 |
| Launch agent          | `launchctl bootout gui/$(id -u)/<label>`, then move the plist to the Trash                 |
| Launch daemon         | the same with `sudo` and `system/<label>`                                                  |
| Grant, app gone       | System Settings → Privacy & Security → the category → select it → `−`                      |
| Grant, app still here | `tccutil reset <service> <bundle-id>`; it fails with "No such bundle identifier" once gone |

**macOS 27 has no page called Accessibility**: it is now _Device Control and Data Access_.
Open it directly, since it is hard to find:

```bash
open "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Accessibility"
```

**Files** the app left in `~/Library` are listed too. Move them to a dated folder in
`~/.Trash` rather than deleting: browsers keep logins and history there. Look by hand for
folders named after the app (`Application Support/Arc`); only bundle IDs are matched.

`tccutil` only works while the app is installed, so **reset an app's grants before
deleting it**. Registering an empty stand-in app with the same bundle ID does not help
`tccutil` either (tried on macOS 27). `sudo sfltool dumpbtm` prints macOS's own record of
background items; it shows home folders as `/Users/<uid>/…`, which does not mean the path is missing.

---

## 8. Crashes

```bash
~/.claude/skills/machine-doctor/tools/machine_doctor.py crashes             # last 24 hours
~/.claude/skills/machine-doctor/tools/machine_doctor.py crashes --since 30d --all
```

It reads the crash reports macOS writes to `~/Library/Logs/DiagnosticReports` and
`/Library/Logs/DiagnosticReports`, which macOS writes with its "quit unexpectedly" pop-up on
or off. The second folder needs an administrator account, not `sudo`; without one it is
listed as not read. One row per program: times, first, last, version, reason and path. `⚠`
marks three or more crashes in the window. Exit 1 means an installed program crashed.

`snapshot` shows the last 24 hours: a warning for each installed program that keeps crashing,
a note for one or two crashes, and one note for everything tests and agents crashed.

**`watch` keeps the history.** It stores each new crash within one sample, for 90 days, which
is longer than macOS keeps its reports. It says so in its own log and never through
`--alert-cmd`. A `watch` that was running before an update still runs the old code, so restart it.

**Installed or test?** Installed means apps, Homebrew tools, macOS itself, and programs in
`~/bin`, `~/.local/bin`, `~/.cargo/bin`, `~/go/bin`, `~/Applications` or a launch agent. Tests
means simulators, test runners, scratch folders, and anything a coding agent or its runner
started, even an installed browser. macOS hides the middle of a path under the home folder
(`/Users/USER/*/name`), so a program there that is not installed counts as something built
here. What stays unclear counts as installed. A new agent runner goes in `AGENT_RUNNERS` in
`tools/md_crash.py`.

**Not listed, because nothing quit:** `ExcUserFault_*` reports (the program reported a fault
and kept running), hangs, memory kills, and CPU or disk limits.

| Reason                            | Meaning                                                                                                          |
| --------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `Library missing: <file>`         | The program cannot start. One upgrade can break several programs; `brew upgrade` or a reinstall brings them back |
| `XPC_EXIT_REASON_SIGTERM_TIMEOUT` | Did not stop in time and was killed. Common when a simulator shuts down; harmless there                          |
| anything else                     | A bug in the program. Console → Crash Reports has the stack trace                                                |

**What is kept:** name, path, version, times and reason, plus the installed-or-test label. No
stack traces, no memory contents and no messages from the program.

---

## 9. Overload emergencies

For a Mac whose virtual machine is Infinitary's home: when agents' builds and tests fill the
processor, Infinitary stops answering and can't pause them itself. `watch` then steps in.
It is off until `~/.config/machine-doctor/overload.toml` exists:

```toml
# Any address the Infinitary app itself answers. Use the machine's IP: looking up its
# name takes about 0.4 seconds, which counts as part of the answer.
home_url = "https://192.0.2.10:47623/"
busy_for_seconds = 120    # processor full (under 5% idle) for this long, and
slow_after_seconds = 1.0  # an answer slower than this, or none in 5 seconds
# Gets the event on stdin, which the last "-" stands for; anywhere else it is refused.
# {id} stays the same when the event is sent again.
event_command = "orb -m infinitary infinitary-axi note --source machine-doctor --request-id {id} -"
```

Restart `watch` after a change (`launchctl kickstart -k gui/$(id -u)/<label>`), then:

```bash
~/.claude/skills/machine-doctor/tools/machine_doctor.py overload         # on? how fast is the answer? past emergencies
~/.claude/skills/machine-doctor/tools/machine_doctor.py overload --try   # show the window and notification, send one event
```

**What an emergency does**

1. Shows a small window in the top right corner and a notification, once per emergency and at
   most every 15 minutes, with the Mac's name, the time and the three heaviest groups of
   programs. While the screen is off or locked it waits, for up to 12 hours. The window closes
   after two minutes, makes no sound and leaves the keyboard where it was. A Focus holds the
   notification back without telling the sender; it does not hold back a window.
2. Gives the test, simulator, browser and build programs that agents started background
   priority. Agents, terminals, `tmux`, SSH, Tailscale and OrbStack keep theirs. A simulator
   counts when an agent's program names its device, or when the Simulator app is closed. A
   new kind of build or test program goes in `WORK` in `tools/md_overload.py`.
3. Sends one event to Infinitary's Inbox as soon as that answers, for up to an hour.

It ends when the processor has had room for `busy_for_seconds`, and every program gets its
priority back. A quick answer alone does not end it: the lowered programs are why it is quick.
Stopping `watch` also puts everything back; after a crash the next `watch` does.
A second `watch` on the same Mac leaves all of this to the first.
No program is stopped, and nothing needs administrator rights.

**Don't check with `ping`**: the virtual machine answers it while Infinitary hangs. **Don't use
`renice`**: only an administrator can undo it. `ps -o pri -p <pid>` shows 4 for a lowered
program and usually 31 for others; `getpriority` always answers 0 for another program
(macOS 27).

---

## 10. Background items by their real name

```bash
~/.claude/skills/machine-doctor/tools/machine_doctor.py names
```

System Settings and the "can run in the background" notice show a launch item as **the file
name of the first program in its plist**, whatever that goes on to start. So `uv run --script
mate.py` is "uv", and nobody can tell what it is or whether it may be switched off. `names`
lists these items with what each really runs, and prints how to name them. It changes nothing.

| Mark | First program in the plist                           | macOS shows         |
| ---- | ---------------------------------------------------- | ------------------- |
| `⚠`  | a launcher: `uv`, `python3`, `node`, `sh`, `env`, …  | that launcher       |
| `·`  | a script, even one whose first line calls `env` `uv` | `machine_doctor.py` |
| none | a program or app with a name of its own              | that name           |

`snapshot` gives one warning for the first kind and one note for the second. A launcher that
is missing here goes in `LAUNCHERS` in `tools/md_names.py`.

**`AssociatedBundleIdentifiers` alone does not help.** With it macOS shows the app's name, but
only if that app is installed and the first program is signed by the same team. An item with
the key and an unsigned launcher is still listed. The other way round, a signed program
without the key shows as software from the person who signed it. The background-item skill sets
up both, and `names` prints its install command for the copy beside this skill, so the skill need
not be linked. An item installed that way has shown its new name on macOS 27. Changing or
reloading an item is the user's decision, so ask first.

**Not covered:** items that apps register themselves, because reading those needs root
(`sudo sfltool dumpbtm`). What macOS called an item lately can be read without root:

```bash
/usr/bin/log show --last 6h --predicate 'process == "backgroundtaskmanagementd" AND eventMessage CONTAINS "type=legacy"' | grep -o 'name=.*' | sort -u
```
