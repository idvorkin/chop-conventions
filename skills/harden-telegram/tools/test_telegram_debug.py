#!/usr/bin/env python3
"""Unit tests for telegram_debug.py pure functions.

Run with: python3 -m unittest test_telegram_debug.py
"""

import os
import json
import sqlite3
import sys
import tempfile
import unittest
from collections.abc import Callable, MutableMapping
from pathlib import Path
from types import TracebackType
from typing import Any, Literal, NoReturn, Self

sys.path.insert(0, str(Path(__file__).parent))

import telegram_debug  # noqa: E402

from telegram_debug import (  # noqa: E402
    REACTION_WHITELIST,
    DoctorReport,
    _default_chat_id,
    _doctor_check_alert_chat,
    _doctor_check_channel_gate,
    _doctor_check_delivery,
    _doctor_check_session_subscription,
    _find_owning_claude,
    _read_bot_token,
    _redact,
    build_direct_request,
    build_react_request,
    build_reply_request,
    classify_bridge_gating,
    classify_bridges,
    classify_delivered_rows,
    parse_bridge_pid,
    parse_env_token,
    parse_iso_ts,
    parse_lsof_cwd,
    parse_proc_stat,
    parse_ps_stat,
    parse_sent_message_id,
    session_subscribed_to_telegram,
    show_undelivered,
)


def make_stat_reader(
    table: dict[int, tuple[str, int]],
) -> Callable[[int], tuple[str, int] | None]:
    """Build a fake stat reader from a {pid: (comm, ppid)} table."""

    def reader(pid: int) -> tuple[str, int] | None:
        return table.get(pid)

    return reader


def make_alive(alive_pids: set[int]) -> Callable[[int], bool]:
    def is_alive(pid: int) -> bool:
        return pid in alive_pids

    return is_alive


class TestParseProcStat(unittest.TestCase):
    def test_simple_comm(self) -> None:
        self.assertEqual(
            parse_proc_stat("123 (claude) S 99 123 99 ...\n"),
            ("claude", 99),
        )

    def test_comm_with_space(self) -> None:
        self.assertEqual(
            parse_proc_stat("123 (my proc) S 99 123 99 ...\n"),
            ("my proc", 99),
        )

    def test_comm_with_inner_parens(self) -> None:
        # The whole point of anchoring on rfind(')') — a naive split on
        # space or on first ')' would truncate the comm mid-string.
        self.assertEqual(
            parse_proc_stat("123 (weird )name) S 99 123 99 ...\n"),
            ("weird )name", 99),
        )

    def test_comm_with_only_parens(self) -> None:
        self.assertEqual(
            parse_proc_stat("7 (()) S 1 0 0 ...\n"),
            ("()", 1),
        )

    def test_missing_parens_returns_none(self) -> None:
        self.assertIsNone(parse_proc_stat("123 bad line\n"))

    def test_truncated_after_comm_returns_none(self) -> None:
        self.assertIsNone(parse_proc_stat("123 (claude)"))

    def test_non_numeric_ppid_returns_none(self) -> None:
        self.assertIsNone(parse_proc_stat("123 (claude) S ??? 123 99 ...\n"))

    def test_empty_string_returns_none(self) -> None:
        self.assertIsNone(parse_proc_stat(""))


class TestFindOwningClaude(unittest.TestCase):
    def test_direct_child_of_claude(self) -> None:
        table = {
            100: ("bun", 99),
            99: ("claude", 1),
        }
        self.assertEqual(
            _find_owning_claude(100, stat_reader=make_stat_reader(table)), 99
        )

    def test_grandchild_through_shell(self) -> None:
        table = {
            200: ("python3", 150),
            150: ("bash", 99),
            99: ("claude", 1),
        }
        self.assertEqual(
            _find_owning_claude(200, stat_reader=make_stat_reader(table)), 99
        )

    def test_no_claude_ancestor(self) -> None:
        table = {
            200: ("bun", 150),
            150: ("systemd", 1),
        }
        self.assertIsNone(_find_owning_claude(200, stat_reader=make_stat_reader(table)))

    def test_process_vanished_mid_walk(self) -> None:
        # pid 150 is missing from the table — simulates a race where a parent
        # exited between the pgrep result and the stat read.
        table = {
            200: ("bun", 150),
        }
        self.assertIsNone(_find_owning_claude(200, stat_reader=make_stat_reader(table)))

    def test_nearest_claude_wins_when_nested(self) -> None:
        # Two claude in the ancestry — return the nearest one, not the outermost.
        table = {
            300: ("bun", 250),
            250: ("claude", 200),
            200: ("bash", 100),
            100: ("claude", 1),
        }
        self.assertEqual(
            _find_owning_claude(300, stat_reader=make_stat_reader(table)), 250
        )

    def test_matches_claude_code_shim(self) -> None:
        # Linux truncates comm to 15 chars; launchers like `claude-code` or
        # `claude-1m` show up as-is and must still be recognized.
        table = {
            100: ("bun", 99),
            99: ("claude-code", 1),
        }
        self.assertEqual(
            _find_owning_claude(100, stat_reader=make_stat_reader(table)), 99
        )

    def test_loop_guard(self) -> None:
        # Impossible in practice, but a pid-reuse race could in theory produce
        # a cycle. The guard returns None instead of spinning forever.
        table = {
            10: ("a", 20),
            20: ("b", 10),
        }
        self.assertIsNone(_find_owning_claude(10, stat_reader=make_stat_reader(table)))


