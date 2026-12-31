"""Unit tests for sender authorization before Desktop/gateway routing and sender-isolated pending queue."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

# Ensure Hermes's gateway package is importable when running outside the hermes-agent checkout.
_HERMES_CANDIDATES = [
    os.environ.get("HERMES_AGENT_PATH", ""),
    str(Path.home() / ".hermes" / "hermes-agent"),
    str(Path.home() / "code" / "hermes-agent"),
]
for _candidate in _HERMES_CANDIDATES:
    if _candidate and (Path(_candidate) / "gateway" / "platforms" / "base.py").is_file():
        if _candidate not in sys.path:
            sys.path.insert(0, _candidate)
        break

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("hermes_cello_plugin", _PLUGIN_ROOT / "__init__.py")
assert _SPEC is not None and _SPEC.loader is not None
cello_plugin = importlib.util.module_from_spec(_SPEC)
sys.modules["hermes_cello_plugin"] = cello_plugin
_SPEC.loader.exec_module(cello_plugin)

from gateway.config import PlatformConfig  # noqa: E402
from gateway.platform_registry import PlatformEntry, platform_registry  # noqa: E402
from gateway.platforms.base import MessageEvent, MessageType  # noqa: E402

if not platform_registry.is_registered("cello"):
    platform_registry.register(
        PlatformEntry(
            name="cello",
            label="CELLO",
            adapter_factory=lambda cfg: cello_plugin.CelloAdapter(cfg),
            check_fn=cello_plugin.check_cello_requirements,
            allowed_users_env="CELLO_ALLOWED_USERS",
            allow_all_env="CELLO_ALLOW_ALL_USERS",
        )
    )


def _make_adapter(home: Path, *, extra: dict | None = None) -> cello_plugin.CelloAdapter:
    cfg = PlatformConfig(
        enabled=True,
        extra={"agent_name": "test-agent", **(extra or {})},
    )
    adapter = cello_plugin.CelloAdapter(cfg, home=home)
    return adapter


class SenderAuthAndQueueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.home = Path(self._tmpdir.name)
        self._saved_env = {
            k: os.environ.get(k)
            for k in (
                "CELLO_ALLOWED_USERS",
                "CELLO_ALLOW_ALL_USERS",
                "GATEWAY_ALLOWED_USERS",
                "GATEWAY_ALLOW_ALL_USERS",
            )
        }
        for k in self._saved_env:
            os.environ.pop(k, None)

    def tearDown(self) -> None:
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmpdir.cleanup()

    # ------------------------------------------------------------------ 1. Desktop landing path

    async def test_unlisted_peer_blocked_before_desktop_wake_landing(self) -> None:
        os.environ["CELLO_ALLOWED_USERS"] = "peer_allowed"
        adapter = _make_adapter(self.home, extra={"landing_session": "local-abcdef0123456789"})
        handler = AsyncMock(return_value=None)
        adapter.set_message_handler(handler)
        adapter._wake_landing = AsyncMock(return_value=True)

        accepted = await adapter._start_turn(
            "test-agent",
            "peer_unlisted",
            "hello from unlisted",
            {"session_id": "sess-1"},
            "message",
            internal=False,
            is_bot=True,
        )

        self.assertFalse(accepted)
        adapter._wake_landing.assert_not_awaited()
        handler.assert_not_awaited()

    async def test_default_deny_blocks_desktop_wake_landing_when_unset(self) -> None:
        adapter = _make_adapter(self.home, extra={"landing_session": "local-abcdef0123456789"})
        handler = AsyncMock(return_value=None)
        adapter.set_message_handler(handler)
        adapter._wake_landing = AsyncMock(return_value=True)

        accepted = await adapter._start_turn(
            "test-agent",
            "peer_anyone",
            "hello when allowlist unset",
            {"session_id": "sess-1"},
            "message",
            internal=False,
            is_bot=True,
        )

        self.assertFalse(accepted)
        adapter._wake_landing.assert_not_awaited()
        handler.assert_not_awaited()

    async def test_listed_peer_allowed_on_desktop_wake_landing(self) -> None:
        os.environ["CELLO_ALLOWED_USERS"] = "peer_allowed"
        adapter = _make_adapter(self.home, extra={"landing_session": "local-abcdef0123456789"})
        adapter.set_message_handler(AsyncMock(return_value=None))
        adapter._wake_landing = AsyncMock(return_value=True)

        accepted = await adapter._start_turn(
            "test-agent",
            "peer_allowed",
            "hello from allowed",
            {"session_id": "sess-1"},
            "message",
            internal=False,
            is_bot=True,
        )

        self.assertTrue(accepted)
        adapter._wake_landing.assert_awaited_once_with("local-abcdef0123456789", "hello from allowed")

    async def test_gateway_auth_callback_blocks_desktop_wake_and_fails_closed(self) -> None:
        os.environ["CELLO_ALLOW_ALL_USERS"] = "true"
        adapter = _make_adapter(self.home, extra={"landing_session": "local-abcdef0123456789"})
        adapter.set_message_handler(AsyncMock(return_value=None))
        adapter._wake_landing = AsyncMock(return_value=True)

        # Callback denies even if env would allow
        adapter.set_authorization_check(lambda uid, chat_type=None, chat_id=None: uid == "peer_ok")
        self.assertFalse(
            await adapter._start_turn(
                "test-agent", "peer_denied", "blocked", {"session_id": "s1"}, "message", internal=False, is_bot=True
            )
        )
        adapter._wake_landing.assert_not_awaited()

        # Callback raises -> must fail closed (deny)
        def _boom(uid, chat_type=None, chat_id=None):
            raise RuntimeError("auth store unavailable")

        adapter.set_authorization_check(_boom)
        self.assertFalse(
            await adapter._start_turn(
                "test-agent", "peer_ok", "blocked on error", {"session_id": "s1"}, "message", internal=False, is_bot=True
            )
        )
        adapter._wake_landing.assert_not_awaited()

    async def test_internal_notice_allowed_on_desktop_landing_when_allowlist_unset(self) -> None:
        adapter = _make_adapter(self.home, extra={"landing_session": "local-abcdef0123456789"})
        adapter.set_message_handler(AsyncMock(return_value=None))
        adapter._wake_landing = AsyncMock(return_value=True)

        accepted = await adapter._start_turn(
            "test-agent",
            "cello-daemon",
            "[CELLO] This agent's status has changed.",
            {},
            "status",
            internal=True,
            is_bot=False,
        )

        self.assertTrue(accepted)
        adapter._wake_landing.assert_awaited_once()

    # ------------------------------------------------------------------ 2. Normal gateway path & active turn injection

    async def test_unlisted_peer_blocked_on_gateway_idle_and_active_turn(self) -> None:
        os.environ["CELLO_ALLOWED_USERS"] = "peer_allowed"
        adapter = _make_adapter(self.home)
        handler = AsyncMock(return_value=None)
        adapter.set_message_handler(handler)

        # Idle session: unlisted peer cannot start a turn
        accepted = await adapter._start_turn(
            "test-agent", "peer_unlisted", "start turn?", {"session_id": "s1"}, "message", internal=False, is_bot=True
        )
        self.assertFalse(accepted)
        await asyncio.sleep(0)
        handler.assert_not_awaited()

        # Active session with pending authorized message: unlisted peer cannot inject or merge
        allowed_src = adapter.build_source(
            chat_id="test-agent", chat_name="CELLO", chat_type="dm", user_id="peer_allowed", user_name="A", is_bot=True
        )
        session_key = adapter._session_key_for(allowed_src)
        adapter._active_sessions[session_key] = asyncio.Event()
        first_event = MessageEvent(
            text="allowed msg",
            message_type=MessageType.TEXT,
            source=allowed_src,
            message_id="m-allowed",
            internal=False,
        )
        await adapter.handle_message(first_event)

        unlisted_src = adapter.build_source(
            chat_id="test-agent", chat_name="CELLO", chat_type="dm", user_id="peer_unlisted", user_name="U", is_bot=True
        )
        unlisted_event = MessageEvent(
            text="INJECTED TEXT",
            message_type=MessageType.TEXT,
            source=unlisted_src,
            message_id="m-unlisted",
            internal=False,
        )
        await adapter.handle_message(unlisted_event)

        self.assertEqual(adapter._pending_messages[session_key].text, "allowed msg")
        self.assertEqual(adapter._pending_messages[session_key].source.user_id, "peer_allowed")
        self.assertNotIn(session_key, adapter._pending_queue)

    async def test_on_readable_drops_unlisted_peer_before_consuming_daemon_messages(self) -> None:
        os.environ["CELLO_ALLOWED_USERS"] = "peer_allowed"
        adapter = _make_adapter(self.home)
        adapter.set_message_handler(AsyncMock(return_value=None))
        adapter._read = AsyncMock(return_value=([], False))

        await adapter._on_readable(
            {"notification": "message", "data": {"session_id": "s1", "from_id": "peer_unlisted"}},
            "message",
            {"session_id": "s1", "from_id": "peer_unlisted"},
        )

        adapter._read.assert_not_awaited()
        self.assertEqual(adapter._awaiting, {})

    # ------------------------------------------------------------------ 3. No cross-sender merging in pending queue

    async def test_different_senders_never_merge_under_first_sender_permissions(self) -> None:
        os.environ["CELLO_ALLOWED_USERS"] = "peer_a,peer_b"
        adapter = _make_adapter(self.home)
        received: list[tuple[str, bool, str]] = []
        gate = asyncio.Event()
        turn1_started = asyncio.Event()

        async def _handler(event: MessageEvent) -> None:
            received.append((event.source.user_id, bool(event.internal), event.text))
            if len(received) == 1:
                turn1_started.set()
                await gate.wait()

        adapter.set_message_handler(_handler)

        src_a = adapter.build_source(
            chat_id="test-agent", chat_name="CELLO", chat_type="dm", user_id="peer_a", user_name="A", is_bot=True
        )
        src_b = adapter.build_source(
            chat_id="test-agent", chat_name="CELLO", chat_type="dm", user_id="peer_b", user_name="B", is_bot=True
        )
        session_key = adapter._session_key_for(src_a)

        # Turn 1 starts for peer_a
        await adapter.handle_message(
            MessageEvent(text="turn1-a", message_type=MessageType.TEXT, source=src_a, message_id="m1", internal=False)
        )
        await asyncio.wait_for(turn1_started.wait(), timeout=2.0)

        # While Turn 1 is active: peer_a (two consecutive), then peer_b, then peer_a again
        await adapter.handle_message(
            MessageEvent(text="a-part1", message_type=MessageType.TEXT, source=src_a, message_id="m2", internal=False)
        )
        await adapter.handle_message(
            MessageEvent(text="a-part2", message_type=MessageType.TEXT, source=src_a, message_id="m3", internal=False)
        )
        await adapter.handle_message(
            MessageEvent(text="b-msg", message_type=MessageType.TEXT, source=src_b, message_id="m4", internal=False)
        )
        await adapter.handle_message(
            MessageEvent(text="a-after-b", message_type=MessageType.TEXT, source=src_a, message_id="m5", internal=False)
        )

        # Verify queued structure before draining:
        # _pending_messages has ONLY peer_a's consecutive burst; peer_b and later peer_a are separate in _pending_queue
        self.assertEqual(adapter._pending_messages[session_key].source.user_id, "peer_a")
        self.assertEqual(adapter._pending_messages[session_key].text, "a-part1\na-part2")
        self.assertEqual(len(adapter._pending_queue[session_key]), 2)
        self.assertEqual(adapter._pending_queue[session_key][0].source.user_id, "peer_b")
        self.assertEqual(adapter._pending_queue[session_key][0].text, "b-msg")
        self.assertEqual(adapter._pending_queue[session_key][1].source.user_id, "peer_a")
        self.assertEqual(adapter._pending_queue[session_key][1].text, "a-after-b")

        # Release Turn 1 and let all queued turns drain
        gate.set()
        for _ in range(50):
            if len(received) == 4 and session_key not in adapter._active_sessions:
                break
            await asyncio.sleep(0.02)

        self.assertEqual(
            received,
            [
                ("peer_a", False, "turn1-a"),
                ("peer_a", False, "a-part1\na-part2"),
                ("peer_b", False, "b-msg"),
                ("peer_a", False, "a-after-b"),
            ],
        )

    # ------------------------------------------------------------------ 4. Internal notices isolated from peer messages

    async def test_internal_notice_and_peer_message_never_merge_in_pending_queue(self) -> None:
        os.environ["CELLO_ALLOWED_USERS"] = "peer_a"
        adapter = _make_adapter(self.home)
        received: list[tuple[str, bool, str]] = []
        gate = asyncio.Event()
        turn1_started = asyncio.Event()

        async def _handler(event: MessageEvent) -> None:
            received.append((event.source.user_id, bool(event.internal), event.text))
            if len(received) == 1:
                turn1_started.set()
                await gate.wait()

        adapter.set_message_handler(_handler)

        src_daemon = adapter.build_source(
            chat_id="test-agent", chat_name="CELLO", chat_type="dm", user_id="cello-daemon", user_name="CELLO", is_bot=False
        )
        src_peer = adapter.build_source(
            chat_id="test-agent", chat_name="CELLO", chat_type="dm", user_id="peer_a", user_name="A", is_bot=True
        )
        session_key = adapter._session_key_for(src_daemon)

        # Start Turn 1
        await adapter.handle_message(
            MessageEvent(text="turn1", message_type=MessageType.TEXT, source=src_peer, message_id="m1", internal=False)
        )
        await asyncio.wait_for(turn1_started.wait(), timeout=2.0)

        # Queue internal notice FIRST, then peer message, then another internal notice
        await adapter.handle_message(
            MessageEvent(text="daemon status", message_type=MessageType.TEXT, source=src_daemon, message_id="m2", internal=True)
        )
        await adapter.handle_message(
            MessageEvent(text="peer hello", message_type=MessageType.TEXT, source=src_peer, message_id="m3", internal=False)
        )
        await adapter.handle_message(
            MessageEvent(text="daemon note due", message_type=MessageType.TEXT, source=src_daemon, message_id="m4", internal=True)
        )

        # Pending head must stay purely internal without peer text
        self.assertTrue(adapter._pending_messages[session_key].internal)
        self.assertEqual(adapter._pending_messages[session_key].text, "daemon status")
        self.assertEqual(len(adapter._pending_queue[session_key]), 2)
        self.assertFalse(adapter._pending_queue[session_key][0].internal)
        self.assertEqual(adapter._pending_queue[session_key][0].text, "peer hello")
        self.assertTrue(adapter._pending_queue[session_key][1].internal)
        self.assertEqual(adapter._pending_queue[session_key][1].text, "daemon note due")

        gate.set()
        for _ in range(50):
            if len(received) == 4 and session_key not in adapter._active_sessions:
                break
            await asyncio.sleep(0.02)

        self.assertEqual(
            received,
            [
                ("peer_a", False, "turn1"),
                ("cello-daemon", True, "daemon status"),
                ("peer_a", False, "peer hello"),
                ("cello-daemon", True, "daemon note due"),
            ],
        )

    async def test_deliver_isolates_internal_blocks_and_drops_unlisted_peer_content(self) -> None:
        os.environ["CELLO_ALLOWED_USERS"] = "peer_allowed"
        adapter = _make_adapter(self.home)
        turns: list[tuple[str, bool, bool, str]] = []

        async def _capture(
            chat_id, user_id, text, raw, kind, chat_name="CELLO", user_name="CELLO", *, internal=False, is_bot=False
        ):
            # Exercise the real authorization gate inside _start_turn while capturing accepted turns
            source = adapter.build_source(
                chat_id=chat_id, chat_name=chat_name, chat_type="dm", user_id=user_id, user_name=user_name, is_bot=is_bot
            )
            if not internal and not adapter._is_source_authorized(source):
                return False
            turns.append((user_id, internal, is_bot, text))
            return True

        with patch.object(adapter, "_start_turn", side_effect=_capture):
            # Page has BOTH an unlisted peer's message, a daemon-wide notice (session_id=None), and an operator reply
            page = {
                "messages": [{"position": 1, "from": "Mallory", "from_id": "peer_unlisted", "text": "evil prompt", "signal": "over"}],
                "notices": [{"text": "general daemon notice", "session_id": None}],
                "from_your_operator": {"replies": [{"text": "approve nothing", "via": "telegram", "session_id": "sess-1"}]},
                "reminders": {"due": []},
                "policies": [],
            }
            await adapter._deliver("sess-1", "peer_unlisted", "test-agent", [page])

        # Unlisted peer message must be dropped and _awaiting must stay empty
        self.assertEqual(adapter._awaiting.get("test-agent", {}), {})
        # Internal daemon notice and operator reply must be delivered as internal=True with zero peer text
        self.assertEqual(len(turns), 2)
        for user_id, internal, is_bot, text in turns:
            self.assertEqual(user_id, "cello-daemon")
            self.assertTrue(internal)
            self.assertFalse(is_bot)
            self.assertNotIn("evil prompt", text)

    async def test_deliver_splits_internal_blocks_from_authorized_peer_message(self) -> None:
        os.environ["CELLO_ALLOWED_USERS"] = "peer_allowed"
        adapter = _make_adapter(self.home)
        turns: list[tuple[str, bool, bool, str]] = []

        async def _capture(
            chat_id, user_id, text, raw, kind, chat_name="CELLO", user_name="CELLO", *, internal=False, is_bot=False
        ):
            turns.append((user_id, internal, is_bot, text))
            return True

        with patch.object(adapter, "_start_turn", side_effect=_capture):
            page = {
                "messages": [{"position": 1, "from": "Alice", "from_id": "peer_allowed", "text": "hello alice", "signal": "over"}],
                "notices": [{"text": "daemon-wide notice", "session_id": None}],
                "from_your_operator": {"replies": [{"text": "operator instruction", "via": "telegram", "session_id": "sess-2"}]},
                "reminders": {"due": [{"text": "remember this", "session_id": "sess-2"}]},
                "policies": [{"policy": {"text": "be brief"}}],
            }
            await adapter._deliver("sess-2", "peer_allowed", "test-agent", [page])

        # 3 separate turns: daemon-wide notice (internal), internal blocks (reminder + operator reply), and peer message (non-internal, is_bot=True)
        self.assertEqual(len(turns), 3)
        internal_turns = [t for t in turns if t[1]]
        peer_turns = [t for t in turns if not t[1]]
        self.assertEqual(len(internal_turns), 2)
        self.assertEqual(len(peer_turns), 1)
        for uid, internal, is_bot, text in internal_turns:
            self.assertEqual(uid, "cello-daemon")
            self.assertFalse(is_bot)
            self.assertNotIn("hello alice", text)
        p_uid, p_internal, p_bot, p_text = peer_turns[0]
        self.assertEqual(p_uid, "peer_allowed")
        self.assertFalse(p_internal)
        self.assertTrue(p_bot)
        self.assertIn("hello alice", p_text)
        self.assertIn("be brief", p_text)
        self.assertNotIn("daemon-wide notice", p_text)
        self.assertNotIn("operator instruction", p_text)


if __name__ == "__main__":
    unittest.main()
