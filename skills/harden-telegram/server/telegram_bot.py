#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = [
#   "python-telegram-bot>=20.7",
#   "aiosqlite>=0.19",
# ]
# ///
# ^ 3.14 is excluded: python-telegram-bot doesn't yet support cpython 3.14.
#   Host default is 3.14, so an unpinned `>=3.11` picks the wrong interpreter.
#   uv resolves this to 3.12 automatically with the upper bound set.
# pyright: reportMissingImports=false
# ^ deps live in the PEP-723 script block above; Pyright can't see uv's ephemeral venv.
"""
telegram_bot.py — persistent Telegram poller.

Splits with server.ts: this process owns getUpdates and writes all inbound
events to SQLite; server.ts reads from SQLite and delivers to Claude via MCP.

See: docs/superpowers/specs/2026-04-12-telegram-two-process-design.md
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import datetime as _dt
import fcntl
import json
import os
import re
import secrets
import signal
import sqlite3
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import threading
    from collections.abc import AsyncGenerator, Callable, Coroutine

    from telegram import Update
    from telegram.ext import Application, ContextTypes

# Imported eagerly (not lazy) so the reaction call sites have the class
# available. Tiny import cost, major correctness win — passing a dict here
# instead of a ReactionType instance fails with "unhashable type: 'dict'"
# because python-telegram-bot hashes reactions internally for deduplication.
try:
    from telegram import ReactionTypeEmoji
except Exception:  # pragma: no cover — only triggers if telegram isn't installed
    ReactionTypeEmoji = None


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS inbound (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    message_id TEXT,
    user_id TEXT,
    username TEXT,
    message_type TEXT NOT NULL DEFAULT 'message',
    text TEXT,
    attachment_kind TEXT,
    attachment_path TEXT,
    attachment_file_id TEXT,
    attachment_size INTEGER,
    attachment_mime TEXT,
    attachment_name TEXT,
    callback_data TEXT,
    gate_action TEXT NOT NULL,
    delivered INTEGER DEFAULT 0,
    error TEXT,
    delivered_to TEXT
);

CREATE INDEX IF NOT EXISTS idx_inbound_undelivered ON inbound(delivered, id) WHERE delivered = 0;
CREATE INDEX IF NOT EXISTS idx_inbound_ts ON inbound(ts);
"""

# Columns added after the original CREATE TABLE shipped. "CREATE TABLE IF NOT
# EXISTS" is a no-op on existing DBs, so every later column also needs an
# idempotent guarded ALTER applied at startup. Keep SCHEMA above in sync so
# fresh DBs and migrated DBs converge on the same shape.
INBOUND_MIGRATIONS: tuple[tuple[str, str], ...] = (
    # delivered_to (bead igor2-bgt.25): identity of the server.ts bridge that
    # marked the row delivered. delivered=1 alone is anonymous — with several
    # bun bridges racing on one inbound.db, a row can be claimed by a session
    # the operator isn't watching. server.ts stamps this on claim (see its
    # BRIDGE_ID); the doctor's DELIVERY check reads it. Old rows stay NULL.
    ("delivered_to", "ALTER TABLE inbound ADD COLUMN delivered_to TEXT"),
)


def migrate_inbound_schema(conn: sqlite3.Connection) -> None:
    """Apply idempotent column migrations to an existing inbound table."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(inbound)")}
    for column, ddl in INBOUND_MIGRATIONS:
        if column not in existing:
            conn.execute(ddl)


def init_db_sync(db_path: Path) -> None:
    """Sync DB init — called before the asyncio loop starts so tests can use it."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        migrate_inbound_schema(conn)
        conn.commit()
    finally:
        conn.close()


def _state_dir() -> Path:
    return Path(
        os.environ.get(
            "TELEGRAM_STATE_DIR", str(Path.home() / ".claude" / "channels" / "telegram")
        )
    ).expanduser()


def _access_file() -> Path:
    return _state_dir() / "access.json"


def _default_access() -> dict[str, Any]:
    return {"dmPolicy": "pairing", "allowFrom": [], "groups": {}, "pending": {}}


_last_good_access: dict[str, Any] | None = None


def load_access() -> dict[str, Any]:
    """Read access.json; return defaults if missing.

    The file may be read while another tool is part-way through writing it, so
    an unreadable file never costs the allowlist: keep the last good policy and
    leave the file alone. That fallback never pairs, because pairing writes
    access.json back and would overwrite the real one.
    """
    global _last_good_access
    try:
        parsed = json.loads(_access_file().read_text())
        if not isinstance(parsed, dict):
            raise ValueError("not a JSON object")
    except FileNotFoundError:
        return _default_access()
    except (OSError, ValueError) as e:
        log(f"access.json unreadable, keeping the last good policy: {e}")
        kept = copy.deepcopy(_last_good_access or _default_access())
        if kept["dmPolicy"] == "pairing":
            kept["dmPolicy"] = "allowlist"
        kept["pending"] = {}
        return kept
    merged = _default_access()
    merged.update(parsed)
    _last_good_access = copy.deepcopy(merged)
    return merged