class TestClassifyBridges(unittest.TestCase):
    def test_single_bridge_owned_by_us(self) -> None:
        table = {
            500: ("bun", 400),
            400: ("bun", 300),
            300: ("claude", 1),
        }
        bridges = classify_bridges(
            [500],
            our_claude_pid=300,
            stat_reader=make_stat_reader(table),
            is_alive=make_alive({300}),
        )
        self.assertEqual(len(bridges), 1)
        self.assertEqual(bridges[0]["classification"], "ours")
        self.assertEqual(bridges[0]["owning_claude"], 300)

    def test_multi_session_ours_plus_other(self) -> None:
        # The scenario that tripped up the old doctor: two legitimate bridges,
        # one per Claude session, neither a zombie.
        table = {
            500: ("bun", 400),
            400: ("bun", 300),
            300: ("claude", 1),
            600: ("bun", 550),
            550: ("bun", 290),
            290: ("claude", 1),
        }
        bridges = classify_bridges(
            [500, 600],
            our_claude_pid=300,
            stat_reader=make_stat_reader(table),
            is_alive=make_alive({300, 290}),
        )
        by_pid = {b["pid"]: b for b in bridges}
        self.assertEqual(by_pid[500]["classification"], "ours")
        self.assertEqual(by_pid[600]["classification"], "other-session")

    def test_bridge_whose_claude_died_is_orphaned(self) -> None:
        table = {
            500: ("bun", 400),
            400: ("bun", 290),
            290: ("claude", 1),
        }
        bridges = classify_bridges(
            [500],
            our_claude_pid=300,
            stat_reader=make_stat_reader(table),
            is_alive=make_alive(set()),  # no one alive
        )
        self.assertEqual(bridges[0]["classification"], "orphaned")

    def test_bridge_with_no_claude_ancestor_is_orphaned(self) -> None:
        table = {
            500: ("bun", 1),
        }
        bridges = classify_bridges(
            [500],
            our_claude_pid=300,
            stat_reader=make_stat_reader(table),
            is_alive=make_alive({300}),
        )
        self.assertEqual(bridges[0]["classification"], "orphaned")
        self.assertIsNone(bridges[0]["owning_claude"])

    def test_two_bridges_both_owned_by_us_is_true_zombie(self) -> None:
        # Actual duplicate within a single session — this IS a failure.
        table = {
            500: ("bun", 400),
            400: ("bun", 300),
            600: ("bun", 550),
            550: ("bun", 300),
            300: ("claude", 1),
        }
        bridges = classify_bridges(
            [500, 600],
            our_claude_pid=300,
            stat_reader=make_stat_reader(table),
            is_alive=make_alive({300}),
        )
        self.assertEqual(
            [b["classification"] for b in bridges],
            ["ours", "ours"],
        )

    def test_empty_pid_list(self) -> None:
        self.assertEqual(
            classify_bridges(
                [],
                our_claude_pid=300,
                stat_reader=make_stat_reader({}),
                is_alive=make_alive({300}),
            ),
            [],
        )

    def test_doctor_run_from_cron_has_no_our_claude(self) -> None:
        # When our_claude_pid is None, every bridge with a live claude
        # ancestor is "other-session"; bridges with no ancestry are orphaned.
        table = {
            500: ("bun", 300),
            300: ("claude", 1),
        }
        bridges = classify_bridges(
            [500],
            our_claude_pid=None,
            stat_reader=make_stat_reader(table),
            is_alive=make_alive({300}),
        )
        self.assertEqual(bridges[0]["classification"], "other-session")


class TestSessionSubscribedToTelegram(unittest.TestCase):
    def test_plain_claude_is_not_subscribed(self) -> None:
        self.assertFalse(
            session_subscribed_to_telegram(["claude", "--dangerously-skip-permissions"])
        )

    def test_channels_flag_with_telegram_plugin(self) -> None:
        self.assertTrue(
            session_subscribed_to_telegram(
                [
                    "claude",
                    "--dangerously-skip-permissions",
                    "--channels",
                    "plugin:telegram@claude-plugins-official",
                ]
            )
        )

    def test_channels_flag_equals_form(self) -> None:
        self.assertTrue(
            session_subscribed_to_telegram(
                ["claude", "--channels=plugin:telegram@claude-plugins-official"]
            )
        )

    def test_channels_with_comma_separated_list(self) -> None:
        self.assertTrue(
            session_subscribed_to_telegram(
                [
                    "claude",
                    "--channels",
                    "plugin:other-channel,plugin:telegram@claude-plugins-official",
                ]
            )
        )

    def test_channels_with_unrelated_plugin(self) -> None:
        self.assertFalse(
            session_subscribed_to_telegram(
                ["claude", "--channels", "plugin:slack@somewhere"]
            )
        )

    def test_channels_case_insensitive(self) -> None:
        self.assertTrue(
            session_subscribed_to_telegram(
                ["claude", "--channels", "plugin:Telegram@official"]
            )
        )

    def test_channels_flag_with_no_value_is_ignored(self) -> None:
        # Trailing --channels with nothing after it shouldn't crash or match.
        self.assertFalse(session_subscribed_to_telegram(["claude", "--channels"]))

    def test_empty_argv(self) -> None:
        self.assertFalse(session_subscribed_to_telegram([]))


class TestParseEnvToken(unittest.TestCase):
    def test_plain_assignment(self) -> None:
        self.assertEqual(parse_env_token("TELEGRAM_BOT_TOKEN=123:abc\n"), "123:abc")

    def test_double_quoted(self) -> None:
        self.assertEqual(parse_env_token('TELEGRAM_BOT_TOKEN="123:abc"\n'), "123:abc")

    def test_single_quoted(self) -> None:
        self.assertEqual(parse_env_token("TELEGRAM_BOT_TOKEN='123:abc'\n"), "123:abc")

    def test_export_prefix(self) -> None:
        # `.env` files copied from shell profiles often carry `export`.
        self.assertEqual(
            parse_env_token("export TELEGRAM_BOT_TOKEN=123:abc\n"), "123:abc"
        )

    def test_trailing_whitespace(self) -> None:
        self.assertEqual(parse_env_token("TELEGRAM_BOT_TOKEN=123:abc   \n"), "123:abc")

    def test_inline_comment_unquoted(self) -> None:
        # Unquoted values take a `#` as an inline comment boundary.
        self.assertEqual(
            parse_env_token("TELEGRAM_BOT_TOKEN=123:abc # prod token\n"),
            "123:abc",
        )

    def test_hash_inside_quoted_value_kept(self) -> None:
        # Quoted values are literal — no comment stripping.
        self.assertEqual(parse_env_token('TELEGRAM_BOT_TOKEN="abc#def"\n'), "abc#def")

    def test_ignores_comment_lines_before_match(self) -> None:
        text = "# leading comment\nOTHER_VAR=foo\nTELEGRAM_BOT_TOKEN=123:abc\n"
        self.assertEqual(parse_env_token(text), "123:abc")

    def test_substring_collision_rejected(self) -> None:
        # A different var whose name *contains* TELEGRAM_BOT_TOKEN must not match.
        self.assertIsNone(parse_env_token("OLD_TELEGRAM_BOT_TOKEN=stale\n"))

    def test_missing_returns_none(self) -> None:
        self.assertIsNone(parse_env_token("OTHER=x\n"))

    def test_empty_input(self) -> None:
        self.assertIsNone(parse_env_token(""))


