---
name: harden-telegram
description: Diagnose and recover the two-process Telegram MCP chain — run the doctor, hot-redeploy server.ts, reload plugins without bouncing MCP, restart telegram_bot.py, and walk through known failure modes. Use when Telegram stops working mid-session, messages aren't arriving, or the bot is silent.
allowed-tools: Bash, Read, Glob, Grep, CronCreate, CronDelete
---

# Harden Telegram

Diagnose and repair the two-process Telegram MCP channel.

| Invocation                | Scope                                                                              |
| ------------------------- | ---------------------------------------------------------------------------------- |
| `/harden-telegram doctor` | Health check. Green: say so and stop                                               |
| `/harden-telegram reload` | Redeploy `server.ts`, respawn the bridge, or restart the bot                       |
| `/harden-telegram deep`   | Known failure modes, for when the doctor is clean but the channel still misbehaves |

**If the channel died in the middle of a session, start at [Recovery protocol](#recovery-protocol): tell Igor first, then diagnose.**

## How the chain works

`Telegram → telegram_bot.py → inbound.db → bot.sock wakeup → server.ts → MCP → Claude`

- **`telegram_bot.py`** is the persistent Python poller. It owns `getUpdates`, writes every event to `inbound.db` (SQLite WAL), survives Claude restarts, and is a singleton through `flock`. It reacts 👀 on each message.
- **`server.ts`** is the bun MCP bridge. It reads undelivered rows, emits MCP notifications and dies with its Claude session. It reacts 🫡 on delivery.

Both reactions on a message mean both halves ran; only 👀 means the bridge never picked it up. [`design.md`](./design.md) has the durability contract, socket and lock semantics, and invariants; read it before changing either process.

This skill only helps on machines running that two-process setup. Without a `telegram_bot.py` alongside `server.ts`, the doctor reports the whole chain as missing.

## Paths and settings

| What                       | Path                                                                                            |
| -------------------------- | ----------------------------------------------------------------------------------------------- |
| Doctor and direct send     | `~/.claude/skills/harden-telegram/tools/telegram_debug.py`                                      |
| Plugin-reload watchdog     | `~/.claude/skills/harden-telegram/tools/watchdog.py`                                            |
| Canonical source to deploy | `~/.claude/skills/harden-telegram/server/` (`server.ts`, `telegram_bot.py`, `hooks/`, `tests/`) |
| Runtime state              | `~/larry-telegram/` (`bot.pid`, `bot.sock`, `inbound.db`, `server.log`, `attachments/`)         |

Run the Python tools directly, by path: they are `uv run` scripts, and a `python3` prefix fails on missing `typer`. `telegram_debug.py paths` prints every path the tool resolved; `--help` lists the subcommands (`doctor`, `paths`, `direct-send`, `send-reply`, `react`, `undelivered`).

- **`LARRY_TELEGRAM_DIR`**: runtime state directory; default `~/larry-telegram/`. The bot reads it too.
- **`TELEGRAM_SOURCE_DIR`**: where `server.ts` + `telegram_bot.py` are deployed from; default this skill's `server/`. Set it to deploy from another checkout. **The default exists only in Python**: in a shell, an unset variable expands to nothing, so the snippets below set `SRC` first.
- **`TELEGRAM_ALERT_CHAT_ID`**: the only default destination for `direct-send`. It must be a positive (private-chat) id listed in `allowFrom` in `~/.claude/channels/telegram/access.json`, with `dmPolicy` not `disabled`. Export it in the environment that launches Claude and the watchdog.
- **`TELEGRAM_BRIDGE_FORCE=1`**: starts the bridge in a session that never asked for the channel. For manual runs, tests and non-Claude MCP hosts only. Never set it in a shell that launches Claude sessions.

## Safety rules

- **Never `pkill -f 'bun.*server.ts'`.** It also kills bridges owned by other Claude sessions. Kill one bridge, by the PID the doctor gives, and pair every kill with a `/reload-plugins` dispatched from a background shell.
- **Never `pkill -f telegram_bot.py`.** It also matches pytest runs, editors, and bots on other base dirs, and nothing respawns the bot.
- **Never deploy `server.ts` by symlink.** bun resolves imports from the real path and fails with `Cannot find module '@modelcontextprotocol/sdk'`. Use `cp`.
- **Never edit the Telegram bot token or `access.json` from this skill.** Those are the credential store; `/telegram:configure` and `/telegram:access` edit them.
- **Tests that signal processes must mock their subprocess/OS calls**, or they SIGTERM the live bridge. See [`../../CLAUDE.md`](../../CLAUDE.md) §"Process-Signaling Safety".
- **Whatever watches Telegram must not depend on Telegram's MCP bridge.** Alerts go through `direct-send`, never the MCP `reply` tool.

## Recovery protocol

Any one of these means MCP is down; don't wait for a second:

- a system reminder says `plugin:telegram:telegram` has disconnected;
- `mcp__plugin_telegram_telegram__reply` or its siblings are gone from the tool list;
- a reply call returns "tool not available" or a transport error;
- the doctor shows any red section.

1. **Tell Igor first, before diagnosing.** Silent recovery looks the same to him as a crash.

   ```bash
   ~/.claude/skills/harden-telegram/tools/telegram_debug.py \
     direct-send "⚠️ Larry: Telegram MCP down. Starting recovery."
   ```

   Exit 1 with `no chat_id` means `TELEGRAM_ALERT_CHAT_ID` isn't exported here: rerun with `--chat-id <id from access.json allowFrom>` and fix the variable afterwards.

2. **Diagnose** with `telegram_debug.py doctor`.
3. **Repair** with Tier 2.
4. **Report the outcome**, again by `direct-send`: `"✅ Recovered — <what was fixed>"`, or `"❌ Still broken — <details>"` plus a timestamped line in `/tmp/larry_telegram_recovery.log`.
5. **Verify with a normal MCP `reply`.** A message arriving without the `[direct-send]` tag proves MCP is back.

### Direct send

`telegram_debug.py direct-send "..."` posts straight to the Bot API. It needs only the token (`~/.claude/channels/telegram/.env`) and the network, so it works when `server.ts` is dead.

- With no `--chat-id`, it goes to `TELEGRAM_ALERT_CHAT_ID`, re-checked against the live access policy on every send. If that is unset or unauthorized it exits 1; there is **no** fallback to the latest inbound chat. The doctor's `CONFIG` section says whether the default is usable, so fix a warning there before you need it.
- Every message is prefixed `[direct-send]`, which tells Igor MCP was down when it landed. **Do not remove the tag.**

---

## Tier 1: Doctor

```bash
~/.claude/skills/harden-telegram/tools/telegram_debug.py doctor
```

It runs every check, prints ✅/⚠️/❌ per section, tails `server.log`, compares source and deployed hashes, and exits nonzero on failure. Read it top to bottom. All green: stop. Red: Tier 2 to redeploy, Tier 3 for known failures.

New checks go in `telegram_debug.py doctor`, not in this file: this file says when to diagnose and how to recover ([`../../CLAUDE.md`](../../CLAUDE.md) §"Diagnostics: Code Over Prose").

**DELIVERY: did the message reach this session?** Every Claude session with a live bridge polls the same `inbound.db`, and whichever wakes first claims the row, so `delivered = 1` doesn't mean this session saw it.

- ❌ `delivery race: N competing bridges`: more than one bridge is live, and messages are being lost to other sessions.
- ❌ `recent inbound delivered to foreign session(s)`: one of the last 10 delivered rows, under an hour old, went to a bridge outside this session.
- A note that attribution was skipped means the DB has no `delivered_to` column; restarting `telegram_bot.py` adds it.

Each bridge stamps `inbound.delivered_to` with its `CLAUDE_CODE_SESSION_ID`, or `hostname:pid:starttime` when that is missing.

**POLLING: is the bot hearing Telegram?** A live pid and socket don't prove it. The bot stamps `poll.ok` after every successful `getUpdates`.

- ❌ `last successful getUpdates … ago`: nothing for 5 minutes. Restart the bot (see [409 Conflict](#409-conflict) for how to stop it).
- ❌ `N 409 Conflicts in the last hour`: another program is polling with this token. Find it, same section.

**CHANNEL GATE: which sessions may start a bridge?** The plugin is enabled user-wide, so every `claude` process on the box tries to spawn one, including `claude -p` one-liners and agent role sessions; `enabledPlugins: false` in a session's `--settings` does not stop it. `server.ts` therefore exits before touching the token or `inbound.db` unless its nearest `claude` ancestor was launched with a `--channels` value containing `telegram`.

- ❌ `gate MISSING from <plugin path>`: the deployed copy is upstream's, usually after a plugin auto-update. Redeploy (Tier 2a).
- ❌ `ungated bridge pid=N (claude=M)`: it started before the gate was deployed and is still taking rows. `kill -TERM N`.
- Two sessions both launched with `--channels telegram` still race; only `DELIVERY` catches that.
- Where `/proc` can't be read (macOS, Windows) the gate lets every bridge start.

**SESSION** is ❌ when this Claude was launched without `--channels plugin:telegram@claude-plugins-official`: inbound can never surface here. Relaunch as the hint says. An intentionally send-only session can ignore this one red.

**On macOS** the doctor falls back to `ps` and `lsof`. `bridge checks unsupported on this OS` means those sections are unchecked, not healthy.

---

## Tier 2: Reload

### 2a. Deploy `server.ts`

```bash
# The active plugin directory (the file has a v1 and a v2 shape; v2 nests under "plugins"):
DEST=$(python3 -c "import json,pathlib;d=json.load(open(pathlib.Path.home()/'.claude/plugins/installed_plugins.json'));p=d.get('plugins',d);print(p['telegram@claude-plugins-official'][0]['installPath'])")
SRC="${TELEGRAM_SOURCE_DIR:-$HOME/.claude/skills/harden-telegram/server}"
test -f "$SRC/server.ts" || echo "no server.ts in $SRC — set TELEGRAM_SOURCE_DIR"

cp "$DEST/server.ts" "$DEST/server.ts.backup-$(date +%Y%m%d-%H%M%S)"
cp "$SRC/server.ts" "$DEST/server.ts"
cmp -s "$SRC/server.ts" "$DEST/server.ts" && echo deployed
```

New sessions pick it up at once. The running bridge keeps the old code until you do 2b.

### 2b. Respawn this session's bridge

`/reload-plugins` re-reads plugin config but leaves running MCP servers alone, so kill the bridge first; the reload then respawns it from the plugin cache.

```bash
~/.claude/skills/harden-telegram/tools/telegram_debug.py doctor   # SERVER.TS line: pid=<n> (claude=<your-claude-pid>)
kill -TERM <pid-from-doctor>
# then reload, 2c
```

- **Trust the doctor's label** (`ours` / `other-session` / `orphaned`), never age or count: several bridges on one machine are normal.
- **In the same parallel batch as the kill, create a polling cron**: `CronCreate` at `*/1 * * * *` running `telegram_debug.py undelivered`. The respawn takes 3–4 minutes, and messages arriving then can go to another session's bridge. Delete the cron once an untagged MCP reply gets through. `undelivered` shows only rows the access gate allowed, so it can't surface a stranger's text.

### 2c. Reload from a background shell, NEVER the foreground

The watchdog sends `Escape` to your pane before `/reload-plugins`; run in the foreground, that cancels your own turn.

```bash
uv run ~/.claude/skills/harden-telegram/tools/watchdog.py reload \
  2>/tmp/watchdog_reload.log &
disown
```

Result: `cat /tmp/watchdog_reload.log`. Flags: `--pane %N` (target pane), `--pid <n>` (find the pane from a bun pid), `-m "message"` (text to send after the reload lands).

Leave `--pane` off and let it find your pane by walking the parent processes. **Never fill it from `tmux display-message -p '#{pane_id}'`**: in a backgrounded shell that can return another session's pane.

### 2d. Start `telegram_bot.py`

Nothing respawns the bot for you. Its lock makes this safe to run when it is already alive.

```bash
SRC="${TELEGRAM_SOURCE_DIR:-$HOME/.claude/skills/harden-telegram/server}"
test -x "$SRC/telegram_bot.py" || echo "no telegram_bot.py in $SRC — set TELEGRAM_SOURCE_DIR"
nohup "$SRC/telegram_bot.py" \
  --base-dir "${LARRY_TELEGRAM_DIR:-$HOME/larry-telegram}" \
  >>"${LARRY_TELEGRAM_DIR:-$HOME/larry-telegram}/startup.log" 2>&1 &
disown
```

Verify with the doctor.

### 2e. Full restart

Exit the Claude session and relaunch with your usual launcher. It should start `telegram_bot.py` before Claude, then let Claude spawn `server.ts` from the plugin cache.

---

## Tier 3: Known failure modes

### Messages reach the bot but not Claude

**Symptom:** `inbound.db` has rows with `delivered = 0` and Claude sees nothing.

1. Doctor: does `bot.sock` accept connections, and is `server.ts` running?
2. `server.ts` dead: `/reload-plugins` alone may not respawn it; do 2b.
3. `server.ts` alive but not delivering: look for `[mcp]` errors in `server.log`. Without `bot.sock` it polls every 2 s.

### Another session got the message

**Symptom:** the row says `delivered = 1` but the session Igor was talking to never saw it, or several sessions talk on Telegram.

Read `CHANNEL GATE`. `gate MISSING`: redeploy (2a). `ungated bridge pid=N`: `kill -TERM N`. Both green: two sessions were launched with `--channels telegram`; see `DELIVERY`.

### A plugin update overwrote `server.ts`

**Symptom:** 🫡 stops and `server.ts` doesn't connect to `bot.sock`, often with 409s. Marketplace updates happen silently and replace the cache with the upstream copy. The doctor shows hash drift. Redeploy (2a).

### 409 Conflict

**Cause:** two pollers on one bot token. A transient 409 clears by itself: the bot backs off and Telegram drops the stale poller. A crashed bot can't cause it, because the lock is released when the process dies. If it persists, the second poller is one of:

- a `telegram_bot.py` started with a different `--base-dir` / `LARRY_TELEGRAM_DIR`, which has its own lock;
- an upstream `server.ts` that polls Telegram itself (`gate MISSING`; redeploy, 2a);
- another agent CLI that loads Claude Code's plugins and starts the marketplace copy, which has no gate and polls Telegram itself. Look for `bun` with a cwd under `plugins/marketplaces/`, then stop the agent that owns it;
- another machine using the same token.

Stop this chain's bot by its lock-file pid, then start it again (2d):

```bash
BASE="${LARRY_TELEGRAM_DIR:-$HOME/larry-telegram}"
PID="$(cat "$BASE/bot.pid")"
# Only signal it if that pid really is the bot (guards against pid reuse):
/bin/ps -ww -o command= -p "$PID" | grep -q 'telegram_bot\.py' && kill -TERM "$PID"
# It saves the messages it already took from Telegram before exiting (up to ~30 s).
# Starting the new one sooner fails on the lock:
while kill -0 "$PID" 2>/dev/null; do sleep 1; done
# List — do not kill — any other poller; inspect each line before acting:
pgrep -fl 'telegram_bot\.py'
```

A leftover line that is a real second bot, not a pytest run or an editor, gets `kill -TERM <that pid>`.

### `REACTION_INVALID`

Telegram's free-tier bots can only react with a fixed set. ✅ and 🦝 are not in it; `👀 🫡 👍 👎 🔥 🎉 🤝 ❤️ 😁 🤔 🤩 🙏 👌 🏆 💯 ⚡` are. Full list: https://core.telegram.org/bots/api#reactiontypeemoji. `telegram_debug.py react` rejects anything outside it before calling the API.

### The hash check keeps undoing a debug build

A debug `server.ts` copied into the plugin cache reads as drift, and a watchdog's default recovery redeploys the source over it mid-debug. Tell the watchdog prompt "hash drift is expected, do not recover" for the duration, and copy the real source back (2a) when done.

### When changing the code

| Symptom                                                       | Cause and fix                                                                                                                                                                                       |
| ------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Bot runs but no `bot.sock`, no DB, no `polling as @...`       | `post_init` fires only from `run_polling()` / `run_webhook()`. In a manual lifecycle, `await _post_init(app)` between `initialize()` and `start()`.                                                 |
| `reaction failed: unhashable type: 'dict'`                    | Pass `telegram.ReactionTypeEmoji(emoji="X")` to `set_message_reaction()`, not a raw dict.                                                                                                           |
| Missing `telegram` module, or a crash at import               | uv picked Python 3.14, which `python-telegram-bot` has no wheels for. Keep `requires-python = ">=3.11,<3.14"`.                                                                                      |
| A permission reply (`y abcde`) shows 🫡 instead of ✔️/✖️      | A new reaction replaces the old one. `deliverRow` must stamp 🫡 only when `row.message_type === 'message'`.                                                                                         |
| `sqlite3` shows column values that the consumer reads as NULL | The producer notified between its INSERT and a later UPDATE, and the consumer never re-reads. Notify only after all columns are committed. Check that ordering before suspecting SQLite or the ORM. |
