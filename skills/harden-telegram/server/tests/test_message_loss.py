"""Ways the bot used to lose messages: each test is one of them.

No network: the updater, the Bot API and the clock are fakes.
"""

import asyncio
import json
import os
import signal
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("telegram")
aiosqlite = pytest.importorskip("aiosqlite")

from telegram import Update  # noqa: E402
from telegram.error import Conflict, NetworkError  # noqa: E402
from telegram.ext import Application  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import telegram_bot as bot  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("LARRY_TELEGRAM_DIR", str(tmp_path))
    monkeypatch.setattr(bot, "_static_access", None)
    monkeypatch.setattr(bot, "_last_good_access", None, raising=False)


class FakeUpdater:
    """start_polling plays the script: an exception raises, "409" polls into a
    conflict, "ok" polls quietly. Running past the script ends the test."""

    def __init__(self, script: list[Any]) -> None:
        self.script = script
        self.running = False
        self.starts = 0

    async def start_polling(self, error_callback: Callable[[Any], None]) -> None:
        self.starts += 1
        if not self.script:
            raise asyncio.CancelledError
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        self.running = True
        if step == "409":
            error_callback(Conflict("other poller"))

    async def stop(self) -> None:
        self.running = False


def drive(
    script: list[Any], monkeypatch: pytest.MonkeyPatch
) -> tuple[FakeUpdater, list[float]]:
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    updater = FakeUpdater(script)

    async def go() -> None:
        monkeypatch.setattr(bot.asyncio, "sleep", fake_sleep)
        with pytest.raises(asyncio.CancelledError):
            await bot.poll_forever(updater, {"last_error": None})

    asyncio.run(asyncio.wait_for(go(), 5))
    return updater, delays


def test_network_error_after_conflict_still_restarts_polling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updater, delays = drive(["409", NetworkError("down"), "409"], monkeypatch)
    assert updater.starts == 4
    assert delays == [1, 2, 4]


def test_backoff_starts_over_after_a_healthy_stretch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bot, "HEALTHY_POLL_S", 0)  # every stretch counts as healthy
    _, delays = drive(["409", "409"], monkeypatch)
    assert delays == [1, 1]


def test_unknown_command_reaches_the_generic_handler() -> None:
    app = Application.builder().token("1:x").build()
    bot.register_handlers(app)
    telegram_bot: Any = app.bot
    telegram_bot._bot_user = NS(username="testbot")

    def handler_for(text: str) -> Any:
        update = Update.de_json(
            {
                "update_id": 1,
                "message": {
                    "message_id": 1,
                    "date": 0,
                    "chat": {"id": 42, "type": "private"},
                    "from": {"id": 42, "is_bot": False, "first_name": "x"},
                    "text": text,
                    "entities": [
                        {
                            "type": "bot_command",
                            "offset": 0,
                            "length": len(text.split()[0]),
                        }
                    ],
                },
            },
            app.bot,
        )
        for handler in app.handlers[0]:
            check = handler.check_update(update)
            if check is not None and check is not False:
                return handler.callback
        return None

    assert handler_for("/weigh 182") is bot.handle_any_message
    assert handler_for("/status") is bot.cmd_status


def test_half_written_access_file_keeps_the_allowlist(tmp_path: Path) -> None:
    access = tmp_path / "access.json"
    access.write_text(json.dumps({"dmPolicy": "pairing", "allowFrom": ["42"]}))
    dm = {"chat_type": "private"}
    assert bot.gate_message({"from_id": "42", "chat_id": "42", **dm}) == {
        "action": "allow"
    }
    access.write_text('{"dmPolicy": "pairing", "allowF')
    assert bot.gate_message({"from_id": "42", "chat_id": "42", **dm}) == {
        "action": "allow"
    }
    # A stranger must not trigger a pairing, which writes the fallback back.
    assert bot.gate_message({"from_id": "99", "chat_id": "99", **dm}) == {
        "action": "drop"
    }
    assert access.read_text() == '{"dmPolicy": "pairing", "allowF'
    assert "access.json unreadable" in (tmp_path / "server.log").read_text()


def photo_message(text: str = "look") -> NS:
    return NS(
        text=None,
        caption=text,
        message_id=7,
        date=None,
        chat=NS(id=42, type="private"),
        photo=[NS(file_id="FILE", file_size=5)],
    )


async def open_state(tmp_path: Path) -> dict[str, Any]:
    (tmp_path / "access.json").write_text(
        json.dumps({"dmPolicy": "allowlist", "allowFrom": ["42"]})
    )
    db_path = tmp_path / "inbound.db"
    bot.init_db_sync(db_path)
    db = await aiosqlite.connect(str(db_path), isolation_level=None)
    return {"db": db, "base": tmp_path}