class TestReadBotToken(unittest.TestCase):
    def test_missing_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError) as ctx:
                _read_bot_token(Path(d) / "nonexistent.env")
            self.assertIn("token file missing", str(ctx.exception))

    def test_present_but_no_token_key_raises(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text("OTHER=foo\n")
            with self.assertRaises(RuntimeError) as ctx:
                _read_bot_token(env)
            self.assertIn("TELEGRAM_BOT_TOKEN=", str(ctx.exception))

    def test_reads_plain_value(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text("TELEGRAM_BOT_TOKEN=999:xyz\n")
            self.assertEqual(_read_bot_token(env), "999:xyz")


class TestDefaultChatId(unittest.TestCase):
    def test_explicit_private_destination_rechecked_against_current_policy(
        self,
    ) -> None:
        from unittest.mock import patch

        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(
                os.environ,
                {
                    "TELEGRAM_STATE_DIR": d,
                    "TELEGRAM_ALERT_CHAT_ID": "42",
                },
            ),
        ):
            access = Path(d) / "access.json"
            access.write_text(
                json.dumps({"dmPolicy": "allowlist", "allowFrom": ["42"]})
            )
            self.assertEqual(_default_chat_id(), "42")
            access.write_text(json.dumps({"dmPolicy": "allowlist", "allowFrom": []}))
            self.assertIsNone(_default_chat_id())
            os.environ["TELEGRAM_ALERT_CHAT_ID"] = "-42"
            access.write_text(
                json.dumps({"dmPolicy": "allowlist", "allowFrom": ["-42"]})
            )
            self.assertIsNone(_default_chat_id())
            os.environ.pop("TELEGRAM_ALERT_CHAT_ID")
            self.assertIsNone(_default_chat_id())


class TestBuildDirectRequest(unittest.TestCase):
    def test_url_shape(self) -> None:
        url, _ = build_direct_request("T0KEN", "123", "hi")
        self.assertEqual(url, "https://api.telegram.org/botT0KEN/sendMessage")

    def test_tag_prefix(self) -> None:
        _, body = build_direct_request("T", "123", "hello")
        self.assertIn(b"text=%5Bdirect-send%5D+hello", body)

    def test_chat_id_int_coerced_to_str(self) -> None:
        # urlencode accepts ints, but pin the coercion contract.
        chat_id: Any = 456
        _, body = build_direct_request("T", chat_id, "x")
        self.assertIn(b"chat_id=456", body)

    def test_unicode_text_roundtrips(self) -> None:
        _, body = build_direct_request("T", "1", "héllo 🚨")
        # Body must decode back to the same string after urldecode.
        import urllib.parse

        decoded = dict(urllib.parse.parse_qsl(body.decode()))
        self.assertEqual(decoded["text"], "[direct-send] héllo 🚨")

    def test_double_tagging_allowed(self) -> None:
        # Passing an already-tagged message produces a doubled tag. This is
        # the documented behavior — don't silently strip.
        _, body = build_direct_request("T", "1", "[direct-send] already")
        decoded_body = body.decode()
        self.assertIn("%5Bdirect-send%5D+%5Bdirect-send%5D+already", decoded_body)


class TestRedact(unittest.TestCase):
    def test_replaces_token(self) -> None:
        self.assertEqual(
            _redact("error: got 401 for bot12345:abc/sendMessage", "12345:abc"),
            "error: got 401 for bot<redacted>/sendMessage",
        )

    def test_noop_when_token_absent(self) -> None:
        self.assertEqual(_redact("network timeout", "12345:abc"), "network timeout")

    def test_empty_token_is_noop(self) -> None:
        self.assertEqual(_redact("anything", ""), "anything")


class TestBuildReplyRequest(unittest.TestCase):
    def test_url_shape(self) -> None:
        url, _ = build_reply_request("T0KEN", "123", "hi", 42)
        self.assertEqual(url, "https://api.telegram.org/botT0KEN/sendMessage")

    def test_no_direct_send_tag(self) -> None:
        # Unlike build_direct_request, send-reply must NOT auto-tag. This
        # is a contract: replies route through the normal conversation.
        _, body = build_reply_request("T", "123", "hello", 42)
        self.assertNotIn(b"direct-send", body)
        self.assertIn(b"text=hello", body)

    def test_reply_to_message_id_present(self) -> None:
        _, body = build_reply_request("T", "123", "hi", 42)
        self.assertIn(b"reply_to_message_id=42", body)

    def test_reply_to_coerced_to_int(self) -> None:
        # Guards against accidentally allowing arbitrary strings through
        # as reply_to_message_id — int() will raise on bad input.
        with self.assertRaises((TypeError, ValueError)):
            reply_to: Any = "not-an-int"
            build_reply_request("T", "1", "hi", reply_to)

    def test_unicode_roundtrips(self) -> None:
        import urllib.parse

        _, body = build_reply_request("T", "1", "héllo 🎉", 7)
        decoded = dict(urllib.parse.parse_qsl(body.decode()))
        self.assertEqual(decoded["text"], "héllo 🎉")


class TestBuildReactRequest(unittest.TestCase):
    def test_url_shape(self) -> None:
        url, _ = build_react_request("T0KEN", "123", 42, "👍")
        self.assertEqual(url, "https://api.telegram.org/botT0KEN/setMessageReaction")

    def test_reaction_json_shape(self) -> None:
        import urllib.parse

        _, body = build_react_request("T", "123", 42, "🔥")
        decoded = dict(urllib.parse.parse_qsl(body.decode()))
        self.assertEqual(decoded["chat_id"], "123")
        self.assertEqual(decoded["message_id"], "42")
        # `reaction` is a JSON-encoded list per Bot API.
        import json as _json

        reaction = _json.loads(decoded["reaction"])
        self.assertEqual(reaction, [{"type": "emoji", "emoji": "🔥"}])


class TestReactionWhitelist(unittest.TestCase):
    def test_contains_common_reactions(self) -> None:
        for emoji in ("👍", "🎉", "👀", "🫡", "🔥", "❤", "😁"):
            self.assertIn(emoji, REACTION_WHITELIST)

    def test_contains_larry_bead_consumer_reactions(self) -> None:
        # These three are used by larry-bead (igor2) — capture (✍), close (🏆),
        # cancel (🗑). Regressing any of them is a silent consumer break since
        # the client-side rejection fires before any Bot API round-trip.
        for emoji in ("\u270d", "\U0001f3c6", "\U0001f5d1"):  # ✍ 🏆 🗑
            self.assertIn(emoji, REACTION_WHITELIST)


class TestParseSentMessageId(unittest.TestCase):
    def test_happy_path(self) -> None:
        body = '{"ok":true,"result":{"message_id":555,"date":1}}'
        self.assertEqual(parse_sent_message_id(body), 555)

    def test_missing_result(self) -> None:
        self.assertIsNone(parse_sent_message_id('{"ok":false}'))

    def test_missing_message_id(self) -> None:
        self.assertIsNone(parse_sent_message_id('{"ok":true,"result":{}}'))

    def test_malformed_json(self) -> None:
        self.assertIsNone(parse_sent_message_id("not-json"))

    def test_empty_string(self) -> None:
        self.assertIsNone(parse_sent_message_id(""))


class _FakeResponse:
    """Minimal stand-in for the object urllib.request.urlopen yields."""

    def __init__(self, *, status: int = 200, body: str = "{}") -> None:
        self.status = status
        self._body = body.encode()

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> Literal[False]:
        return False


def _patch_token(
    monkey_env: MutableMapping[str, str], token: str = "T0KEN"
) -> tempfile.TemporaryDirectory[str]:
    """Write a .env file and point HOME at it for _read_bot_token to find."""
    tmp = tempfile.TemporaryDirectory()
    home = Path(tmp.name)
    env_dir = home / ".claude" / "channels" / "telegram"
    env_dir.mkdir(parents=True)
    (env_dir / ".env").write_text(f"TELEGRAM_BOT_TOKEN={token}\n")
    monkey_env["HOME"] = str(home)
    return tmp


class TestSendReply(unittest.TestCase):
    def setUp(self) -> None:
        self._old_home = os.environ.get("HOME")
        self._tmp = _patch_token(os.environ)

    def tearDown(self) -> None:
        self._tmp.cleanup()
        if self._old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._old_home

    def test_success_prints_new_message_id(self) -> None:
        import io
        import telegram_debug as td

        captured = {}

        def fake_urlopen(
            url: str, data: bytes | None = None, timeout: float = 0
        ) -> _FakeResponse:
            captured["url"] = url
            captured["data"] = data
            return _FakeResponse(
                status=200,
                body='{"ok":true,"result":{"message_id":777,"date":1}}',
            )

        old_urlopen = __import__("urllib.request").request.urlopen
        __import__("urllib.request").request.urlopen = fake_urlopen
        try:
            buf = io.StringIO()
            old_stdout = sys.stdout
            sys.stdout = buf
            try:
                rc = td.send_reply("hi there", chat_id="999", reply_to=42)
            finally:
                sys.stdout = old_stdout
        finally:
            __import__("urllib.request").request.urlopen = old_urlopen

        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "777")
        # Sanity: the token was read and the URL includes sendMessage.
        self.assertIn("/sendMessage", captured["url"])
        self.assertIn(b"reply_to_message_id=42", captured["data"])

    def test_missing_token_fails(self) -> None:
        import telegram_debug as td

        # Point HOME at an empty dir so _read_bot_token raises.
        empty = tempfile.TemporaryDirectory()
        old_home = os.environ["HOME"]
        os.environ["HOME"] = empty.name
        try:
            rc = td.send_reply("hi", chat_id="999", reply_to=1)
        finally:
            os.environ["HOME"] = old_home
            empty.cleanup()
        self.assertEqual(rc, 1)

    def test_missing_chat_id_fails(self) -> None:
        import telegram_debug as td

        rc = td.send_reply("hi", chat_id="", reply_to=1)
        self.assertEqual(rc, 1)


