import asyncio
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from cogs.alarms import Alarms
from cogs.character import Character
from cogs.events import Events
from cogs.utility import Utility, safe_eval_math
from database import database as database_module
from services import ai_service, memory as memory_service, prompt_builder


class Stage1DatabaseTests(unittest.TestCase):
    def test_delete_character_removes_summaries_and_selection(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "test.db"):
                database = database_module.Database()
                char_id = database.create_character(10, "루나", "소개")
                database.set_selected_character(10, char_id)
                database.set_summary(10, char_id, "요약 내용")
                database.add_memory(10, char_id, "기억 내용")
                database.add_conversation(10, char_id, "user", "안녕")

                self.assertTrue(database.delete_character(10, "루나"))
                self.assertEqual(database.get_summary(10, char_id), "")
                self.assertEqual(database.get_memories(10, char_id), [])
                self.assertEqual(database.count_conversations(10, char_id), 0)
                self.assertIsNone(database.get_selected_character(10))
                database.conn.close()


class Stage1MemoryTests(unittest.TestCase):
    def test_save_memory_deduplicates_normalized_entries(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "mem.db"):
                database = database_module.Database()
                char_id = database.create_character(1, "플레타")
                with patch.object(memory_service, "db", database):
                    self.assertTrue(memory_service.save_memory(1, char_id, "내 생일은 10월 5일"))
                    self.assertFalse(memory_service.save_memory(1, char_id, "내생일은10월5일"))
                    self.assertEqual(len(memory_service.get_memories(1, char_id)), 1)
                database.conn.close()

    def test_temporal_jeon_phrase_does_not_falsely_save_memory(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "mem2.db"):
                database = database_module.Database()
                char_id = database.create_character(1, "플레타")
                with patch.object(memory_service, "db", database):
                    memory_service.remember_message(1, char_id, "10분 전 밥 먹었어")
                    memory_service.remember_message(1, char_id, "그 전 이야기 들려줘")
                    self.assertEqual(memory_service.get_memories(1, char_id), [])

                    memory_service.remember_message(1, char_id, "전 서울에서 대학생이에요")
                    self.assertEqual(len(memory_service.get_memories(1, char_id)), 1)
                database.conn.close()

    def test_explicit_memory_command_is_not_saved_twice(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "mem3.db"):
                database = database_module.Database()
                char_id = database.create_character(1, "플레타")
                database.set_selected_character(1, char_id)
                with patch.object(ai_service, "db", database), \
                     patch.object(memory_service, "db", database), \
                     patch.object(ai_service, "_summarize_conversation"), \
                     patch.object(ai_service, "_request_generation", return_value="기억했어!"), \
                     patch.object(ai_service.AffectionService, "check_cooldown", return_value=False), \
                     patch.object(ai_service.AffectionService, "apply_delta", return_value={"level_changed": False}):
                    with patch.object(prompt_builder, "db", database), \
                         patch.object(prompt_builder.AffectionService, "get", return_value=0), \
                         patch.object(prompt_builder.AffectionService, "get_level", return_value="낯선 사이"):
                        asyncio.run(ai_service.generate_response(1, None, "기억해줘: 내 생일은 10월 5일이야"))
                    memories = memory_service.get_memories(1, char_id)
                self.assertEqual(memories, ["내 생일은 10월 5일이야"])
                database.conn.close()


class Stage1PromptConfigTests(unittest.TestCase):
    def test_prompt_builder_respects_config_context_limit(self):
        character = {"id": 1, "name": "플레타", "description": "", "personality": "", "speech": "", "world": ""}
        long_history = [{"role": "user", "content": "가" * 1000, "timestamp": ""} for _ in range(15)]
        with patch.object(prompt_builder.db, "get_conversation", return_value=long_history), \
             patch.object(prompt_builder.db, "get_summary", return_value=""), \
             patch.object(prompt_builder, "get_memories", return_value=[]), \
             patch.object(prompt_builder.AffectionService, "get", return_value=0), \
             patch.object(prompt_builder.AffectionService, "get_level", return_value="보통"), \
             patch.object(prompt_builder, "MAX_CONTEXT_TOTAL_CHARS", 7000):
            with patch.dict("os.environ", {}, clear=True):
                messages = prompt_builder.build_prompt(1, character, "안녕")
        total_chars = sum(len(m["content"]) for m in messages)
        self.assertLessEqual(total_chars, 7000)


