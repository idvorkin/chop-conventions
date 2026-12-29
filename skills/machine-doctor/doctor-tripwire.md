# Tripwire: what changed on this machine?

_Loaded on demand from [`SKILL.md`](./SKILL.md), tier `/machine-doctor tripwire`._

For "are we under attack?" or "what changed here?", on Linux and macOS. It lists what is
on the machine now, compares that with a list a person accepted, and shows the difference:

```bash
TRIP="$HOME/.claude/skills/machine-doctor/tools/machine_doctor.py tripwire"
$TRIP snapshot                        # record now, show what changed; the first run makes the accepted list
$TRIP diff                            # the last snapshot against the accepted list; exit 1 on a change
$TRIP accept '<id>' --why '<reason>'  # expected; quote the id, diff prints it
$TRIP status --all                    # every item, who accepted it and why
```

| Area             | Linux                                                                        | macOS                                                       |
| ---------------- | ---------------------------------------------------------------------------- | ----------------------------------------------------------- |
| Starts by itself | systemd units and timers, cron, `/etc/rc*`, shell files                      | LaunchAgents, LaunchDaemons, login items, cron, shell files |
| Ways in          | SSH keys, users with a shell, root-capable groups, sudo, sshd                | the same, plus remote login and screen sharing              |
| Open ports       | TCP: port, who can reach it (local, tailnet, one network, everyone), program | the same                                                    |
| Protection       | ufw, nft, automatic updates                                                  | firewall, FileVault, Gatekeeper, SIP                        |

- **It only reads.** It stops, blocks and deletes nothing, needs no root, makes no network
  call and sends no alert. Nothing runs it on a schedule. Do the same when you use it:
  show the user what changed and let them decide. On macOS, reading login items can bring
  up a permission question about System Events the first time.
- **It is a tripwire for clumsy or common attacks.** An intruder with root can hide from it,
  and one with the user's account can edit its list. "No change" is not "safe".
- **The first snapshot trusts what is there**, marked "not reviewed". Read `status --all`
  once with the user; something bad from before is on that list. A check that never worked before
  gets the same treatment the first time it does: "first reading of …: N items accepted, not
  reviewed". A Mac's list saved with 0 ports by the first version counts as never read.
- **Read the "couldn't read" lines aloud.** Without root that covers sudo rules, firewall rules,
  other users' keys and cron jobs, and programs behind other users' ports.
- **Port numbers the system picks are left out.** A program that asks for "any port" gets a new
  number at each start (macOS 49152 and up; Linux: `net.ipv4.ip_local_port_range`). Those ports are
  one item per program and reach, with a count. One more such port of the same program with the
  same reach is not reported. If the program isn't readable, the number stays, unless the port
  closed while the check ran: then it is left out. On a Mac this covers the ports from 32768 up
  that OrbStack opens for its Linux machines too, because Linux picked those numbers. Their item
  names OrbStack, not the program in the machine.
- **On macOS 27 the port list comes from `nettop`.** There `netstat` exits cleanly but prints
  nothing when a program with an ad hoc signature started it, such as Homebrew's or uv's Python.
  Apple's `nettop` still lists every port, those of system programs (remote login, screen sharing)
  included. Only if `nettop` fails too does the tripwire say it couldn't read the open ports; it
  then lists the ports of your own programs, from `lsof`.
- **Accept only what someone can explain**, never a whole list to make it quiet. Ports
  on a dev machine come and go all day; "in N of the last M snapshots" shows which are noise.
- **Not covered**: a program swapped behind an unchanged start-up item, files that a shell file
  loads, systemd units shipped by packages, UDP, Tailscale SSH, and anything that came and
  went between two snapshots.
- **The list stays on this machine** (`~/.local/state/machine-doctor/tripwire.json`, mode 600).
  It holds fingerprints and hashes, never keys or file contents, but it does name users, key
  comments and programs: don't paste it into an issue or a PR.