class TestSetReaction(unittest.TestCase):
    def setUp(self) -> None:
        self._old_home = os.environ.get("HOME")
        self._tmp = _patch_token(os.environ)

    def tearDown(self) -> None:
        self._tmp.cleanup()
        if self._old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._old_home

    def test_success_path(self) -> None:
        import telegram_debug as td

        captured = {}

        def fake_urlopen(
            url: str, data: bytes | None = None, timeout: float = 0
        ) -> _FakeResponse:
            captured["url"] = url
            captured["data"] = data
            return _FakeResponse(status=200, body='{"ok":true,"result":true}')

        old_urlopen = __import__("urllib.request").request.urlopen
        __import__("urllib.request").request.urlopen = fake_urlopen
        try:
            rc = td.set_reaction("👍", chat_id="999", message_id=42)
        finally:
            __import__("urllib.request").request.urlopen = old_urlopen

        self.assertEqual(rc, 0)
        self.assertIn("/setMessageReaction", captured["url"])

    def test_emoji_not_in_whitelist_fails_before_network(self) -> None:
        import telegram_debug as td

        # If this ever reaches the network, it means whitelist validation
        # was skipped — guard that by making urlopen explode.
        def poison(*a: object, **k: object) -> NoReturn:
            raise AssertionError("urlopen must not be called for whitelist rejection")

        old_urlopen = __import__("urllib.request").request.urlopen
        __import__("urllib.request").request.urlopen = poison
        try:
            # Picked a plausible but non-whitelisted emoji.
            rc = td.set_reaction("🧇", chat_id="999", message_id=42)
        finally:
            __import__("urllib.request").request.urlopen = old_urlopen

        self.assertEqual(rc, 1)

    def test_missing_token_fails(self) -> None:
        import telegram_debug as td

        empty = tempfile.TemporaryDirectory()
        old_home = os.environ["HOME"]
        os.environ["HOME"] = empty.name
        try:
            rc = td.set_reaction("👍", chat_id="999", message_id=42)
        finally:
            os.environ["HOME"] = old_home
            empty.cleanup()
        self.assertEqual(rc, 1)

    def test_missing_chat_id_fails(self) -> None:
        import telegram_debug as td

        rc = td.set_reaction("👍", chat_id="", message_id=42)
        self.assertEqual(rc, 1)


