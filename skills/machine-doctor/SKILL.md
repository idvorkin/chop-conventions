---
name: machine-doctor
description: Diagnose and fix system health issues on Linux and macOS — rogue processes, memory pressure and swap, VMs/containers starving the host, full disks, thermal throttling, unexplained sleeps, programs that keep crashing (macOS), background items that macOS shows only as uv, python or sh, macOS DNS/network failures, Gas Town and Gas City runaway agents, stale dev servers, and orphaned git state — plus a read-only tripwire ("does anything look fishy? are we under attack?") and historical forensics ("who was hot at 7:16?", "why did it sleep at 22:22?") via the vendored machine_doctor.py recorder. Use when the machine is slow, unresponsive, keeps sleeping, or something feels wrong — now or earlier.
allowed-tools: Bash, Read, Glob, Grep
---

# Machine Doctor

Diagnose and repair system health. Tiers:

| Invocation                 | Scope                                                                          |
| -------------------------- | ------------------------------------------------------------------------------ |
| `/machine-doctor`          | Quick vitals — CPU hogs, memory, disk                                          |
| `/machine-doctor watch`    | Record resource history — adaptive sampling, spike dumps                       |
| `/machine-doctor report`   | Who has been hot over the last N hours (needs a prior `watch`)                 |
| `/machine-doctor gastown`  | Gas Town (`gt`) agent shutdown and cleanup                                     |
| `/machine-doctor gascity`  | Gas City (`gc`) leak hunt — now `snapshot --profile gascity`                   |
| `/machine-doctor guards`   | Set up / verify two-layer CPU guard (OrbStack VM cap + in-VM watchdog)         |
| `/machine-doctor network`  | macOS DNS and API connectivity diagnosis and recovery                          |
| `/machine-doctor deep`     | Full probe — git locks, orphaned worktrees, stale servers, MCP                 |
| `/machine-doctor sleeps`   | macOS: why it slept; who asked for it (`caffeinate` can't block that)          |
| `/machine-doctor crashes`  | macOS: which programs crashed, how often, tests' listed apart                  |
| `/machine-doctor overload` | macOS: past overload emergencies, and is their monitor on                      |
| `/machine-doctor mac`      | macOS runbook — memory pressure, VM memory reclaim, disk, sleep                |
| `/machine-doctor tripwire` | What changed that looks fishy: start-up items, ways in, open ports, protection |

Always start with **Step 0: Platform Detection**, then run the requested tier.

### What machine-doctor keeps healthy

Every row is checked by `machine_doctor.py snapshot` unless marked. The runbook
column is where the fix lives.

**Shared — Linux and macOS:**

| Area                | Healthy                                                    | Usual culprit                                               | Fix in                          |
| ------------------- | ---------------------------------------------------------- | ----------------------------------------------------------- | ------------------------------- |
| CPU                 | idle ≥25%; no process >300% for long                       | agent swarms, builds, a VM's host process                   | Tier 1, `doctor-deep.md` 3f     |
| Memory              | Linux MemAvailable ≥10%; macOS pressure `normal`           | a VM allowed most of host RAM; browsers; leaks              | Tier 1b, `doctor-macos.md` §1–3 |
| Swap                | not near full; no sustained swap-out                       | idle dev servers swapped out (Linux); memory pressure       | Tier 1b, `servers`              |
| Disk                | data volumes <90%                                          | caches, VM images, build output                             | Tier 1c, `doctor-macos.md` §4   |
| Dev servers         | under 10 listening, under 2 GB (RSS + swap), none over 1 d | jekyll / `serve.py` / `http.server` previews nobody stopped | `servers`, `doctor-deep.md` 3c  |
| Containers          | no stale servers inside                                    | forgotten dev servers in a container                        | `doctor-macos.md` §2            |
| Zombies             | none                                                       | a parent not reaping                                        | Tier 1d                         |
| Agent orchestrators | none running unless intended                               | Gas Town / Gas City leftovers                               | Tier 2, `doctor-gascity.md`     |
| CPU guards          | watchdog running, VM CPU cap set (_manual_, OrbStack VM)   | shell never opened since boot                               | Tier 1e, `doctor-guards.md`     |
| MCP, npm, git state | responsive or gone; no stale locks (_manual, deep_)        | days-old processes, crashed git                             | `doctor-deep.md` 3a–3e          |

**macOS only** (read [`doctor-macos.md`](./doctor-macos.md)):

| Area                  | Healthy                                                     | Usual culprit                                            | Fix in        |
| --------------------- | ----------------------------------------------------------- | -------------------------------------------------------- | ------------- |
| Memory pressure       | `normal`; rank by footprint, not RSS                        | the compressor holding a VM's guest memory               | §1            |
| VM memory cap         | ≤ half of host RAM                                          | OrbStack/Docker defaults                                 | §2            |
| File watcher          | `fseventsd` under 100 MB; warns over 1 GB                   | many builds and simulator tests; it never shrinks        | §3            |
| Simulators            | only sims a running build uses; under 6 GB footprint        | test pipelines that boot a device per run, never shut it | §2            |
| Deleted-app leftovers | no login item, launch item or privacy grant without its app | apps dragged to the Trash                                | §7, `stale`   |
| Background item names | none shown as `uv`, `python3`, `sh` or another launcher     | a plist whose first program is the launcher              | §10, `names`  |
| Sim wallpaper caches  | under 5 GB across devices                                   | iOS 27 keeps ~300 MB of snapshots per boot, never evicts | §2, `sims`    |
| Thermal               | no CPU speed limit or thermal pressure                      | sustained load                                           | find the load |
| Crashes               | no installed program crashed 3 times in a day               | a Homebrew upgrade that removed a library it needs       | §8, `crashes` |
| Sleep / wake          | no thermal sleeps; forced ones named (often the user)       | heat; a script calling `pmset sleepnow`                  | §5, `sleeps`  |

---

## Step 0: Platform Detection

```bash
OS=$(uname -s)  # "Darwin" = Mac, "Linux" = Linux
echo "Platform: $OS"
```

Set these aliases for the rest of the skill:

| Task              | Mac                                                                                                        | Linux                                                                             |
| ----------------- | ---------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------- |
| Top CPU processes | `ps aux -r \| head -20`                                                                                    | `procs --sortd cpu \| head -20` (falls back to `ps aux --sort=-%cpu \| head -20`) |
| Memory overview   | `sysctl kern.memorystatus_vm_pressure_level vm.swapusage` + `top -l 1 -o mem -n 15 -stats pid,command,mem` | `free -h` or `cat /proc/meminfo \| head -5`                                       |
| Disk usage        | `df -h / /System/Volumes/Data`                                                                             | `df -h /`                                                                         |
| Process search    | `/bin/ps -eo pid=,args= \| grep '[p]attern'`                                                               | `/bin/ps -eo pid=,args= \| grep '[p]attern'`                                      |
| Process tree      | `ps -o pid,ppid,comm -p <PID>`                                                                             | `/usr/bin/ps -o pid,ppid,comm -p <PID>`                                           |

**`ps` note:** Many machines alias `ps` to `procs` and `top` to `btm`. Use `/bin/ps` when you need standard flags like `-o` — it exists on macOS and Linux; `/usr/bin/ps` is Linux only.

**Process search note:** do not use `pgrep -af`. On macOS `-a` means "include my ancestors", so the calling shell always matches and `pgrep -af X || echo Clean` never prints Clean; on Linux `pgrep -f` matches the calling shell too whenever the pattern is in its command line. Bracket the first letter (`'[p]attern'`) so neither `grep` nor the shell running the command matches itself, and keep the bare pattern out of the rest of that command, comments included.

### Environment Detection

CPU/memory cap recommendations (Tier 3f, [`doctor-deep.md`](./doctor-deep.md)) depend on _where_ you are — a bare-metal box with systemd behaves nothing like a rootless container with a read-only cgroup fs, or a Mac host.

```bash
if [ "$OS" = "Linux" ]; then
  INIT=$(cat /proc/1/comm 2>/dev/null)
  ORBSTACK=$(uname -r | grep -q orbstack && echo "yes" || echo "no")

  if [ "$INIT" != "systemd" ]; then
    ENV="linux-container"   # no systemd, cgroup2 likely read-only
  elif [ "$ORBSTACK" = "yes" ]; then
    ENV="orbstack-vm"       # OrbStack Linux machine, has systemd
  else
    ENV="linux-host"        # real VM or bare metal with systemd
  fi
else
  ENV="darwin"              # Mac host
fi
echo "ENV=$ENV"
```

**If `ENV=linux-container`, resource caps cannot be applied from inside** — `/sys/fs/cgroup` is read-only and there is no systemd. They must be set on the host (see Tier 3f in `doctor-deep.md`).

---

## Tier 1: Quick Vitals (`/machine-doctor`)

Run the vendored snapshot first — it checks CPU, memory/pressure, swap, disks,
zombies, dev servers (jekyll, lavish, `http.server`, `serve.py`), VM memory caps, thermal limits, recent thermal sleeps (macOS; forced ones are a neutral note)
and per-container usage, on both Linux and macOS:

```bash
~/.claude/skills/machine-doctor/tools/machine_doctor.py snapshot     # exit 1 on any failure
```

Use the manual commands below to dig into what it flags, and present a summary
table:

### 1a. CPU Hogs

Find anything above 20% CPU:

```bash
# Mac
ps aux -r | awk 'NR<=1 || $3 > 20'

# Linux (try procs first, fall back to /usr/bin/ps)
procs --sortd cpu | head -20
# or: /usr/bin/ps aux --sort=-%cpu | head -20
```

Flag Claude processes, node processes, and dolt/jekyll servers specifically.

**Load far above `nproc` with high `%sy` and lots of niced CPU is a fan-out, not one hog.** No single row looks guilty, so attribute by parent chain: `/bin/ps -o pid,ppid,etime,args -p <PID>` and walk `ppid` up until you hit the thing that started it. Typical culprits: a pre-commit hook running `pytest -n N` plus a JS test runner, or a loop of `bd` calls hammering the repo's `dolt sql-server` — for the latter, find who is calling `bd` rather than blaming dolt.

### 1b. Memory

```bash
# Mac — free pages are near zero by design; read the kernel's verdict instead
sysctl kern.memorystatus_vm_pressure_level   # 1 normal, 2 warn, 4 critical
sysctl vm.swapusage
/usr/bin/top -l 1 -o mem -n 15 -stats pid,command,mem  # `top` is often aliased to btm

# Both: memory grouped by app, top rows + "everything else" + TOTAL
~/.claude/skills/machine-doctor/tools/machine_doctor.py mem
# History: apps by peak memory over a window (needs `watch`)
~/.claude/skills/machine-doctor/tools/machine_doctor.py report --mem --since 6h
```

Flag Linux if MemAvailable is under 10% of RAM; flag macOS on pressure warn or
critical. On macOS rank by footprint (`top`'s MEM), not RSS — RSS hides
compressed memory, which is exactly where a VM's guest memory ends up. If the
top footprint is a VM (OrbStack Helper, Docker), go to
[`doctor-macos.md`](./doctor-macos.md) §2.

**Per-process `top` hides fan-out.** `mem` groups by app, so a simulator's 200+
small processes or an app's helpers show as one row ([`doctor-macos.md`](./doctor-macos.md) §1).
`watch` stores these per-app totals every sample, so `at` and `report --mem`
answer "who ate memory at 7:13" after the fact.

On Linux, when asked "what's using memory", answer **by app, not by PID**, with a TOTAL row: `mem` collapses claude sessions, pytest workers, jekyll previews and `dolt sql-server`s into one row each and names bare interpreters by their script (`python3:serve.py`).

- **On Linux, swap is where idle previews hide: read swap by process before trusting RSS.** A jekyll preview untouched for a day shows ~1 MB RSS and 200–400 MB in swap, so an RSS ranking (`mem`, `top`) calls the box empty while swap is full. `servers` shows RSS and swap per dev server; for everything else: `grep VmSwap /proc/[0-9]*/status | sort -k2 -n | tail`.
- **`used` in `free -h` exceeding summed RSS is kernel memory, not a leak** — mostly `SReclaimable` slab (dentry/inode cache), which the kernel drops under pressure. `mem` prints the gap and the slab size side by side.
- **"Can we compact memory?" — not from inside an OrbStack container.** `/proc/sys` is mounted read-only, so `compact_memory` / `drop_caches` fail even with sudo, and `swapoff`/`swapon` are restricted too. The only in-VM lever is stopping processes; returning memory to the Mac is OrbStack's job. Swap still in use after a spike has passed is harmless residue.

### 1c. Disk

```bash
df -h / /tmp                       # Linux
df -h / /System/Volumes/Data       # Mac: `/` is the sealed system volume; data lives here
```

Flag if any data filesystem is above 90%.

### 1d. Zombie / Orphan Processes

```bash
# Zombie processes (both platforms)
/bin/ps aux | awk '$8 ~ /Z/'
```

### 1e. CPU Guards

Igor's OrbStack VM runs a two-layer CPU guard. Verify both layers are in place.

**Layer 1 — OrbStack Mac-side VM cap (hypervisor ceiling):** set from the Mac with `orb config set cpu <N>` or the OrbStack GUI. You cannot fully verify this from inside the VM — `nproc` shows how many cores are allocated. If it's less than the Mac's physical core count, the cap is set; otherwise trust documented config.

```bash
nproc  # cores allocated to the VM
```

**Layer 2 — In-VM watchdog:** `~/bin/cpu-watchdog.sh` polls `top` and attaches `cpulimit` to runaway processes.

```bash
pgrep -f 'bin/cpu-watchdog.sh$' >/dev/null && echo ok || echo MISSING
tail -1 /tmp/cpu-watchdog.log 2>/dev/null
```

Flag if the watchdog is **not running**. The boot hook lives in `~/.zshrc`, but it only fires once an interactive shell has started — if no shell has opened since reboot, or if the watchdog was manually killed, it will be missing. Recovery: run `setsid ~/bin/cpu-watchdog.sh &>/dev/null &`, or open any shell. If the script itself is missing, see `/machine-doctor guards` for the recovery template.

### Output Format

Present results as:

| Check      | Status           | Detail                       |
| ---------- | ---------------- | ---------------------------- |
| CPU        | ok / **high**    | List processes >20%          |
| Memory     | ok / **low**     | Available RAM                |
| Disk       | ok / **full**    | Usage %                      |
| Zombies    | ok / **found**   | Count                        |
| CPU guards | ok / **missing** | watchdog running, VM cap set |
| VM memory  | ok / **too big** | cap vs host RAM (snapshot)   |
| Sleep      | ok / **thermal** | thermal sleeps, 24h          |

If everything is clean, say so and stop. If problems found, offer to kill the offenders. If the same process class repeatedly shows up as a hog (e.g., multiple Claude/node processes summing to >80% of cores), also suggest running `/machine-doctor deep` for a CPU cap recommendation (Tier 3f in `doctor-deep.md`).

---

## Tier 2: Gas Town Shutdown (`/machine-doctor gastown`)

Gas Town is a multi-agent orchestration system that runs many Claude processes, a dolt database, and various supervisors. When it goes rogue, it can consume 400%+ CPU.

### 2a. Detect Gas Town

```bash
# Check for ANY Gas Town processes (agent argv, or the binary's name)
/bin/ps -eo pid=,args= | grep -e '[G]AS TOWN' -e '[g]astown'

# Check for gt workspace
ls ~/gt/rigs.json 2>/dev/null && echo "Gas Town workspace found at ~/gt"
```

If no Gas Town processes are found, report clean and stop.

### 2b. Graceful Shutdown

**You must run gt commands from the Gas Town workspace directory.**

```bash
cd ~/gt  # or wherever rigs.json lives

# Step 1: Emergency stop (freezes agents in place, preserves context)
gt estop --reason "doctor: system health"

# Step 2: Full shutdown with force
gt down --all --force --polecats

# Step 3: Verify
/bin/ps -eo pid=,args= | grep '[G]AS TOWN' || echo "All Gas Town processes stopped"
```

### 2c. Rogue Tmux Sockets (if processes survive)

Gas Town runs agents in tmux sessions on **separate sockets** — not the default socket. This is why `tmux list-sessions` won't show them and `gt down` may miss them.

```bash
# Find Gas Town tmux sockets
# Mac & Linux:
find /tmp/tmux-$(id -u) -type s -name "gt*" 2>/dev/null
```

For each socket found:

```bash
# List what's running on it
tmux -L <socket-name> list-sessions 2>&1

# Kill the entire tmux server on that socket
tmux -L <socket-name> kill-server
```

**Common socket names:** `gt`, `gt-<hash>` (e.g., `gt-3d766d`)

### 2d. Scorched Earth (if still alive)

If processes survive after killing tmux sockets, signal **only Gas Town's own
processes, by pid number, after reading the list**. Never pipe a pattern match
into `kill`: `pgrep -f` also matches the shell running it, a tmux server that
merely has the name in its argv (a lifeline), and every per-repo `dolt
sql-server` that `bd` runs for ordinary repos.

**Agents.** List them first. The comm filter drops lifelines — tmux servers are
stopped by socket in 2c, never by pid:

```bash
/bin/ps -eo pid=,ucomm=,args= | grep -e '[G]AS TOWN' -e '[g]astown' |
  awk '$2 !~ /^(tmux:?|sshd|tailscaled|etserver|etterminal|sh|init|systemd|launchd)$/'
```

Then, with the pids from that list:

```bash
kill -TERM <pid> [<pid> ...]   # graceful first
sleep 5                        # then re-run the listing above
kill -KILL <pid> [<pid> ...]   # only the pids still listed
```

**Dolt.** Classify each server by its working directory, the way `snapshot`
does. Only one under the Gas Town workspace is Gas Town's; a `.beads/` store
belongs to `bd` and a live Claude session may be using it
([`doctor-gascity.md`](./doctor-gascity.md) Step 4):

```bash
for pid in $(pgrep -x dolt); do
  cwd=$(readlink /proc/$pid/cwd 2>/dev/null || lsof -a -p $pid -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')
  case "$cwd" in
    */.beads/*)   echo "KEEP  $pid $cwd  (bd repo store)" ;;
    "$HOME"/gt/*) echo "GT    $pid $cwd" ;;
    *)            echo "ASK   $pid $cwd  (unknown scope)" ;;
  esac
done
```

`kill -TERM <pid>` the `GT` rows only (dolt shuts down cleanly on TERM). Leave
`KEEP` rows alone and show `ASK` rows to the user.

### 2e. Final Verification

```bash
/bin/ps -eo pid=,args= | grep -e '[G]AS TOWN' -e '[g]astown' || echo "Clean"
find /tmp/tmux-$(id -u) -type s -name "gt*" 2>/dev/null || echo "No rogue sockets"
```

Re-run the dolt loop from 2d: no `GT` row should remain. `KEEP` rows are
expected and are not a failure.

Report results. If anything survived, escalate to user — something unexpected is respawning them.

### Why Gas Town Is Hard to Kill

1. **Supervisor respawning** — the deacon/mayor restart killed agents. You must kill the supervisor first or use `gt estop` to freeze everything.
2. **Separate tmux sockets** — `gt` uses its own tmux socket (`gt-<hash>`), so standard `tmux list-sessions` won't see them.
3. **Orphan reparenting** — killed processes get reparented to the tmux server (PPID becomes the tmux server PID), making parent tracking difficult.

---

## Tier: Forensics (`/machine-doctor watch` / `report` / `at`)

Point-in-time tools cannot answer "why was the box slow twenty minutes ago" — the
evidence expires before anyone looks. The vendored `machine_doctor.py` records history
while it runs (SQLite samples + full-tree spike dumps under
`~/.local/state/machine-doctor/`) and answers retroactively:

```bash
~/.claude/skills/machine-doctor/tools/machine_doctor.py watch                 # 30s samples; spike -> full process tree dump
~/.claude/skills/machine-doctor/tools/machine_doctor.py report --since 6h     # who has been hot, grouped by comm
~/.claude/skills/machine-doctor/tools/machine_doctor.py at 07:16              # what was running then
~/.claude/skills/machine-doctor/tools/machine_doctor.py snapshot              # right now + generic leak checks
~/.claude/skills/machine-doctor/tools/machine_doctor.py mem                   # RSS by app with TOTAL (Tier 1b)
~/.claude/skills/machine-doctor/tools/machine_doctor.py servers               # dev servers: port, age, RSS+swap, branch served
~/.claude/skills/machine-doctor/tools/machine_doctor.py sleeps --since 24h    # macOS: why it slept, who asked for it
~/.claude/skills/machine-doctor/tools/machine_doctor.py crashes --since 7d    # macOS: programs that crashed (doctor-macos.md §8)
~/.claude/skills/machine-doctor/tools/machine_doctor.py overload              # macOS: overload emergencies, what was lowered (doctor-macos.md §9)
~/.claude/skills/machine-doctor/tools/machine_doctor.py sims [--prune]        # macOS: simulator wallpaper caches (doctor-macos.md §2)
~/.claude/skills/machine-doctor/tools/machine_doctor.py stale                 # macOS: login/launch items and privacy grants of deleted apps (doctor-macos.md §7)
~/.claude/skills/machine-doctor/tools/machine_doctor.py names                 # macOS: background items shown as uv, python3 or sh (doctor-macos.md §10)
~/.claude/skills/machine-doctor/tools/machine_doctor.py watch --prune-sims 10m  # also clear shut-down sims' wallpaper caches every 10 min
```

Linux and macOS both work. Linux reads `/proc`; macOS reads Mach CPU ticks,
`ps`, `top`, `sysctl` and `vm_stat`, and its memory column is the **footprint**
(labelled `MEM`), not RSS.

Key behaviors:

- **On-demand only** — no daemon, zero idle cost. Start `watch` at session start (or hand
  it to a Monitor); it prints only on state transitions, so silence means no change.
- **An empty window is not a quiet box.** If `report`/`at` find no samples, they say so
  and exit 1 — never treat that as "nothing happened".
- **Heat is recorded every sample** (macOS `notifyutil -g com.apple.system.thermalpressurelevel`:
  0 nominal, 1 moderate, 2 heavy, 3 trapping, 4 sleeping). It rises long before
  `pmset -g therm` records any speed limit, which on Apple Silicon often never
  appears even on the way to a thermal emergency sleep.
- **`--alert-cmd '<cmd>'` warns a human**: the alert text goes to `<cmd>` on stdin
  for heat (≥ moderate), critical memory, or the data volume under 20 GB free.
  A new or worsening hazard alerts at once, a known one every 30 min, then once
  on recovery; a failed send retries next sample. **`--hold 3m` (default)**: heat
  and critical memory count only once that long has passed since they first
  appeared (a clear gap under 60 s does not restart the clock, so flapping heat
  still alerts), and
  "recovered" goes out only after everything has been clear that long, so
  pressure flapping every minute stays quiet. Low disk skips the hold and alerts
  on the first sample. `--hold 0s` restores instant alerts. After a sleep, thermal
  emergency sleeps it missed are posted too. CPU and swap spikes only dump,
  never alert — builds cause them all day. Any stdin-reading command works,
  e.g. `--alert-cmd 'terminal-notifier -title machine-doctor'` or a chat CLI.
- **On macOS it records every crash** within one sample, keeps it 90 days and logs one
  line per program; `report` and `crashes` show them. A crash never goes to
  `--alert-cmd`: that would replace macOS's crash pop-up with another one.
- **On a Mac with `~/.config/machine-doctor/overload.toml`** a full processor together
  with a slow or silent Infinitary is an emergency: `watch` tells the person once and
  lowers the priority of agents' work until it is over (doctor-macos.md §9).
- **Interval CPU%, not lifetime averages** — a long-lived process that starts spinning
  shows up immediately.
- Spike triggers (any proc >300% CPU; idle <25% or swap-out sustained 2 samples;
  MemAvailable <10%; macOS pressure critical; macOS thermal pressure ≥ moderate) write a full redacted process tree to `spikes/`; samples keep 7 days,
  dumps keep the newest 50.

### Gas City profile (`/machine-doctor gascity`)

Gas City (`gc`) is a different product from Gas Town (`gt`) — different binary, different
socket naming, different teardown. The Gas Town tier does not cover it.

`gc` leaves side-processes that reparent to PID 1 and **outlive its own teardown commands**,
and `gc cities` cannot see them — it reports "No cities registered" while a managed-dolt
watchdog and a per-city tmux server are still up. A read-only `gc doctor` is enough to
create one.

Diagnose with the vendored tool rather than by eye — it separates city-scoped leaks from
`.beads/` repo servers that `bd` legitimately starts on demand:

```bash
~/.claude/skills/machine-doctor/tools/machine_doctor.py snapshot --profile gascity   # exits nonzero on a leak
```

**The runbook lives in a separate file to keep SKILL.md lean.** When the user invokes
`/machine-doctor gascity` — or Tier 1a shows `gc`/`dolt` processes on a box where
no city should be running — Read [`doctor-gascity.md`](./doctor-gascity.md) for the
shutdown order, orphaned-tmux cleanup, the credentials-in-argv exposure, what _not_ to
kill, and the gotchas (`ps` alias, self-matching `pkill`, load-average vs CPU-idle).

---

## Tier: Tripwire (`/machine-doctor tripwire`)

For "does anything look fishy?", "are we under attack?" or "what changed here?".
`machine_doctor.py tripwire snapshot` records what starts by itself, the ways in, open ports
and protection settings, and shows what changed since the list a person accepted. It only
reads the system: no fixes, no alerts, no schedule.

Read [`doctor-tripwire.md`](./doctor-tripwire.md) before running it: it has the commands,
how to accept a change, and what the tripwire can't see. "No change" is not "safe".

---

## Tier: Guards (`/machine-doctor guards`)

Set up or verify the two-layer CPU guard for Igor's OrbStack Linux VM. Layer 1 is a Mac-side hypervisor cap (`orb config set cpu <N>`). Layer 2 is an in-VM reactive watchdog (`cpu-watchdog.sh` from [idvorkin/Settings](https://github.com/idvorkin/Settings/blob/main/shared/cpu-watchdog.sh)) that attaches `cpulimit` to runaway processes.

**This tier lives in a separate file to keep SKILL.md lean.** When the user invokes `/machine-doctor guards`, or when Tier 1e reports the guards as missing, Read [`doctor-guards.md`](./doctor-guards.md) in this directory for the full runbook — why the canonical `systemd-run --scope` approach doesn't work on OrbStack, Layer 1 / Layer 2 setup recipes, the `~/.zshrc` boot hook, the smoke test, and caveats.

---

## Tier: macOS Networking (`/machine-doctor network`)

For network failures on a Mac, including Claude Code API lookup failures while other
sites work, read [doctor-network.md](./doctor-network.md). It covers the read-only
`tools/network_doctor.py` diagnostic, local DNS cache recovery, sandbox restrictions,
and verification after repair. Route networking complaints here after platform
detection, even when the user does not name this tier.

---

## Tier: macOS (`/machine-doctor mac`, `/machine-doctor sleeps`)

A Mac fails differently: memory pressure hides in the compressor, a dev VM can be
allowed most of the host's RAM, `/` is not the disk that fills, and a Mac can be
put to sleep through `caffeinate`.

**The runbook lives in a separate file to keep SKILL.md lean.** When the host is
a Mac and `snapshot` flags memory, a VM cap, the Data volume, thermal limits or
sleeps — or the user says the Mac is laggy or keeps sleeping — Read
[`doctor-macos.md`](./doctor-macos.md) for reading pressure/footprint correctly,
finding the container behind a busy VM, handing guest memory back
(`drop_caches` + `compact_memory`), quitting apps under pressure, safe cache
cleanup, caffeinate modes, and catching the process behind a forced sleep with
`tools/sleep-catcher.sh`.

---

## Tier 3: Deep Probe (`/machine-doctor deep`)

**This tier lives in a separate file to keep SKILL.md lean.** When the user invokes
`/machine-doctor deep`, or Tier 1 suggests a CPU cap, Read
[`doctor-deep.md`](./doctor-deep.md) for stale git locks (3a), orphaned worktrees
(3b), stale dev servers (3c), MCP servers (3d), hung npm/node (3e) and the CPU cap
recommendation per environment (3f).

---

## Safety Rules

- **Never kill processes without reporting what they are first.** Show the user what you found and ask before killing (except Gas Town when explicitly requested).
- **Never remove git locks without checking lsof.** A held lock means a process is actively using it.
- **Never prune worktrees with uncommitted changes.** Report and let the user decide.
- **Prefer graceful shutdown over kill -9.** Escalate TERM → INT → KILL, checking between steps; some servers (jekyll) only honor INT.