class Stage1CogTests(unittest.IsolatedAsyncioTestCase):
    async def test_character_create_without_avatar_does_not_set_empty_thumbnail(self):
        cog = Character(SimpleNamespace())
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=42, display_name="테스터"),
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "char.db"):
                database = database_module.Database()
                with patch("cogs.character.db", database):
                    await Character.create.callback(cog, interaction, name="테스트캐", description="소개", public=False)
                database.conn.close()
        sent_embed = interaction.response.send_message.await_args.kwargs["embed"]
        self.assertIsNone(sent_embed.thumbnail.url)

    async def test_character_create_rejects_invalid_avatar_url(self):
        cog = Character(SimpleNamespace())
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=42, display_name="테스터"),
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        with patch("cogs.character.db") as mock_db:
            mock_db.get_character_by_name.return_value = None
            await Character.create.callback(
                cog, interaction, name="테스트캐", description="소개", avatar="not-a-url", public=False,
            )
            mock_db.create_character.assert_not_called()
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])

    async def test_alarms_fetch_uncached_channel(self):
        mock_channel = MagicMock(spec=discord.abc.Messageable)
        mock_channel.send = AsyncMock()
        bot = SimpleNamespace(
            get_channel=MagicMock(return_value=None),
            fetch_channel=AsyncMock(return_value=mock_channel),
        )
        cog = Alarms(bot)
        due = [{"id": 1, "user_id": 10, "channel_id": 999, "fire_at": 1.0, "note": "물 마시기", "repeat_seconds": 0}]
        with patch("cogs.alarms.db") as mock_db:
            mock_db.get_due_alarms.return_value = due
            await cog._fire_due_alarms()
            mock_db.delete_alarm.assert_called_once_with(1)
        bot.fetch_channel.assert_awaited_once_with(999)
        mock_channel.send.assert_awaited_once()

    async def test_alarm_send_failure_retries_without_drop(self):
        mock_channel = MagicMock(spec=discord.abc.Messageable)
        mock_channel.send = AsyncMock(side_effect=discord.DiscordException("boom"))
        bot = SimpleNamespace(
            get_channel=MagicMock(return_value=mock_channel),
            fetch_channel=AsyncMock(),
        )
        cog = Alarms(bot)
        due = [{"id": 1, "user_id": 10, "channel_id": 999, "fire_at": 1.0, "note": "물", "repeat_seconds": 0}]
        with patch("cogs.alarms.db") as mock_db:
            mock_db.get_due_alarms.return_value = due
            mock_db.bump_alarm_attempt.return_value = 1
            await cog._fire_due_alarms()
            mock_db.bump_alarm_attempt.assert_called_once_with(1, "send: DiscordException: boom")
            mock_db.reschedule_alarm.assert_called_once()
            self.assertGreater(mock_db.reschedule_alarm.call_args.args[1], time.time() + 50)
            mock_db.delete_alarm.assert_not_called()
            mock_db.reset_alarm_attempts.assert_not_called()

    async def test_alarm_retry_exhaustion_deletes(self):
        mock_channel = MagicMock(spec=discord.abc.Messageable)
        mock_channel.send = AsyncMock(side_effect=discord.DiscordException("boom"))
        bot = SimpleNamespace(
            get_channel=MagicMock(return_value=mock_channel),
            fetch_channel=AsyncMock(),
        )
        cog = Alarms(bot)
        due = [{"id": 1, "user_id": 10, "channel_id": 999, "fire_at": 1.0, "note": "물", "repeat_seconds": 0}]
        with patch("cogs.alarms.db") as mock_db:
            mock_db.get_due_alarms.return_value = due
            mock_db.bump_alarm_attempt.side_effect = [1, 2, 3]
            for _ in range(3):
                await cog._fire_due_alarms()
            self.assertEqual(mock_db.reschedule_alarm.call_count, 2)
            mock_db.delete_alarm.assert_called_once_with(1)

    async def test_userinfo_works_in_dm_without_roles(self):
        cog = Utility(SimpleNamespace())
        dm_user = SimpleNamespace(
            display_name="디엠유저",
            id=55,
            avatar=None,
            created_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
            __str__=lambda self: "dmuser",
        )
        interaction = SimpleNamespace(
            user=dm_user,
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        await Utility.userinfo.callback(cog, interaction)
        interaction.response.send_message.assert_awaited_once()

    async def test_events_ignores_message_if_processing_starts_during_reply_fetch(self):
        bot_user = SimpleNamespace(id=999)
        cog = Events(SimpleNamespace(user=bot_user))
        message = SimpleNamespace(
            author=SimpleNamespace(bot=False, id=111),
            content="안녕하세요",
            attachments=[],
            stickers=[],
            guild=SimpleNamespace(id=1234),
            channel=SimpleNamespace(id=222),
            mentions=[],
            reply=AsyncMock(),
        )

        async def fake_reply_check(_msg):
            cog.processing_users.add(111)
            return True

        with patch.object(cog, "_is_reply_to_bot", side_effect=fake_reply_check):
            await cog.on_message(message)
        message.reply.assert_not_awaited()


class Stage1SafeCalcTests(unittest.TestCase):
    def test_valid_math_expressions(self):
        self.assertEqual(safe_eval_math("2 + 3 * 4"), 14)
        self.assertEqual(safe_eval_math("sqrt(16) + pow(2, 3)"), 12.0)

    def test_blocks_unsafe_expressions_and_dos_exponents(self):
        for bad in ("(1).__class__", "__import__('os')", "9**9**9", "pow(99999, 50)"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    safe_eval_math(bad)


if __name__ == "__main__":
    unittest.main()