class TestShowUndelivered(unittest.TestCase):
    """Drive show_undelivered via the LARRY_TELEGRAM_DIR env var it honors."""

    COLUMNS = (
        "id INTEGER PRIMARY KEY, ts TEXT, chat_id TEXT, message_id TEXT,"
        " user_id TEXT, username TEXT, message_type TEXT, text TEXT,"
        " attachment_kind TEXT, attachment_file_id TEXT, attachment_mime TEXT,"
        " attachment_name TEXT, gate_action TEXT, delivered INTEGER DEFAULT 0"
    )

    def _with_db(
        self, rows: list[tuple[str, str, int]]
    ) -> tempfile.TemporaryDirectory[str]:
        """rows: list of (text, gate_action, delivered) tuples."""
        tmp = tempfile.TemporaryDirectory()
        db = Path(tmp.name) / "inbound.db"
        con = sqlite3.connect(db)
        con.execute(f"CREATE TABLE inbound ({self.COLUMNS})")
        con.executemany(
            "INSERT INTO inbound (ts, chat_id, message_type, text, gate_action, delivered)"
            " VALUES ('2026-07-21T00:00:00+00:00', '42', 'message', ?, ?, ?)",
            rows,
        )
        con.commit()
        con.close()
        return tmp  # caller keeps reference alive

    def _run(self, tmp_dir: str) -> tuple[int, str]:
        import contextlib
        import io

        old = os.environ.get("LARRY_TELEGRAM_DIR")
        os.environ["LARRY_TELEGRAM_DIR"] = tmp_dir
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = show_undelivered()
        finally:
            if old is None:
                del os.environ["LARRY_TELEGRAM_DIR"]
            else:
                os.environ["LARRY_TELEGRAM_DIR"] = old
        return rc, buf.getvalue()

    def test_filters_out_non_allowed_rows(self) -> None:
        """Emergency reads must never surface dropped/pairing rows — that's
        the prompt-injection surface (unauthorized senders read raw in
        degraded mode). Only gate_action='allow' rows come back."""
        import json as _json

        tmp = self._with_db(
            [
                ("legit message", "allow", 0),
                ("injection attempt from stranger", "drop", 0),
                ("pair me", "pair", 0),
            ]
        )
        try:
            rc, out = self._run(tmp.name)
        finally:
            tmp.cleanup()
        self.assertEqual(rc, 0)
        rows = _json.loads(out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "legit message")

    def test_delivered_rows_excluded(self) -> None:
        import json as _json

        tmp = self._with_db(
            [
                ("already delivered", "allow", 1),
                ("still pending", "allow", 0),
            ]
        )
        try:
            rc, out = self._run(tmp.name)
        finally:
            tmp.cleanup()
        self.assertEqual(rc, 0)
        rows = _json.loads(out)
        self.assertEqual([r["text"] for r in rows], ["still pending"])

    def test_missing_db_returns_error(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            rc, out = self._run(d)
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")


class TestParseBridgePid(unittest.TestCase):
    def test_host_pid_starttime(self) -> None:
        self.assertEqual(parse_bridge_pid("c-5001:4242:1753100000000"), 4242)

    def test_session_uuid_returns_none(self) -> None:
        # Session-id stamps have no colon structure — matched by equality,
        # not pid extraction.
        self.assertIsNone(parse_bridge_pid("c21f2a53-b3c9-40cf-a31a-f0fb59e781dd"))

    def test_non_numeric_pid_returns_none(self) -> None:
        self.assertIsNone(parse_bridge_pid("host:notapid:123"))

    def test_wrong_arity_returns_none(self) -> None:
        self.assertIsNone(parse_bridge_pid("host:123"))
        self.assertIsNone(parse_bridge_pid("a:1:2:3"))

    def test_empty_returns_none(self) -> None:
        self.assertIsNone(parse_bridge_pid(""))


class TestParseIsoTs(unittest.TestCase):
    def test_utc_offset_form(self) -> None:
        # telegram_bot.py writes tz-aware UTC isoformat (+00:00).
        self.assertEqual(parse_iso_ts("2026-07-22T10:00:00+00:00"), 1784714400.0)

    def test_z_suffix_form(self) -> None:
        self.assertEqual(parse_iso_ts("2026-07-22T10:00:00Z"), 1784714400.0)

    def test_naive_assumed_utc(self) -> None:
        # A naive ts must NOT be interpreted in local time — the writer's
        # convention is UTC.
        self.assertEqual(parse_iso_ts("2026-07-22T10:00:00"), 1784714400.0)

    def test_fractional_seconds(self) -> None:
        self.assertAlmostEqual(
            parse_iso_ts("2026-07-22T10:00:00.500+00:00") or 0.0, 1784714400.5
        )

    def test_garbage_returns_none(self) -> None:
        self.assertIsNone(parse_iso_ts("not-a-timestamp"))

    def test_empty_returns_none(self) -> None:
        self.assertIsNone(parse_iso_ts(""))


class TestClassifyDeliveredRows(unittest.TestCase):
    NOW = 1784714400.0  # 2026-07-22T10:00:00Z
    RECENT = "2026-07-22T09:30:00+00:00"  # 30 min before NOW
    STALE = "2026-07-21T09:00:00+00:00"  # 25 h before NOW

    def classify(
        self,
        rows: list[dict],
        our_identities: set[str] | None = None,
        our_pids: set[int] | None = None,
    ) -> dict[str, list[dict]]:
        return classify_delivered_rows(
            rows,
            our_identities or set(),
            our_pids or set(),
            self.NOW,
            recent_window_s=3600.0,
        )

    def test_null_delivered_to_is_unattributed(self) -> None:
        # Pre-migration rows — never an error.
        rows = [{"id": 1, "ts": self.RECENT, "delivered_to": None}]
        result = self.classify(rows)
        self.assertEqual([r["id"] for r in result["unattributed"]], [1])
        self.assertEqual(result["foreign_recent"], [])

    def test_ours_by_session_id(self) -> None:
        rows = [{"id": 2, "ts": self.RECENT, "delivered_to": "sess-abc"}]
        result = self.classify(rows, our_identities={"sess-abc"})
        self.assertEqual([r["id"] for r in result["ours"]], [2])

    def test_ours_by_pid_fallback(self) -> None:
        rows = [{"id": 3, "ts": self.RECENT, "delivered_to": "c-5001:4242:170000"}]
        result = self.classify(rows, our_pids={4242})
        self.assertEqual([r["id"] for r in result["ours"]], [3])

    def test_foreign_recent_within_window(self) -> None:
        # The 2026-07-22 failure story: a fresh row claimed by another
        # session's bridge.
        rows = [{"id": 5884, "ts": self.RECENT, "delivered_to": "other-session-id"}]
        result = self.classify(rows, our_identities={"sess-abc"}, our_pids={4242})
        self.assertEqual([r["id"] for r in result["foreign_recent"]], [5884])

    def test_foreign_old_is_stale(self) -> None:
        rows = [{"id": 4, "ts": self.STALE, "delivered_to": "other-session-id"}]
        result = self.classify(rows, our_identities={"sess-abc"})
        self.assertEqual([r["id"] for r in result["foreign_stale"]], [4])
        self.assertEqual(result["foreign_recent"], [])

    def test_foreign_unparseable_ts_is_stale_not_red(self) -> None:
        # Documented conservative choice: a clock/format glitch must not
        # page the operator.
        rows = [{"id": 5, "ts": "garbage", "delivered_to": "other"}]
        result = self.classify(rows)
        self.assertEqual([r["id"] for r in result["foreign_stale"]], [5])

    def test_mixed_rows_partition_completely(self) -> None:
        rows = [
            {"id": 1, "ts": self.RECENT, "delivered_to": None},
            {"id": 2, "ts": self.RECENT, "delivered_to": "sess-abc"},
            {"id": 3, "ts": self.RECENT, "delivered_to": "h:4242:1"},
            {"id": 4, "ts": self.RECENT, "delivered_to": "foreign"},
            {"id": 5, "ts": self.STALE, "delivered_to": "foreign"},
        ]
        result = self.classify(rows, our_identities={"sess-abc"}, our_pids={4242})
        self.assertEqual(
            sum(len(v) for v in result.values()), len(rows), "every row lands somewhere"
        )
        self.assertEqual([r["id"] for r in result["foreign_recent"]], [4])


class TestDoctorCheckDelivery(unittest.TestCase):
    """Drive _doctor_check_delivery end-to-end against a temp DB with all
    process discovery injected — no live processes are ever touched."""

    NOW = 1784714400.0  # 2026-07-22T10:00:00Z
    RECENT = "2026-07-22T09:30:00+00:00"

    def _make_db(
        self,
        tmp_dir: str,
        rows: list[tuple[str, str, int, str | None]],
        *,
        with_column: bool = True,
    ) -> None:
        """rows: list of (ts, gate_action, delivered, delivered_to)."""
        db = Path(tmp_dir) / "inbound.db"
        con = sqlite3.connect(db)
        cols = "id INTEGER PRIMARY KEY, ts TEXT, gate_action TEXT, delivered INTEGER DEFAULT 0"
        if with_column:
            cols += ", delivered_to TEXT"
        con.execute(f"CREATE TABLE inbound ({cols})")
        if with_column:
            con.executemany(
                "INSERT INTO inbound (ts, gate_action, delivered, delivered_to)"
                " VALUES (?, ?, ?, ?)",
                rows,
            )
        else:
            con.executemany(
                "INSERT INTO inbound (ts, gate_action, delivered) VALUES (?, ?, ?)",
                [r[:3] for r in rows],
            )
        con.commit()
        con.close()

    def _run(
        self,
        tmp_dir: str,
        *,
        bridge_pids: list[int] | str,
        owning_claude: int | None = 300,
        session_ids: set[str] | None = None,
        stat_table: dict[int, tuple[str, int]] | None = None,
    ) -> DoctorReport:
        report = DoctorReport()
        # Default /proc topology: every bridge pid is a child of OUR claude
        # (pid 300) unless the test supplies its own table.
        if stat_table is not None:
            table = stat_table
        elif isinstance(bridge_pids, list):
            table = {pid: ("bun", 300) for pid in bridge_pids}
        else:
            table = {}
        table.setdefault(300, ("claude", 1))

        _doctor_check_delivery(
            report,
            Path(tmp_dir),
            find_bridge_pids=lambda: bridge_pids,
            find_owning_claude=lambda pid, **kw: owning_claude,
            bridge_session_ids=lambda pids: session_ids or set(),
            stat_reader=lambda pid: table.get(pid),
            is_alive=lambda pid: True,
            now=self.NOW,
        )
        return report

    def test_pre_migration_db_skips_with_note_no_crash(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self._make_db(d, [(self.RECENT, "allow", 1, None)], with_column=False)
            report = self._run(d, bridge_pids=[500])
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("pre-migration" in line for line in report.lines),
            report.lines,
        )

    def test_multi_bridge_race_is_red(self) -> None:
        # Red, not warn: with N bridges racing on one inbound.db, any of
        # them can claim rows meant for this session with zero signal —
        # the race itself is the silent-loss incident (2026-07-22).
        with tempfile.TemporaryDirectory() as d:
            self._make_db(d, [])
            report = self._run(d, bridge_pids=[500, 600, 700])
        self.assertEqual(report.failures, 1)
        self.assertTrue(
            any("delivery race: 3 competing bridges" in line for line in report.lines),
            report.lines,
        )

    def test_single_bridge_no_race_red(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self._make_db(d, [])
            report = self._run(d, bridge_pids=[500])
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("single bridge polling inbound.db" in line for line in report.lines),
            report.lines,
        )

    def test_recent_foreign_delivery_is_red(self) -> None:
        # The failure story this check exists for: fresh rows claimed by a
        # bridge outside this session.
        with tempfile.TemporaryDirectory() as d:
            self._make_db(
                d,
                [
                    (self.RECENT, "allow", 1, "foreign-session-uuid"),
                    (self.RECENT, "allow", 1, "our-session-uuid"),
                ],
            )
            report = self._run(d, bridge_pids=[500], session_ids={"our-session-uuid"})
        self.assertEqual(report.failures, 1)
        self.assertTrue(
            any(
                "recent inbound delivered to foreign session" in line
                for line in report.lines
            ),
            report.lines,
        )

    def test_all_ours_is_green(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self._make_db(
                d,
                [
                    (self.RECENT, "allow", 1, "our-session-uuid"),
                    (self.RECENT, "allow", 1, None),  # pre-migration row
                ],
            )
            report = self._run(d, bridge_pids=[500], session_ids={"our-session-uuid"})
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("1 this session, 1 unattributed" in line for line in report.lines),
            report.lines,
        )

    def test_ours_via_pid_stamp(self) -> None:
        # Bridge stamped hostname:pid:starttime (no session id in its env) —
        # attribution matches via the pid of a bridge owned by our claude.
        with tempfile.TemporaryDirectory() as d:
            self._make_db(d, [(self.RECENT, "allow", 1, "c-5001:500:1753000000000")])
            report = self._run(d, bridge_pids=[500])
        self.assertEqual(report.failures, 0)

    def test_outside_claude_session_skips_attribution(self) -> None:
        # Cron/CI invocation — no session scope, so no foreign judgment.
        with tempfile.TemporaryDirectory() as d:
            self._make_db(d, [(self.RECENT, "allow", 1, "whatever")])
            report = self._run(d, bridge_pids=[500], owning_claude=None)
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("foreign-delivery check skipped" in line for line in report.lines),
            report.lines,
        )

    def test_missing_db_notes_and_returns(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            report = self._run(d, bridge_pids=[500])
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("inbound.db missing" in line for line in report.lines),
            report.lines,
        )

    def test_discovery_failure_skips_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self._make_db(d, [])
            report = self._run(d, bridge_pids="pgrep failed: boom")
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("DELIVERY check skipped" in line for line in report.lines),
            report.lines,
        )


