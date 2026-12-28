import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord import app_commands
from discord.ext import commands

from cogs.alarms import Alarms
from cogs.events import Events
from services import ai_service
from utils.math_eval import safe_eval_math


class MathLimitTests(unittest.TestCase):
    def test_nested_power_is_rejected_before_calculation(self):
        for expr in ("((9**999)**20)**20", "pow(pow(9, 999), 20)", "pow(3, 10**50, 7)"):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                safe_eval_math(expr)

    def test_normal_powers_still_work(self):
        self.assertEqual(safe_eval_math("2**10"), 1024)
        self.assertEqual(safe_eval_math("pow(2, 100)"), 2**100)
        self.assertAlmostEqual(safe_eval_math("1.05**30"), 1.05**30)


class ProviderErrorTests(unittest.TestCase):
    def test_provider_details_are_not_shown_to_users(self):
        with (
            patch.dict("os.environ", {"GROQ_API_KEY": "test"}),
            patch.object(ai_service, "_single_api_call", side_effect=RuntimeError("org_secret_detail")),
            self.assertLogs("services.ai_service", level="ERROR") as logs,
            self.assertRaises(ai_service.AIServiceError) as caught,
        ):
            ai_service._request_chat_completion([{"role": "user", "content": "안녕"}])
        self.assertNotIn("org_secret_detail", str(caught.exception))
        self.assertIn("org_secret_detail", "\n".join(logs.output))


class ScheduledTaskMentionTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_mention_works_but_ai_mentions_are_neutralized(self):
        channel = MagicMock(spec=discord.TextChannel)
        channel.send = AsyncMock()
        cog = Alarms(MagicMock(get_channel=MagicMock(return_value=channel)))
        task = {
            "id": 1, "user_id": 123, "channel_id": 5, "guild_id": 9, "title": "뉴스",
            "goal": "요약", "repeat_seconds": 0, "next_run_at": 0,
        }
        with (
            patch("cogs.alarms.db", MagicMock(get_due_agent_tasks=MagicMock(return_value=[task]))),
            patch("services.ai_service.generate_response", AsyncMock(return_value=("<@999> @everyone", {}))),
        ):
            await cog._run_due_agent_tasks()
        sent = channel.send.await_args.args[0]
        self.assertIn("<@123>", sent)
        self.assertNotIn("<@999>", sent)
        self.assertNotIn("@everyone", sent)


class SlashErrorHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_handler_is_registered_on_command_tree(self):
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        cog = Events(bot)
        with patch("cogs.events.IDLE_TOPIC_ENABLED", False):
            await cog.cog_load()
        interaction = SimpleNamespace(
            command=None,
            response=SimpleNamespace(is_done=lambda: False, send_message=AsyncMock()),
        )
        await bot.tree.on_error(interaction, app_commands.MissingPermissions(["administrator"]))
        self.assertIn("권한", interaction.response.send_message.await_args.args[0])
        await bot.close()

    async def test_commands_with_own_handler_are_not_answered_twice(self):
        interaction = SimpleNamespace(
            command=SimpleNamespace(_has_any_error_handlers=lambda: True),
            response=SimpleNamespace(is_done=lambda: False, send_message=AsyncMock()),
        )
        await Events(MagicMock()).on_app_command_error(interaction, app_commands.MissingPermissions(["x"]))
        interaction.response.send_message.assert_not_awaited()


class ReplyIntentTests(unittest.IsolatedAsyncioTestCase):
    async def _reply(self, text: str, quoted: str):
        bot_user = SimpleNamespace(id=42, display_name="플레타")
        quoted_msg = MagicMock(spec=discord.Message)
        quoted_msg.configure_mock(content=quoted, author=bot_user, embeds=[], attachments=[])
        typing = MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock(return_value=False))
        message = MagicMock(spec=discord.Message)
        message.configure_mock(
            author=SimpleNamespace(id=7, bot=False, display_name="유저"), content=text, attachments=[], stickers=[],
            mentions=[], embeds=[], guild=SimpleNamespace(id=1),
            channel=SimpleNamespace(id=2, typing=lambda: typing),
            reference=SimpleNamespace(message_id=3, resolved=quoted_msg), reply=AsyncMock(),
        )
        db = MagicMock(get_chat_log_channel_id=MagicMock(return_value=""), cancel_user_alarms=MagicMock(return_value=1))
        with (
            patch("cogs.events.db", db),
            patch("cogs.events.generate_response", AsyncMock(return_value=("응!", {}))),
            patch("cogs.events.detect_alarm_intent", return_value=None) as detect,
        ):
            await Events(MagicMock(user=bot_user)).on_message(message)
        message.reply.assert_awaited()
        return db, detect

    async def test_quoted_bot_notice_does_not_trigger_alarm_actions(self):
        db, detect = await self._reply("고마워", "🔕 예약된 알람 2개를 취소했어요!")
        db.cancel_user_alarms.assert_not_called()
        db, detect = await self._reply("고마워", "⏰ 알람 설정 완료! 10분 뒤에 알려드릴게요.")
        detect.assert_not_called()

    async def test_users_own_words_still_trigger_alarm_actions(self):
        db, _ = await self._reply("알람 취소해줘", "안녕")
        db.cancel_user_alarms.assert_called_once()


if __name__ == "__main__":
    unittest.main()
