# Harden Telegram — design reference

> **Loaded on demand** from the [`harden-telegram`](./SKILL.md) skill. SKILL.md is the operator runbook; this file says why the bridge is built this way and what it guarantees.

Read this before:

- changing `telegram_bot.py` or `server.ts` where it touches the queue, the socket, the singleton or the reactions;
- designing a similar durable bridge;
- debugging a failure the doctor doesn't recognize: the invariants below say what _should_ be true.

---

## The problem the split solves

Telegram's Bot API has no message-history endpoint. Once `getUpdates` returns a batch and the poller advances its cursor, those messages are gone. A poller living inside the MCP server would die with every Claude restart and lose whatever arrived meanwhile. So **who polls Telegram** is a separate process from **who talks to Claude**.

```
Telegram API
    │
    ▼
┌────────────────────────────────────────┐
│  telegram_bot.py  (persistent)         │
│  • Owns getUpdates forever             │
│  • Writes every event → inbound.db     │
│  • Singleton via PID + flock           │
│  • Survives Claude restarts            │
└────────┬───────────────┬───────────────┘
         │ SQLite WAL    │ bot.sock (wakeup)
         │ (durable)     │ (bare "\n")
┌────────▼───────────────▼───────────────┐
│  server.ts  (ephemeral)                │
│  • Reads undelivered rows              │
│  • Emits MCP notifications             │
│  • Dies with the Claude session        │
│  • Never polls Telegram                │
└────────────────┬───────────────────────┘
                 ▼
             Claude Code
```

---

## Durability contract

**At-least-once delivery.** If `server.ts` crashes after sending the MCP notification but before committing `delivered=1`, the row is re-delivered on the next catch-up pass. A duplicate beats a lost message, and `message_id` in the meta lets Claude dedupe. Exactly-once would need a transaction spanning the SQLite write and Telegram's cursor, which the Bot API doesn't offer.

**The Telegram cursor can run ahead of SQLite.** python-telegram-bot queues updates in memory and confirms them on its next `getUpdates`, while the handlers work through the queue one at a time. So the bot retries a failed INSERT until it lands, and on SIGTERM it drops the current download and saves what is queued. Only a SIGKILL or a crash with updates still queued loses them.

| Event                                     | Messages in flight                                | Recovery                                                                                                                 |
| ----------------------------------------- | ------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------ |
| Claude restart, MCP disconnect            | Queued in `inbound.db` with `delivered=0`         | `server.ts` catches up on reconnect via `SELECT WHERE delivered=0`                                                       |
| `server.ts` crash                         | Same                                              | Same                                                                                                                     |
| `telegram_bot.py` crash                   | Updates queued in memory                          | SIGTERM: saved before exit. SIGKILL or crash: lost if already confirmed, re-sent otherwise                               |
| OS crash, power loss                      | Rows in the WAL but not checkpointed              | SQLite replays the WAL on next open. Writes that hadn't synced are lost; `PRAGMA synchronous=FULL` would cost throughput |
| Plugin auto-update overwrites `server.ts` | Queue keeps filling; Claude stops seeing messages | The doctor flags the source/plugin hash drift; redeploy per SKILL.md Tier 2a                                             |

---

## Why SQLite WAL + Unix socket

**SQLite WAL is the queue.** One writer and one reader on one host don't justify a broker to supervise and patch.

- `PRAGMA journal_mode=WAL`: the bot's INSERT doesn't block the bridge's SELECT.
- `PRAGMA busy_timeout=5000` on both connections: the bot's INSERT and the bridge's `delivered=1` UPDATE resolve without `SQLITE_BUSY`.
- `BEGIN IMMEDIATE` for both writes: lock conflicts surface at `BEGIN`, not at `COMMIT`.

**The Unix socket (`bot.sock`) is only a wakeup.** After each commit the bot writes a bare `\n` to every connected client, and `server.ts` treats it as "re-query the DB". Row content is never on the socket. If the socket dies, `server.ts` polls every 2 s: slower, but nothing is lost. The push exists because a 2 s poll feels laggy and a tight poll burns CPU.

---

## Singleton via `flock` + PID file

Two processes calling `getUpdates` on one token is a 409 loop, so:

1. `open(bot.pid, 'w+')` and `fcntl.flock(fd, LOCK_EX | LOCK_NB)`.
2. If the lock fails, another instance owns it: exit cleanly.
3. Otherwise write the PID and hold the lock for the process lifetime.

`flock` is the real guard; the PID file is advisory. The kernel releases the lock however the process dies, so there is no stale-lock cleanup, which a PID file alone would need.

**A hard crash leaves `bot.sock` on disk.** On startup the bot tries to `connect()` to it; if nobody is listening, it `unlink()`s the file before `bind()`ing its own.

---

## 409 Conflict retry

On a 409, or when polling cannot start at all, the bot backs off (1, 2, 4, 8, 16, 30, 30, … s) and retries forever. Five healthy minutes reset the backoff. Telegram drops the stale poller on its own, usually within 60 seconds. SKILL.md lists what a persistent second poller can be.

**The retry loop must never kill by process name.** Every session's bridge is a `bun … server.ts` with the same name and cwd, so a name-based kill takes down Claude's live MCP bridge. Let Telegram's timeout resolve the conflict.

---

## Reactions as a liveness signal

| Reaction | Stamped by        | Proves                                                         |
| -------- | ----------------- | -------------------------------------------------------------- |
| 👀       | `telegram_bot.py` | Message received, passed the allowlist gate, written to SQLite |
| 🫡       | `server.ts`       | Row read from SQLite, MCP notification emitted to Claude       |

Only 👀 means `server.ts` never picked it up. Only 🫡 shouldn't happen.

- **Only whitelisted emoji work** for free-tier bots; ✅ returns `400 REACTION_INVALID`. The list is in SKILL.md, Tier 3.
- **A new reaction replaces the old one.** For `permission_reply` rows the bot stamps ✔️ or ✖️ (the y/n outcome) instead of 👀, and `server.ts:deliverRow` must not stamp 🫡 over it: it reacts only when `row.message_type === 'message'`.

---

## Invariants

- Exactly one `telegram_bot.py` per bot token per host (`flock` enforces it per base dir).
- `inbound.db.delivered` is monotonic: once 1, never back to 0.
- `telegram_bot.py` only writes `delivered=0` on INSERT. It reads the column once, at startup, to release rows whose download was cut off.
- `server.ts` never inserts rows; it reads them and UPDATEs `delivered=1` and `delivered_to`.
- `server.ts` delivers nothing until the client has sent `initialized` and had a few seconds to register its channel handler. Earlier notifications are dropped by the client but marked delivered here.
- A row with a file id but neither a path nor an error is still downloading. `server.ts` skips it (for at most 10 minutes), because it never re-reads a delivered row.
- `assertSendable` runs before any file upload. `ATTACHMENTS_DIR` is in its allowlist; `STATE_DIR` (the credential store) is not. `download_attachment` therefore writes under `ATTACHMENTS_DIR/inbox/`, so `reply(files=…)` can send the file back.
- A wakeup that arrives during `catchup()` sets `pendingCatchup`, and the running pass queries again before returning. Without it, a row inserted mid-pass waits for the next wakeup.
- A permission reply that `server.ts`'s regex doesn't re-match is delivered as a regular message with a hex-dump log, never dropped. Storing the parsed groups in their own columns would remove the double match.
- `requires-python = ">=3.11,<3.14"`, and an explicit `await _post_init(app)` between `initialize()` and `start()`: see SKILL.md, "When changing the code".

Access policy, credentials and unattended sends: [`server/runtime-safety.md`](./server/runtime-safety.md).