class TestDoctorCheckSessionSubscription(unittest.TestCase):
    """Severity of the --channels check. The pure argv parser is covered by
    TestSessionSubscribedToTelegram; these pin the red/green/skip outcomes
    with process discovery injected."""

    def _run(
        self, *, owning_claude: int | None = 300, argv: list[str] | None
    ) -> DoctorReport:
        report = DoctorReport()
        _doctor_check_session_subscription(
            report,
            find_owning_claude=lambda pid, **kw: owning_claude,
            read_cmdline=lambda pid: argv,
        )
        return report

    def test_without_channels_is_red(self) -> None:
        # Escalated after 2026-07-22: a session resumed without --channels
        # can never surface inbound, and the old ⚠️ still exited 0/green.
        report = self._run(argv=["claude", "--dangerously-skip-permissions"])
        self.assertEqual(report.failures, 1)
        self.assertTrue(
            any("WITHOUT --channels telegram" in line for line in report.lines),
            report.lines,
        )
        # The relaunch hint must survive the escalation.
        self.assertTrue(
            any(
                "--channels plugin:telegram@claude-plugins-official" in line
                for line in report.lines
            ),
            report.lines,
        )

    def test_with_channels_is_green(self) -> None:
        report = self._run(
            argv=[
                "claude",
                "--channels",
                "plugin:telegram@claude-plugins-official",
            ]
        )
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("launched with --channels telegram" in line for line in report.lines),
            report.lines,
        )

    def test_outside_claude_session_skips(self) -> None:
        report = self._run(owning_claude=None, argv=None)
        self.assertEqual(report.failures, 0)

    def test_unreadable_cmdline_warns_not_red(self) -> None:
        report = self._run(argv=None)
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("subscription check skipped" in line for line in report.lines),
            report.lines,
        )


class TestClassifyBridgeGating(unittest.TestCase):
    """Which live bridges belong to a session that actually asked for the
    channel. False = the 2026-09-22 failure (a Gas City role session's bridge
    racing Larry's for Igor's inbound rows)."""

    def _classify(
        self,
        pids: list[int],
        owners: dict[int, int | None],
        cmdlines: dict[int, list[str]],
    ) -> list[dict]:
        return classify_bridge_gating(
            pids,
            find_owning_claude=lambda pid, **kw: owners.get(pid),
            read_cmdline=lambda pid: cmdlines.get(pid),
        )

    def test_gated_bridge(self) -> None:
        rows = self._classify(
            [100],
            {100: 300},
            {300: ["claude", "--channels", "plugin:telegram@claude-plugins-official"]},
        )
        self.assertEqual(rows, [{"pid": 100, "owning_claude": 300, "gated": True}])

    def test_ungated_bridge(self) -> None:
        rows = self._classify([100], {100: 300}, {300: ["claude", "-p", "say ok"]})
        self.assertEqual(rows, [{"pid": 100, "owning_claude": 300, "gated": False}])

    def test_orphaned_bridge_is_unknown(self) -> None:
        rows = self._classify([100], {100: None}, {})
        self.assertEqual(rows, [{"pid": 100, "owning_claude": None, "gated": None}])

    def test_unreadable_cmdline_is_unknown(self) -> None:
        rows = self._classify([100], {100: 300}, {})
        self.assertEqual(rows, [{"pid": 100, "owning_claude": 300, "gated": None}])

    def test_mixed_fleet(self) -> None:
        rows = self._classify(
            [100, 101],
            {100: 300, 101: 301},
            {
                300: ["claude", "--channels=plugin:telegram@m"],
                301: ["claude", "/gas-city-role"],
            },
        )
        self.assertEqual([r["gated"] for r in rows], [True, False])