async def handle(msg: NS, state: dict[str, Any]) -> None:
    update: Any = NS(effective_message=msg, effective_user=NS(id=42, username="igor"))
    ctx: Any = NS(application=NS(bot_data={"state": state}), bot=AsyncMock())
    await bot.handle_any_message(update, ctx)


def rows(tmp_path: Path) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(tmp_path / "inbound.db")
    try:
        return conn.execute(
            "SELECT attachment_file_id, attachment_path, error FROM inbound"
        ).fetchall()
    finally:
        conn.close()


def test_file_id_is_stored_before_the_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    during: list[Any] = []

    async def download(*_: Any) -> tuple[str, None]:
        during.extend(rows(tmp_path))
        return "/tmp/pic.jpg", None

    monkeypatch.setattr(bot, "_download_attachment", download)

    async def go() -> None:
        state = await open_state(tmp_path)
        await handle(photo_message(), state)
        await state["db"].close()

    asyncio.run(go())
    assert during == [("FILE", None, None)]
    assert rows(tmp_path) == [("FILE", "/tmp/pic.jpg", None)]


def test_startup_releases_a_row_whose_download_was_cut_off(tmp_path: Path) -> None:
    db_path = tmp_path / "inbound.db"
    bot.init_db_sync(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO inbound (ts, chat_id, attachment_file_id, gate_action) "
        "VALUES ('t', '42', 'FILE', 'allow')"
    )
    conn.commit()
    conn.close()
    bot.release_interrupted_downloads(db_path)
    assert rows(tmp_path) == [("FILE", None, "download_interrupted")]


def test_insert_is_retried_while_the_database_is_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocker: list[sqlite3.Connection] = []

    async def release_lock(_: float) -> None:
        blocker.pop().rollback()

    async def go() -> None:
        state = await open_state(tmp_path)
        await state["db"].execute("PRAGMA busy_timeout=1")
        conn = sqlite3.connect(tmp_path / "inbound.db")
        conn.execute("BEGIN IMMEDIATE")
        blocker.append(conn)
        monkeypatch.setattr(bot.asyncio, "sleep", release_lock)
        msg = photo_message()
        msg.photo = None
        await handle(msg, state)
        await state["db"].close()

    asyncio.run(go())
    assert not blocker
    assert len(rows(tmp_path)) == 1


def test_sigterm_saves_messages_already_taken_from_telegram(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two messages are queued and the first is stuck downloading."""
    monkeypatch.setattr(bot, "read_env_token", lambda: "1:x")

    async def stuck(*_: Any) -> tuple[None, None]:
        await asyncio.sleep(60)
        return None, None

    monkeypatch.setattr(bot, "_download_attachment", stuck)

    class FakeApp:
        def __init__(self) -> None:
            self.bot_data: dict[str, Any] = {}
            self.bot = NS(
                get_me=AsyncMock(return_value=NS(username="b", id=1)),
                set_message_reaction=AsyncMock(),
            )
            self.updater = FakeUpdater(["ok"])
            self.update_queue: asyncio.Queue[NS] = asyncio.Queue()
            self.initialize = self.shutdown = AsyncMock()

        async def start(self) -> None:
            for _ in range(2):
                self.update_queue.put_nowait(photo_message())
            self.worker = asyncio.ensure_future(self.work())
            asyncio.get_running_loop().call_later(
                0.3, os.kill, os.getpid(), signal.SIGTERM
            )

        async def work(self) -> None:
            while not self.update_queue.empty():
                await handle(self.update_queue.get_nowait(), self.bot_data["state"])

        async def stop(self) -> None:
            await self.worker

    app = FakeApp()

    class Builder:
        def __getattr__(self, _: str) -> Callable[..., Any]:
            return lambda *a: self

        def build(self) -> FakeApp:
            return app

    monkeypatch.setattr(Application, "builder", lambda: Builder())
    monkeypatch.setattr(bot, "register_handlers", lambda _: None)
    (tmp_path / "access.json").write_text(
        json.dumps({"dmPolicy": "allowlist", "allowFrom": ["42"]})
    )
    # The bot binds bot.sock in its base folder. macOS refuses a socket path of 104 bytes,
    # which tmp_path alone can exceed, so the base is relative.
    monkeypatch.chdir(tmp_path)
    asyncio.run(asyncio.wait_for(bot.run(Path()), 8))
    assert rows(tmp_path) == [("FILE", None, "download_interrupted")] * 2
    assert (tmp_path / "poll.ok").exists()