def save_access(access: dict[str, Any]) -> None:
    p = _access_file()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(access, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


_static_access: dict[str, Any] | None = None


def initialize_access() -> None:
    """Freeze the inbound policy at startup when static mode is requested."""
    global _static_access
    _static_access = None
    if os.environ.get("TELEGRAM_ACCESS_MODE") == "static":
        _static_access = copy.deepcopy(load_access())
        if _static_access["dmPolicy"] == "pairing":
            _static_access["dmPolicy"] = "allowlist"
        _static_access["pending"] = {}


def effective_access() -> dict[str, Any]:
    return (
        copy.deepcopy(_static_access) if _static_access is not None else load_access()
    )


def permission_sender_allowed(chat_type: str, sender_id: str) -> bool:
    access = effective_access()
    return (
        chat_type == "private"
        and access["dmPolicy"] != "disabled"
        and sender_id in access["allowFrom"]
    )


def mentions_bot(msg: Any, bot_username: str, bot_id: int | None) -> bool:
    reply = getattr(msg, "reply_to_message", None)
    author = getattr(reply, "from_user", None)
    if bot_id is not None and getattr(author, "id", None) == bot_id:
        return True
    for field, entities_field in (
        ("text", "entities"),
        ("caption", "caption_entities"),
    ):
        text = getattr(msg, field, None) or ""
        for entity in getattr(msg, entities_field, None) or []:
            if entity.type == "text_mention" and bot_id is not None:
                if getattr(getattr(entity, "user", None), "id", None) == bot_id:
                    return True
            if entity.type == "mention" and bot_username:
                # Telegram entity offsets are UTF-16 code units.
                value = text.encode("utf-16-le")[
                    entity.offset * 2 : (entity.offset + entity.length) * 2
                ].decode("utf-16-le")
                if value.casefold() == f"@{bot_username}".casefold():
                    return True
    return False


def gate_message(evt: dict[str, Any]) -> dict[str, Any]:
    """Port of server.ts:gate() — evaluate allowlist + pairing for an inbound event.

    evt keys: from_id, chat_id, chat_type, text (optional).
    Returns dict with at minimum {"action": "allow"|"drop"|"pair"}.
    For pair: also {"code": str, "isResend": bool}.
    For allow in a group: also {"require_mention": bool}.
    """
    access = effective_access()
    # prune expired pending
    now_ms = int(time.time() * 1000)
    changed = False
    for code, p in list(access["pending"].items()):
        if p.get("expiresAt", 0) < now_ms:
            del access["pending"][code]
            changed = True
    if changed:
        save_access(access)

    if access["dmPolicy"] == "disabled":
        return {"action": "drop"}

    from_id = str(evt["from_id"])
    chat_type = evt["chat_type"]
    chat_id = str(evt["chat_id"])

    if chat_type == "private":
        if from_id in access["allowFrom"]:
            return {"action": "allow"}
        if access["dmPolicy"] == "allowlist":
            return {"action": "drop"}

        # pairing mode: resend for existing pending
        for code, p in access["pending"].items():
            if p["senderId"] == from_id:
                if p.get("replies", 1) >= 2:
                    return {"action": "drop"}
                p["replies"] = p.get("replies", 1) + 1
                save_access(access)
                return {"action": "pair", "code": code, "isResend": True}

        if len(access["pending"]) >= 3:
            return {"action": "drop"}

        code = secrets.token_hex(3)  # 6 hex chars — matches server.ts randomBytes(3)
        access["pending"][code] = {
            "senderId": from_id,
            "chatId": chat_id,
            "createdAt": now_ms,
            "expiresAt": now_ms + 3600 * 1000,  # 1h, matches server.ts
            "replies": 1,
        }
        save_access(access)
        return {"action": "pair", "code": code, "isResend": False}

    if chat_type in ("group", "supergroup"):
        policy = access["groups"].get(chat_id)
        if not policy:
            return {"action": "drop"}
        allow_from = policy.get("allowFrom", [])
        if allow_from and from_id not in allow_from:
            return {"action": "drop"}
        # requireMention + mention detection handled at the handler layer
        return {
            "action": "allow",
            "require_mention": policy.get("requireMention", True),
        }

    return {"action": "drop"}


def read_env_token() -> str:
    """Read bot token from ~/.claude/channels/telegram/.env; real env wins.

    Port of server.ts:65-72 idiom. Chmods .env to 0600 as a safety net.
    """
    env_file = _state_dir() / ".env"
    try:
        os.chmod(env_file, 0o600)
    except OSError:
        pass
    try:
        for line in env_file.read_text().splitlines():
            m = line.strip()
            if not m or m.startswith("#"):
                continue
            if "=" in m:
                k, v = m.split("=", 1)
                if k and os.environ.get(k) is None:
                    os.environ[k] = v
    except FileNotFoundError:
        pass
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        raise RuntimeError(
            f"TELEGRAM_BOT_TOKEN required — set in {env_file}, "
            "format: TELEGRAM_BOT_TOKEN=123456789:AAH..."
        )
    return token


MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024  # 50MB — matches server.ts

# Dual-reaction liveness (bead igor2-bgt.1):
#   INNER (this process): 👀 — "saw it, queued to SQLite"
#   OUTER (server.ts):    ✅ — "delivered to Claude"
# Both emojis must stay in Telegram's fixed reaction whitelist.
INNER_ACK_EMOJI = "👀"

# Permission-reply spec (port of server.ts:115):
# 5 lowercase letters a-z minus 'l' (l-vs-1 confusion). Case-insensitive for
# phone autocorrect. Strict: no bare yes/no, no prefix/suffix chatter.
PERMISSION_REPLY_RE = re.compile(r"^\s*(y|yes|n|no)\s+([a-km-z]{5})\s*$", re.IGNORECASE)

# Shared log path — both bot and server.ts append here.
_LOG_MAX_BYTES = 5 * 1024 * 1024  # 5MB


def _log_path() -> Path:
    base = Path(
        os.environ.get("LARRY_TELEGRAM_DIR", str(Path.home() / "larry-telegram"))
    ).expanduser()
    return base / "server.log"


def log(msg: str) -> None:
    """Append a [bot]-tagged line to server.log + stderr. Rotates at 5MB."""
    ts = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds")
    if ts.endswith("+00:00"):
        ts = ts[:-6] + "Z"
    line = f"[{ts}] [bot] {msg}\n"
    try:
        sys.stderr.write(line)
    except Exception:
        pass
    try:
        p = _log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        # Rotate if over cap
        try:
            st = p.stat()
            if st.st_size > _LOG_MAX_BYTES:
                p.rename(p.with_suffix(p.suffix + ".1"))
        except FileNotFoundError:
            pass
        with open(p, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def persist_inbound_sync(
    db_path: Path,
    evt: dict[str, Any],
    gate_res: dict[str, Any],
    message_type: str = "message",
    callback_data: str | None = None,
) -> int:
    """Sync insert for tests + internal reuse. Returns the new row id.

    The async path (handle_any_message) uses aiosqlite directly.
    """
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        cur = conn.execute(
            """INSERT INTO inbound
               (ts, chat_id, message_id, user_id, username, message_type, text,
                callback_data, gate_action)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                evt.get("ts", ""),
                str(evt.get("chat_id", "")),
                str(evt.get("message_id", "") or ""),
                str(evt.get("from_id", "") or ""),
                evt.get("username", "") or "",
                message_type,
                evt.get("text", "") or "",
                callback_data,
                gate_res["action"],
            ),
        )
        conn.commit()
        return int(cur.lastrowid or 0)
    finally:
        conn.close()


@contextlib.asynccontextmanager
async def _immediate_txn(db: Any) -> "AsyncGenerator[None, None]":
    """BEGIN IMMEDIATE … COMMIT with guaranteed ROLLBACK on failure.

    The bot holds ONE long-lived aiosqlite connection in autocommit mode
    (see _post_init). If an INSERT/UPDATE/COMMIT throws after BEGIN
    succeeded (disk full, I/O error), the transaction stays open and every
    later BEGIN IMMEDIATE raises "cannot start a transaction within a
    transaction" — all inbound persistence silently dead until restart.
    Rolling back here returns the connection to autocommit. The ROLLBACK
    itself is guarded so a dead connection doesn't mask the original error.
    """
    await db.execute("BEGIN IMMEDIATE")
    try:
        yield
        await db.commit()
    except BaseException:
        try:
            await db.execute("ROLLBACK")
        except Exception as rollback_err:
            log(f"ROLLBACK failed after aborted transaction: {rollback_err}")
        raise


async def _write_with_retry(db: Any, sql: str, params: tuple[Any, ...]) -> Any:
    """Run one write in its own transaction, retrying until SQLite accepts it.

    The update has already been taken from Telegram, so giving up on a full
    disk or a long lock would lose the message. Handlers run one at a time:
    later messages wait in memory behind this one.
    """
    attempt = 0
    while True:
        try:
            async with _immediate_txn(db):
                return await db.execute(sql, params)
        except sqlite3.OperationalError as e:
            delay = min(2**attempt, 30)
            attempt += 1
            log(f"inbound.db write failed, retry in {delay}s: {e}")
            await asyncio.sleep(delay)


def release_interrupted_downloads(db_path: Path) -> None:
    """Let the bridge deliver rows whose download died with the last bot.

    server.ts holds a row back while it has a file id but neither a path nor
    an error. Nothing is downloading at startup, so any such row is stranded.
    """
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """UPDATE inbound SET error = 'download_interrupted'
               WHERE delivered = 0 AND attachment_file_id IS NOT NULL
                 AND attachment_path IS NULL AND error IS NULL"""
        )
        conn.commit()
    finally:
        conn.close()


# -----------------------------------------------------------------------------
# Unix domain socket wakeup server
# -----------------------------------------------------------------------------

# Connected writers. Mutated only from the event loop that owns the server.
_CLIENTS: set[asyncio.StreamWriter] = set()

# Set by start_socket_server_sync so tests can drive notify from another thread.
_SYNC_LOOP: asyncio.AbstractEventLoop | None = None


async def _handle_socket_client(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    _CLIENTS.add(writer)
    try:
        while True:
            data = await reader.read(1024)
            if not data:
                break
    finally:
        _CLIENTS.discard(writer)
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def start_socket_server(sock_path: Path) -> asyncio.base_events.Server:
    """Bind Unix socket listener. Unlinks stale file first. Returns server."""
    sock_path = Path(sock_path)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        sock_path.unlink()
    except FileNotFoundError:
        pass
    server = await asyncio.start_unix_server(_handle_socket_client, path=str(sock_path))
    try:
        os.chmod(sock_path, 0o600)
    except OSError:
        pass
    return server


async def notify_clients() -> None:
    """Push a bare '\\n' wakeup to every connected client. Drops dead writers."""
    dead: list[asyncio.StreamWriter] = []
    for w in list(_CLIENTS):
        try:
            w.write(b"\n")
            await w.drain()
        except Exception:
            dead.append(w)
    for w in dead:
        _CLIENTS.discard(w)


def start_socket_server_sync(
    sock_path: Path,
) -> "tuple[threading.Thread, Callable[[], None]]":
    """Test shim: run the async socket server in a background thread.

    Returns (thread, stop_fn). stop_fn blocks until the loop finishes.
    """
    import threading

    global _SYNC_LOOP
    started = threading.Event()
    loop_holder: dict[str, Any] = {}

    def _runner() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop_holder["loop"] = loop
        try:
            server = loop.run_until_complete(start_socket_server(sock_path))
            loop_holder["server"] = server
            started.set()
            loop.run_forever()
        finally:
            try:
                server = loop_holder.get("server")
                if server is not None:
                    server.close()
                    loop.run_until_complete(server.wait_closed())
            except Exception:
                pass
            loop.close()

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    started.wait(timeout=5)
    _SYNC_LOOP = loop_holder["loop"]

    def stop() -> None:
        loop = loop_holder.get("loop")
        if loop and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)

    return thread, stop


def notify_clients_sync() -> None:
    """Test shim: schedule notify_clients() on the sync-shim loop."""
    global _SYNC_LOOP
    loop = _SYNC_LOOP
    if loop is None or not loop.is_running():
        raise RuntimeError(
            "socket loop not running — call start_socket_server_sync first"
        )
    fut = asyncio.run_coroutine_threadsafe(notify_clients(), loop)
    fut.result(timeout=5)


def acquire_singleton(pid_file: Path) -> int:
    """Acquire exclusive PID file lock. Returns fd (keep open to hold lock).

    Exits non-zero if another instance holds the lock.
    """
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(pid_file, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.stderr.write(f"telegram_bot.py: already running (lock: {pid_file})\n")
        sys.exit(2)
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode())
    return fd


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--base-dir",
        default=os.environ.get(
            "LARRY_TELEGRAM_DIR", str(Path.home() / "larry-telegram")
        ),
    )
    parser.add_argument(
        "--dry-run-singleton",
        action="store_true",
        help="acquire lock and sleep; used by tests",
    )
    args = parser.parse_args()

    base = Path(args.base_dir).expanduser()
    base.mkdir(parents=True, exist_ok=True)

    acquire_singleton(base / "bot.pid")

    if args.dry_run_singleton:
        try:
            signal.pause()
        except KeyboardInterrupt:
            pass
        return

    os.environ["LARRY_TELEGRAM_DIR"] = str(base)
    asyncio.run(run(base))


POLL_OK_FILE = "poll.ok"
HEALTHY_POLL_S = 300  # a poller up this long has recovered: restart the backoff
SHUTDOWN_GRACE_S = 10


def mark_poll_ok(base: Path) -> None:
    """Stamp the last successful getUpdates; the doctor fails when it gets old."""
    try:
        (base / POLL_OK_FILE).touch()
    except OSError as e:
        log(f"cannot stamp {POLL_OK_FILE}: {e}")


async def poll_forever(updater: Any, state: dict[str, Any]) -> None:
    """Keep the updater polling. Returns only by cancellation.

    A 409 Conflict (another poller on this token) or a start_polling that
    raises stops the poller and starts it again with backoff; every other
    polling error is retried inside python-telegram-bot.
    """
    from telegram.error import Conflict

    conflict_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _on_polling_error(err: Any) -> None:
        state["last_error"] = err
        if isinstance(err, Conflict):
            log(f"409 Conflict from getUpdates: {err}")
            loop.call_soon_threadsafe(conflict_event.set)
        else:
            log(f"polling error (will retry internally): {err}")

    attempt = 0
    while True:
        conflict_event.clear()
        started_at = time.monotonic()
        try:
            await updater.start_polling(error_callback=_on_polling_error)
        except Exception as e:
            # Nothing is polling now, so nothing would ever set conflict_event:
            # go straight to the retry.
            log(f"start_polling raised: {type(e).__name__}: {e}")
            state["last_error"] = e
        else:
            await conflict_event.wait()

        if updater.running:
            try:
                await updater.stop()
            except Exception as e:
                log(f"updater.stop before polling retry failed: {e}")

        if time.monotonic() - started_at >= HEALTHY_POLL_S:
            attempt = 0
        attempt += 1
        # Exponential backoff: 1, 2, 4, 8, 16, 30, 30, 30, …
        delay = min(2 ** (attempt - 1), 30)
        if attempt == 8:
            log(
                f"polling still failing after {attempt} attempts "
                f"(last error: {state['last_error']}). Will keep retrying."
            )
        log(f"polling retry in {delay}s (attempt {attempt})")
        await asyncio.sleep(delay)


def register_handlers(app: "Application") -> None:
    from telegram.ext import (
        CallbackQueryHandler,
        CommandHandler,
        MessageHandler,
        filters,
    )

    # Commands get their own handlers (DM-only guard inside each).
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CallbackQueryHandler(handle_callback_query))
    # Everything else, including commands nobody above claimed. The first
    # matching handler in a group wins, so the three above don't double-fire.
    app.add_handler(MessageHandler(filters.ALL, handle_any_message))


async def run(base: Path) -> None:
    """Main asyncio entry — wires python-telegram-bot Application and polls forever."""
    import aiosqlite
    from telegram.ext import Application
    from telegram.request import HTTPXRequest

    token = read_env_token()
    initialize_access()
    base.mkdir(parents=True, exist_ok=True)
    db_path = base / "inbound.db"
    init_db_sync(db_path)
    release_interrupted_downloads(db_path)

    state: dict[str, Any] = {
        "db_path": str(db_path),
        "base": base,
        "started_at": time.time(),
    }

    async def _post_init(app: "Application") -> None:
        # Long-lived aiosqlite connection in autocommit mode so we can issue
        # BEGIN IMMEDIATE manually (per spec §telegram_bot.py).
        state["db"] = await aiosqlite.connect(str(db_path), isolation_level=None)
        await state["db"].execute("PRAGMA busy_timeout=5000")
        await state["db"].execute("PRAGMA journal_mode=WAL")
        me = await app.bot.get_me()
        state["bot_username"] = me.username or ""
        state["bot_id"] = me.id
        # Bind Unix domain socket for wakeup signaling.
        sock_path = base / "bot.sock"
        state["socket_server"] = await start_socket_server(sock_path)
        # Background tasks — approved/ dir poller + periodic heartbeat.
        state["tasks"] = [
            asyncio.create_task(_approved_poller(app)),
            asyncio.create_task(_heartbeat_loop(state)),
        ]
        log(
            f"polling as @{state['bot_username']} pid={os.getpid()} "
            f"dmPolicy={load_access()['dmPolicy']}"
        )

    class PollRequest(HTTPXRequest):
        async def do_request(self, *args: Any, **kwargs: Any) -> tuple[int, bytes]:
            code, payload = await super().do_request(*args, **kwargs)
            if code == 200:
                mark_poll_ok(base)
            return code, payload

    mark_poll_ok(base)  # grace period for the first poll
    app = (
        Application.builder()
        .token(token)
        .get_updates_request(PollRequest(connection_pool_size=1))
        .post_init(_post_init)
        .build()
    )
    app.bot_data["state"] = state
    register_handlers(app)

    await app.initialize()

    # python-telegram-bot only calls the .post_init() callback from
    # Application.run_polling()/run_webhook(). In this manual lifecycle
    # (initialize → start → updater.start_polling) we have to invoke it
    # ourselves between initialize() and start(), matching the order
    # run_polling would have used. Without this, _post_init never runs —
    # bot.sock is never bound, no DB connection, no background tasks.
    await _post_init(app)

    await app.start()

    updater = app.updater
    if updater is None:  # ApplicationBuilder always attaches one; narrows the Optional
        raise RuntimeError("Application was built without an Updater")

    # SIGTERM cancels the poll loop, so the messages already taken from Telegram
    # get handled in the finally block instead of dying with the process.
    poller = asyncio.ensure_future(poll_forever(updater, state))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, poller.cancel)
    try:
        await poller
    except asyncio.CancelledError:
        log(f"stopping pid={os.getpid()}: handling messages already received")
    finally:
        await shut_down(app, updater, state)


async def shut_down(app: Any, updater: Any, state: dict[str, Any]) -> None:
    """Stop polling, drain the update queue, close up. Bounded in time."""
    state["stopping"] = True
    if (download := state.get("download")) is not None:
        download.cancel()
    try:
        if updater.running:
            await asyncio.wait_for(updater.stop(), SHUTDOWN_GRACE_S)
    except Exception as e:
        log(f"updater.stop at shutdown failed: {type(e).__name__}: {e}")
    try:
        # Application.stop() waits for every queued update to be handled.
        await asyncio.wait_for(app.stop(), SHUTDOWN_GRACE_S)
    except Exception as e:
        log(
            f"shutdown gave up with {app.update_queue.qsize()} queued update(s): "
            f"{type(e).__name__}: {e}"
        )
    try:
        await asyncio.wait_for(app.shutdown(), SHUTDOWN_GRACE_S)
    except Exception as e:
        log(f"app.shutdown failed: {type(e).__name__}: {e}")
    # aiosqlite's worker thread keeps the process alive until it is closed.
    await state["db"].close()


def _safe_name(s: str | None) -> str | None:
    """Strip delimiters/newlines — port of server.ts:safeName()."""
    if s is None:
        return None
    return re.sub(r"[<>\[\]\r\n;]", "_", s)


def _safe_ext(raw_ext: str | None) -> str:
    """Sanitize a filename extension — port of server.ts's download_attachment."""
    if not raw_ext:
        return "bin"
    cleaned = re.sub(r"[^a-zA-Z0-9]", "", raw_ext)
    return cleaned or "bin"


def _extract_attachment(msg: Any) -> dict[str, Any] | None:
    """Inspect a telegram Message and return an attachment descriptor dict.

    Keys: kind, file_id, size (optional), mime (optional), name (optional).
    Returns None if the message has no attachment we care about.
    Mirrors server.ts bot.on('message:*') handlers — photo/document/voice/
    audio/video/video_note/sticker.
    """
    # photo is a list of PhotoSize — largest is last (server.ts:830-832).
    if getattr(msg, "photo", None):
        photos = list(msg.photo)
        if photos:
            best = photos[-1]
            return {
                "kind": "photo",
                "file_id": best.file_id,
                "size": getattr(best, "file_size", None),
                "mime": None,
                "name": None,
            }
    if getattr(msg, "voice", None):
        v = msg.voice
        return {
            "kind": "voice",
            "file_id": v.file_id,
            "size": getattr(v, "file_size", None),
            "mime": getattr(v, "mime_type", None),
            "name": None,
        }
    if getattr(msg, "document", None):
        d = msg.document
        return {
            "kind": "document",
            "file_id": d.file_id,
            "size": getattr(d, "file_size", None),
            "mime": getattr(d, "mime_type", None),
            "name": _safe_name(getattr(d, "file_name", None)),
        }
    if getattr(msg, "audio", None):
        a = msg.audio
        return {
            "kind": "audio",
            "file_id": a.file_id,
            "size": getattr(a, "file_size", None),
            "mime": getattr(a, "mime_type", None),
            "name": _safe_name(getattr(a, "file_name", None)),
        }
    if getattr(msg, "video", None):
        v = msg.video
        return {
            "kind": "video",
            "file_id": v.file_id,
            "size": getattr(v, "file_size", None),
            "mime": getattr(v, "mime_type", None),
            "name": _safe_name(getattr(v, "file_name", None)),
        }
    if getattr(msg, "video_note", None):
        vn = msg.video_note
        return {
            "kind": "video_note",
            "file_id": vn.file_id,
            "size": getattr(vn, "file_size", None),
            "mime": None,
            "name": None,
        }
    if getattr(msg, "sticker", None):
        s = msg.sticker
        return {
            "kind": "sticker",
            "file_id": s.file_id,
            "size": getattr(s, "file_size", None),
            "mime": None,
            "name": None,
        }
    return None


async def _download_attachment(
    ctx: "ContextTypes.DEFAULT_TYPE",
    attachment: dict[str, Any],
    chat_id: str,
    base: Path,
) -> tuple[str | None, str | None]:
    """Download an attachment to <base>/attachments/<chat_id>/<file_id>.<ext>.

    Returns (local_path, error). On success error is None. On too-large the
    local_path is None and error='too_large'. On any other failure error is
    'download_failed'.
    """
    size = attachment.get("size")
    if size is not None and size > MAX_ATTACHMENT_BYTES:
        return None, "too_large"
    try:
        file = await ctx.bot.get_file(attachment["file_id"])
        # Telegram returns a path like "photos/file_1.jpg" — sniff the extension.
        file_path = getattr(file, "file_path", "") or ""
        raw_ext = file_path.rsplit(".", 1)[-1] if "." in file_path else ""
        ext = _safe_ext(raw_ext)
        out_dir = base / "attachments" / chat_id
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{attachment['file_id']}.{ext}"
        await file.download_to_drive(custom_path=str(out_path))
        return str(out_path), None
    except Exception as e:
        log(f"attachment download failed: {e}")
        return None, "download_failed"


async def _download_unless_stopping(
    state: dict[str, Any],
    download: "Coroutine[Any, Any, tuple[str | None, str | None]]",
) -> tuple[str | None, str | None]:
    """Run a download that shut_down() can abandon.

    The row already has its file id, so the bridge's download_attachment can
    fetch the file later. The messages queued behind it have no such copy.
    """
    task = state["download"] = asyncio.ensure_future(download)
    if state.get("stopping"):
        task.cancel()
    try:
        return await task
    except asyncio.CancelledError:
        if not state.get("stopping"):
            raise
        return None, "download_interrupted"


HEARTBEAT_INTERVAL_S = 30 * 60  # 30 minutes


async def _heartbeat_loop(state: dict[str, Any]) -> None:
    """Every HEARTBEAT_INTERVAL_S emit a `[bot] heartbeat pid=... uptime=...` line.

    Includes total message count + undelivered queue depth so server.log
    gives one-shot visibility into the pipeline state.
    """
    db_path = state.get("db_path")
    started = state.get("started_at", time.time())
    while True:
        try:
            await asyncio.sleep(HEARTBEAT_INTERVAL_S)
        except asyncio.CancelledError:
            raise
        try:
            msgs = 0
            undelivered = 0
            if db_path:
                conn = sqlite3.connect(db_path)
                try:
                    row = conn.execute("SELECT COUNT(*) FROM inbound").fetchone()
                    if row:
                        msgs = int(row[0])
                    row = conn.execute(
                        "SELECT COUNT(*) FROM inbound WHERE delivered = 0 AND gate_action = 'allow'"
                    ).fetchone()
                    if row:
                        undelivered = int(row[0])
                finally:
                    conn.close()
            uptime_s = int(time.time() - started)
            log(
                f"heartbeat pid={os.getpid()} uptime={uptime_s}s "
                f"msgs={msgs} undelivered={undelivered}"
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log(f"heartbeat error: {e}")


async def _approved_poller(app: "Application") -> None:
    """Port of server.ts:346-368 — poll approved/ for pairing completions.

    The /telegram:access skill drops a file at approved/<senderId> after the
    user approves a pairing in Claude Code. For DMs senderId == chatId, so
    the filename is the destination chat.
    """
    approved_dir = _state_dir() / "approved"
    while True:
        try:
            try:
                entries = list(approved_dir.iterdir())
            except FileNotFoundError:
                entries = []
            for entry in entries:
                sender_id = entry.name
                try:
                    await app.bot.send_message(
                        chat_id=int(sender_id),
                        text="Paired! Say hi to Claude.",
                    )
                except Exception as e:
                    log(f"failed to send approval confirm to {sender_id}: {e}")
                # Remove regardless of send outcome — don't loop on a broken send.
                try:
                    entry.unlink()
                except Exception as e:
                    log(f"failed to unlink approved/{sender_id}: {e}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log(f"approved poller error: {e}")
        await asyncio.sleep(5)


async def cmd_start(update: "Update", ctx: "ContextTypes.DEFAULT_TYPE") -> None:
    """Port of server.ts:711-725 — DM-only welcome + pairing instructions."""
    msg = update.effective_message
    if msg is None or msg.chat.type != "private":
        return
    access = effective_access()
    if access["dmPolicy"] == "disabled":
        await ctx.bot.send_message(
            chat_id=msg.chat.id,
            text="This bot isn't accepting new connections.",
        )
        return
    await ctx.bot.send_message(
        chat_id=msg.chat.id,
        text=(
            "This bot bridges Telegram to a Claude Code session.\n\n"
            "To pair:\n"
            "1. DM me anything — you'll get a 6-char code\n"
            "2. In Claude Code: /telegram:access pair <code>\n\n"
            "After that, DMs here reach that session."
        ),
    )


async def cmd_help(update: "Update", ctx: "ContextTypes.DEFAULT_TYPE") -> None:
    """Port of server.ts:727-735 — DM-only help text."""
    msg = update.effective_message
    if msg is None or msg.chat.type != "private":
        return
    await ctx.bot.send_message(
        chat_id=msg.chat.id,
        text=(
            "Messages you send here route to a paired Claude Code session. "
            "Text and photos are forwarded; replies and reactions come back.\n\n"
            "/start — pairing instructions\n"
            "/status — check your pairing state"
        ),
    )


async def cmd_status(update: "Update", ctx: "ContextTypes.DEFAULT_TYPE") -> None:
    """Port of server.ts:737-760 — DM-only pairing status.

    Augmented with bot-local fields: username, uptime, allowlist size,
    bot.pid, undelivered row count (spec §Task 1.8).
    """
    msg = update.effective_message
    if msg is None or msg.chat.type != "private":
        return
    user = update.effective_user
    if user is None:
        return
    sender_id = str(user.id)
    access = effective_access()

    if sender_id in access["allowFrom"]:
        name = f"@{user.username}" if user.username else sender_id
        state = ctx.application.bot_data.get("state", {})
        uptime_s = int(time.time() - state.get("started_at", time.time()))
        bot_username = state.get("bot_username", "")
        undelivered = 0
        try:
            db_path = state.get("db_path")
            if db_path:
                conn = sqlite3.connect(db_path)
                try:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM inbound WHERE delivered = 0 AND gate_action = 'allow'"
                    ).fetchone()
                    if row:
                        undelivered = int(row[0])
                finally:
                    conn.close()
        except Exception as e:
            log(f"/status undelivered query failed: {e}")
        await ctx.bot.send_message(
            chat_id=msg.chat.id,
            text=(
                f"Paired as {name}.\n\n"
                f"bot: @{bot_username}\n"
                f"uptime: {uptime_s}s\n"
                f"allowlist: {len(access['allowFrom'])} user(s)\n"
                f"pid: {os.getpid()}\n"
                f"undelivered: {undelivered}"
            ),
        )
        return

    for code, p in access["pending"].items():
        if p["senderId"] == sender_id:
            await ctx.bot.send_message(
                chat_id=msg.chat.id,
                text=f"Pending pairing — run in Claude Code:\n\n/telegram:access pair {code}",
            )
            return

    await ctx.bot.send_message(
        chat_id=msg.chat.id,
        text="Not paired. Send me a message to get a pairing code.",
    )


async def handle_any_message(
    update: "Update", ctx: "ContextTypes.DEFAULT_TYPE"
) -> None:
    """Gate-eval + INSERT for every inbound message event."""
    msg = update.effective_message
    if msg is None:
        return
    user = update.effective_user
    evt = {
        "from_id": str(user.id) if user else "",
        "chat_id": str(msg.chat.id),
        "chat_type": msg.chat.type,
        "text": msg.text or msg.caption or "",
        "message_id": str(msg.message_id),
        "username": (user.username if user else "") or "",
        "ts": msg.date.isoformat() if msg.date else "",
    }
    gate_res = gate_message(evt)
    state = ctx.application.bot_data["state"]
    db = state["db"]
    if gate_res.get("require_mention") and not mentions_bot(
        msg, state.get("bot_username", ""), state.get("bot_id")
    ):
        gate_res = {"action": "drop"}

    # Classify message_type. Permission replies (e.g. "yes abcde") only count
    # once the sender has cleared the gate — mirrors server.ts which runs the
    # permission intercept *after* gate() returns deliver.
    message_type = "message"
    perm_match = None
    if gate_res["action"] == "allow" and permission_sender_allowed(
        msg.chat.type, evt["from_id"]
    ):
        perm_match = PERMISSION_REPLY_RE.match(evt["text"] or "")
        if perm_match:
            message_type = "permission_reply"

    attachment = _extract_attachment(msg) if gate_res["action"] == "allow" else None
    # The file id goes in with the row. Until the download sets a path or an
    # error, server.ts holds the row back (see selectUndelivered there).
    cur = await _write_with_retry(
        db,
        """INSERT INTO inbound
           (ts, chat_id, message_id, user_id, username, message_type, text, gate_action,
            attachment_kind, attachment_file_id, attachment_size, attachment_mime,
            attachment_name)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            evt["ts"],
            evt["chat_id"],
            evt["message_id"],
            evt["from_id"],
            evt["username"],
            message_type,
            evt["text"],
            gate_res["action"],
            *(
                attachment[k] if attachment else None
                for k in ("kind", "file_id", "size", "mime", "name")
            ),
        ),
    )
    row_id = cur.lastrowid

    # Inner 👀 reaction FIRST — must hit Telegram before server.ts fires its
    # own setMessageReaction with 🫡. Telegram's free-tier API only allows
    # one reaction per bot per message: each call REPLACES the prior one.
    # By awaiting the 👀 call before notify_clients(), we guarantee that
    # 👀 lands first and server.ts's 🫡 overwrites it to become the final
    # visible state. If server.ts is dead/slow, the 👀 stays visible as a
    # "queued but not delivered" liveness signal.
    #
    # Permission replies get the outcome emoji (✔️/✖️) instead of the
    # generic ack — port of server.ts:977-981. Those don't get overwritten
    # by server.ts because the catchup code uses the generic outer reaction.
    if gate_res["action"] == "allow" and ReactionTypeEmoji is not None:
        try:
            if message_type == "permission_reply" and perm_match is not None:
                outcome = "✔️" if perm_match.group(1).lower().startswith("y") else "✖️"
                await ctx.bot.set_message_reaction(
                    chat_id=int(evt["chat_id"]),
                    message_id=int(evt["message_id"]),
                    reaction=[ReactionTypeEmoji(emoji=outcome)],
                )
            else:
                await ctx.bot.set_message_reaction(
                    chat_id=int(evt["chat_id"]),
                    message_id=int(evt["message_id"]),
                    reaction=[ReactionTypeEmoji(emoji=INNER_ACK_EMOJI)],
                )
        except Exception as e:
            log(f"reaction failed: {e}")

    # Wake up any connected server.ts clients — DB is the source of truth,
    # the socket is just a latency shortcut so they don't have to poll.
    # Fired AFTER the inner reaction so the race with server.ts's outer
    # reaction is deterministic (see comment above). For attachment-bearing
    # messages, the attachment block below handles the wakeup after UPDATE.
    if attachment is None:
        await notify_clients()
    log(
        f"inbound [{gate_res['action']}/{message_type}]: "
        f"{evt['username'] or evt['from_id']}: "
        f"{(evt['text'] or '')[:60]!r} → id={row_id}"
    )

    # Pairing flow — reply with the code (initial or resend). Port from
    # server.ts:947-952. Code + template are identical to current behavior.
    if gate_res["action"] == "pair":
        lead = "Still pending" if gate_res.get("isResend") else "Pairing required"
        try:
            await ctx.bot.send_message(
                chat_id=int(evt["chat_id"]),
                text=f"{lead} — run in Claude Code:\n\n/telegram:access pair {gate_res['code']}",
            )
        except Exception as e:
            log(f"pair reply failed: {e}")

    # Attachment pre-download — only for allow (spec §telegram_bot.py: don't
    # burn quota on drop/pair). On any error we still have the row, we just
    # set `error` so server.ts's download_attachment tool serves as fallback.
    if attachment is not None:
        local_path, err = await _download_unless_stopping(
            state, _download_attachment(ctx, attachment, evt["chat_id"], state["base"])
        )
        await _write_with_retry(
            db,
            "UPDATE inbound SET attachment_path = ?, error = ? WHERE id = ?",
            (local_path, err, row_id),
        )
        await notify_clients()


async def handle_callback_query(
    update: "Update", ctx: "ContextTypes.DEFAULT_TYPE"
) -> None:
    """Handle inline-keyboard button presses for permission requests.

    Port of server.ts:765-819. callback_data format is
    `perm:(allow|deny|more):<request_id>` where request_id is 5 chars [a-km-z].

    Behavior split with server.ts:
      - allow/deny: we answerCallbackQuery immediately (UX), then INSERT a
        row for server.ts to route to MCP. server.ts also edits the message
        text to show the outcome.
      - more: we answerCallbackQuery + INSERT; server.ts holds the permission
        details in pendingPermissions and is responsible for editMessageText.
    """
    cq = update.callback_query
    if cq is None or cq.data is None:
        return
    data = cq.data
    m = re.match(r"^perm:(allow|deny|more):([a-km-z]{5})$", data)
    if not m:
        try:
            await cq.answer()
        except Exception:
            pass
        return

    user = update.effective_user
    sender_id = str(user.id) if user else ""
    if not permission_sender_allowed(
        getattr(getattr(cq.message, "chat", None), "type", ""), sender_id
    ):
        try:
            await cq.answer(text="Not authorized.")
        except Exception:
            pass
        return

    behavior, request_id = m.group(1), m.group(2)

    # Write the event to SQLite first — server.ts reads this row to route the
    # MCP notification. Even "more" flows through the DB so catch-up is correct.
    state = ctx.application.bot_data.get("state", {})
    db = state.get("db")
    chat_id = ""
    message_id = ""
    if cq.message is not None:
        chat_id = str(cq.message.chat.id)
        message_id = str(cq.message.message_id)
    ts = _dt.datetime.now(_dt.timezone.utc).isoformat()
    username = (user.username if user else "") or ""

    row_id: int | None = None
    if db is not None:
        cur = await _write_with_retry(
            db,
            """INSERT INTO inbound
               (ts, chat_id, message_id, user_id, username, message_type, text,
                callback_data, gate_action)
               VALUES (?, ?, ?, ?, ?, 'callback_query', ?, ?, 'allow')""",
            (ts, chat_id, message_id, sender_id, username, "", data),
        )
        row_id = cur.lastrowid
        await notify_clients()

    # UX: acknowledge the button press. For allow/deny, surface the outcome
    # label — matches current server.ts text.
    try:
        if behavior == "more":
            await cq.answer()
        else:
            label = "✅ Allowed" if behavior == "allow" else "❌ Denied"
            await cq.answer(text=label)
    except Exception as e:
        log(f"answerCallbackQuery failed: {e}")

    log(f"callback_query [{behavior}:{request_id}] from {sender_id} → id={row_id}")


if __name__ == "__main__":
    main()