class TestDoctorCheckChannelGate(unittest.TestCase):
    """Red/green wiring of the CHANNEL GATE section."""

    GATED = ["claude", "--channels", "plugin:telegram@claude-plugins-official"]
    UNGATED = ["claude", "-p", "say ok"]

    def _run(
        self,
        *,
        deployed_src: str | None,
        bridges: list[int] | str,
        cmdlines: dict[int, list[str]],
        force: str | None = None,
    ) -> DoctorReport:
        plugin = Path(self.tmp.name) / "server.ts"
        if deployed_src is not None:
            plugin.write_text(deployed_src)
        report = DoctorReport()
        old = os.environ.pop("TELEGRAM_BRIDGE_FORCE", None)
        if force is not None:
            os.environ["TELEGRAM_BRIDGE_FORCE"] = force
        try:
            _doctor_check_channel_gate(
                report,
                find_bridges=lambda: bridges,
                find_plugin=(
                    (lambda: (plugin, "deadbeef"))
                    if deployed_src is not None
                    else (lambda: None)
                ),
                classify=lambda pids: classify_bridge_gating(
                    pids,
                    find_owning_claude=lambda pid, **kw: pid + 200,
                    read_cmdline=lambda pid: cmdlines.get(pid),
                ),
            )
        finally:
            os.environ.pop("TELEGRAM_BRIDGE_FORCE", None)
            if old is not None:
                os.environ["TELEGRAM_BRIDGE_FORCE"] = old
        return report

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_gate_deployed_and_all_bridges_gated_is_green(self) -> None:
        report = self._run(
            deployed_src="function channelGateDecision() {}",
            bridges=[100],
            cmdlines={300: self.GATED},
        )
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("gate deployed" in line for line in report.lines), report.lines
        )
        self.assertTrue(
            any(
                "all owned by --channels telegram sessions" in line
                for line in report.lines
            ),
            report.lines,
        )

    def test_missing_gate_in_plugin_cache_is_red(self) -> None:
        # Plugin auto-update reverting to upstream vanilla is the known way
        # this happens; it is silent otherwise.
        report = self._run(
            deployed_src="// upstream vanilla, polls telegram itself",
            bridges=[],
            cmdlines={},
        )
        self.assertEqual(report.failures, 1)
        self.assertTrue(
            any("gate MISSING" in line for line in report.lines), report.lines
        )

    def test_ungated_bridge_is_red(self) -> None:
        report = self._run(
            deployed_src="function channelGateDecision() {}",
            bridges=[100, 101],
            cmdlines={300: self.GATED, 301: self.UNGATED},
        )
        self.assertEqual(report.failures, 1)
        self.assertTrue(
            any("ungated bridge pid=101" in line for line in report.lines), report.lines
        )
        self.assertTrue(
            any("kill -TERM 101" in line for line in report.lines), report.lines
        )

    def test_unknown_ancestry_warns_not_red(self) -> None:
        report = self._run(
            deployed_src="function channelGateDecision() {}",
            bridges=[100],
            cmdlines={},
        )
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("gating unknown" in line for line in report.lines), report.lines
        )

    def test_force_override_is_noted(self) -> None:
        report = self._run(
            deployed_src="function channelGateDecision() {}",
            bridges=[],
            cmdlines={},
            force="1",
        )
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("TELEGRAM_BRIDGE_FORCE is set" in line for line in report.lines),
            report.lines,
        )

    def test_no_plugin_cache_warns(self) -> None:
        report = self._run(deployed_src=None, bridges=[], cmdlines={})
        self.assertEqual(report.failures, 0)
        self.assertTrue(
            any("cannot confirm the gate is deployed" in line for line in report.lines),
            report.lines,
        )


def _warn_count(report: DoctorReport) -> int:
    return sum(
        1 for line in report.lines if line.startswith(f"  {telegram_debug.WARN} ")
    )


class TestDoctorCheckAlertChat(unittest.TestCase):
    """direct-send's only default destination is TELEGRAM_ALERT_CHAT_ID —
    the doctor must say so before the Recovery Protocol needs it."""

    def _run(self, *, env_chat: str | None, allow_from: list[str]) -> DoctorReport:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "access.json").write_text(
                json.dumps({"dmPolicy": "allowlist", "allowFrom": allow_from})
            )
            env = {"TELEGRAM_STATE_DIR": d}
            if env_chat is not None:
                env["TELEGRAM_ALERT_CHAT_ID"] = env_chat
            with patch.dict(os.environ, env):
                if env_chat is None:
                    os.environ.pop("TELEGRAM_ALERT_CHAT_ID", None)
                report = DoctorReport()
                _doctor_check_alert_chat(report)
        return report

    def test_unset_warns_and_names_the_variable(self) -> None:
        report = self._run(env_chat=None, allow_from=["42"])
        self.assertEqual(report.failures, 0)
        self.assertEqual(_warn_count(report), 1)
        self.assertTrue(
            any("TELEGRAM_ALERT_CHAT_ID unset" in line for line in report.lines),
            report.lines,
        )

    def test_set_but_not_allowlisted_is_red(self) -> None:
        report = self._run(env_chat="42", allow_from=["7"])
        self.assertEqual(report.failures, 1)

    def test_authorized_is_green(self) -> None:
        report = self._run(env_chat="42", allow_from=["42"])
        self.assertEqual(report.failures, 0)
        self.assertEqual(_warn_count(report), 0)


class TestParsePsStat(unittest.TestCase):
    def test_macos_full_path_comm_reduced_to_basename(self) -> None:
        self.assertEqual(parse_ps_stat("16123 /opt/homebrew/bin/zsh\n"), ("zsh", 16123))

    def test_bare_comm(self) -> None:
        self.assertEqual(parse_ps_stat("    1 claude\n"), ("claude", 1))

    def test_comm_path_with_spaces(self) -> None:
        self.assertEqual(
            parse_ps_stat(
                "39890 /Applications/Claude.app/Contents/MacOS/Claude Helper"
            ),
            ("Claude Helper", 39890),
        )

    def test_malformed(self) -> None:
        self.assertIsNone(parse_ps_stat(""))
        self.assertIsNone(parse_ps_stat("123"))
        self.assertIsNone(parse_ps_stat("abc claude"))


class TestParseLsofCwd(unittest.TestCase):
    def test_field_output(self) -> None:
        self.assertEqual(
            parse_lsof_cwd("p36143\nfcwd\nn/Users/x/plugins/telegram/0.0.5\n"),
            "/Users/x/plugins/telegram/0.0.5",
        )

    def test_no_name_field(self) -> None:
        self.assertIsNone(parse_lsof_cwd("p36143\nfcwd\n"))
        self.assertIsNone(parse_lsof_cwd(""))


class _FakeCompleted:
    def __init__(self, stdout: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.returncode = returncode


class TestNoProcfsFallback(unittest.TestCase):
    """macOS path: no /proc, so comm/ppid/argv come from `ps` and cwd from
    `lsof`. subprocess.run is always mocked — these never touch the real
    process table and nothing here can signal a process."""

    def setUp(self) -> None:
        from unittest.mock import patch

        self.calls: list[list[str]] = []
        self.responses: dict[tuple[str, str], _FakeCompleted] = {}

        def fake_run(argv: list[str], **kwargs: object) -> _FakeCompleted:
            self.calls.append(list(argv))
            tool = os.path.basename(argv[0])
            if tool == "ps":
                key = ("ps:" + argv[argv.index("-o") + 1], argv[-1])
            elif tool == "lsof":
                key = ("lsof", argv[argv.index("-p") + 1])
            elif tool == "pgrep":
                key = ("pgrep", "")
            else:
                raise AssertionError(f"unexpected subprocess: {argv}")
            return self.responses.get(key, _FakeCompleted(returncode=1))

        for target, value in (
            ("telegram_debug._have_procfs", lambda: False),
            ("telegram_debug._tool_path", lambda name: f"/fake/{name}"),
            ("telegram_debug.subprocess.run", fake_run),
        ):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)

    def _proc(
        self,
        pid: int,
        ppid: int,
        comm: str,
        command: str | None = None,
        cwd: str | None = None,
    ) -> None:
        self.responses[("ps:ppid=,comm=", str(pid))] = _FakeCompleted(
            f"{ppid} {comm}\n"
        )
        if command is not None:
            self.responses[("ps:command=", str(pid))] = _FakeCompleted(command + "\n")
        if cwd is not None:
            self.responses[("lsof", str(pid))] = _FakeCompleted(
                f"p{pid}\nfcwd\nn{cwd}\n"
            )

    def test_supported_when_ps_and_lsof_exist(self) -> None:
        self.assertIsNone(telegram_debug.process_introspection_error())

    def test_owning_claude_walk_uses_ps(self) -> None:
        self._proc(500, 400, "/usr/local/bin/bun")
        self._proc(400, 300, "/bin/zsh")
        self._proc(300, 1, "claude")
        self.assertEqual(
            _find_owning_claude(500, stat_reader=telegram_debug._read_proc_stat), 300
        )

    def test_dead_pid_reads_as_none(self) -> None:
        self.assertIsNone(telegram_debug._read_proc_stat(999))
        self.assertIsNone(telegram_debug._read_proc_cmdline(999))
        self.assertIsNone(telegram_debug._proc_cwd("999"))

    def test_cmdline_from_ps_finds_channels_flag(self) -> None:
        self._proc(
            300,
            1,
            "claude",
            command="claude --channels plugin:telegram@claude-plugins-official",
        )
        argv = telegram_debug._read_proc_cmdline(300)
        assert argv is not None
        self.assertTrue(session_subscribed_to_telegram(argv))

    def test_bridge_discovery_filters_by_lsof_cwd(self) -> None:
        self.responses[("pgrep", "")] = _FakeCompleted("500\n501\n")
        self._proc(
            500,
            300,
            "bun",
            cwd="/h/.claude/plugins/cache/claude-plugins-official/telegram/0.0.5",
        )
        self._proc(501, 300, "bun", cwd="/h/gits/unrelated-project")
        self.assertEqual(telegram_debug._find_telegram_bridge_pids(), [500])

    def test_only_read_only_tools_are_invoked(self) -> None:
        self.responses[("pgrep", "")] = _FakeCompleted("500\n")
        self._proc(500, 300, "bun", cwd="/x")
        telegram_debug._find_telegram_bridge_pids()
        telegram_debug._read_proc_stat(500)
        self.assertTrue(self.calls)
        for argv in self.calls:
            self.assertIn(os.path.basename(argv[0]), {"ps", "lsof", "pgrep"})


class TestUnsupportedOsIsLoud(unittest.TestCase):
    """No /proc and no ps/lsof: the doctor must warn, not print quiet notes."""

    def setUp(self) -> None:
        from unittest.mock import patch

        def no_subprocess(*a: object, **kw: object) -> NoReturn:
            raise AssertionError("no subprocess expected on an unsupported host")

        for target, value in (
            ("telegram_debug._have_procfs", lambda: False),
            ("telegram_debug._tool_path", lambda name: None),
            ("telegram_debug.subprocess.run", no_subprocess),
        ):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)

    def test_server_ts_section_warns(self) -> None:
        report = DoctorReport()
        telegram_debug._doctor_check_server_ts(report)
        self.assertEqual(report.failures, 0)
        self.assertEqual(_warn_count(report), 1)
        self.assertTrue(
            any(
                "bridge checks unsupported on this OS" in line for line in report.lines
            ),
            report.lines,
        )

    def test_bridge_discovery_returns_the_reason(self) -> None:
        result = telegram_debug._find_telegram_bridge_pids()
        self.assertIsInstance(result, str)
        self.assertIn("unsupported on this OS", result)

    def test_session_section_warns(self) -> None:
        report = DoctorReport()
        _doctor_check_session_subscription(report)
        self.assertEqual(_warn_count(report), 1)
        self.assertTrue(
            any("unsupported on this OS" in line for line in report.lines),
            report.lines,
        )


class TestSkillDocMatchesCode(unittest.TestCase):
    """SKILL.md claims that have drifted from the code before."""

    SKILL = (Path(__file__).parent.parent / "SKILL.md").read_text()

    def test_no_bare_source_dir_expansion_in_shell_snippets(self) -> None:
        # The server/ default lives in Python (_source_dir); an unset
        # $TELEGRAM_SOURCE_DIR in shell expands to "" and yields "/server.ts".
        import re

        blocks = re.findall(r"```bash\n(.*?)```", self.SKILL, flags=re.S)
        self.assertTrue(blocks)
        for block in blocks:
            self.assertNotIn('"$TELEGRAM_SOURCE_DIR/', block)

    def test_documents_the_direct_send_default(self) -> None:
        self.assertIn("TELEGRAM_ALERT_CHAT_ID", self.SKILL)

    def test_no_broadcast_kill_recipe_for_the_bot(self) -> None:
        self.assertNotIn("**Fix:** `pkill", self.SKILL)


if __name__ == "__main__":
    unittest.main()
