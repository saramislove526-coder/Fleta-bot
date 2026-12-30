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


class GroqAnswerQualityTests(unittest.TestCase):
    """단체방에서 답이 끊기거나 엉뚱한 출처가 붙거나 전부 실패하던 문제의 회귀 테스트입니다."""

    _GROQ_429 = (
        '{"error":{"message":"Rate limit reached for model `openai/gpt-oss-120b` in organization `org_x` '
        'service tier `on_demand` on tokens per minute (TPM): Limit 8000, Used 7900, Requested 900. '
        'Please try again in 6s. Need more tokens? Upgrade to Dev Tier today at '
        'https://console.groq.com/settings/billing","type":"tokens","code":"rate_limit_exceeded"}}'
    )

    @staticmethod
    def _ok(content: str, finish: str = "stop"):
        return ai_service.httpx.Response(
            200, json={"choices": [{"message": {"content": content}, "finish_reason": finish}]},
        )

    def test_one_model_limit_does_not_block_other_models_on_same_key(self):
        responses = [ai_service.httpx.Response(429, text=self._GROQ_429), self._ok("응, 여기 있어!")]
        with (
            patch.dict("os.environ", {"GROQ_API_KEY": "test"}, clear=True),
            patch.object(ai_service, "GROQ_MODELS", ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]),
            patch.dict(ai_service._PROVIDER_MODELS, {"groq": ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]}),
            patch.object(ai_service.httpx, "post", side_effect=responses) as post,
        ):
            ai_service._provider_cooldowns.clear()
            ai_service._rate_cooldowns.clear()
            ai_service._model_cooldowns.clear()
            res = ai_service._request_chat_completion([{"role": "user", "content": "안녕"}])
        self.assertEqual(res["content"], "응, 여기 있어!")
        self.assertEqual(post.call_args.kwargs["json"]["model"], "openai/gpt-oss-20b")
        self.assertNotIn("groq#0", {k for k, v in ai_service._provider_cooldowns.items() if v > 0})

    def test_repeated_timeouts_back_off_longer_and_reset_on_success(self):
        models = ["slow-model", "fast-model"]
        timeout = ai_service.httpx.TimeoutException("timed out")
        with (
            patch.dict("os.environ", {"GROQ_API_KEY": "test"}, clear=True),
            patch.object(ai_service, "GROQ_MODELS", models),
            patch.dict(ai_service._PROVIDER_MODELS, {"groq": models}),
            patch.object(ai_service.httpx, "post", side_effect=[timeout, self._ok("1"), timeout, self._ok("2")]),
        ):
            for store in (ai_service._provider_cooldowns, ai_service._rate_cooldowns,
                          ai_service._model_cooldowns, ai_service._model_timeout_strikes):
                store.clear()
            ai_service._request_chat_completion([{"role": "user", "content": "안녕"}])
            first = ai_service._model_cooldowns["groq|slow-model"] - ai_service.time.time()
            ai_service._model_cooldowns.clear()  # 쿨다운이 풀린 뒤 다시 시간 초과가 난 상황
            ai_service._request_chat_completion([{"role": "user", "content": "안녕"}])
            second = ai_service._model_cooldowns["groq|slow-model"] - ai_service.time.time()
        self.assertAlmostEqual(first, 600, delta=5)
        self.assertAlmostEqual(second, 1200, delta=5)
        self.assertEqual(ai_service._model_timeout_strikes["groq|slow-model"], 2)
        self.assertNotIn("groq|fast-model", ai_service._model_timeout_strikes)

    def test_gpt_oss_gets_low_reasoning_so_answers_are_not_cut(self):
        with (
            patch.dict("os.environ", {"GROQ_API_KEY": "test"}, clear=True),
            patch.object(ai_service.httpx, "post", return_value=self._ok("답")) as post,
        ):
            ai_service._single_api_call_raw("groq", [{"role": "user", "content": "x"}], model="openai/gpt-oss-20b")
        self.assertEqual(post.call_args.kwargs["json"]["reasoning_effort"], "low")

    def test_length_cut_answer_ends_at_last_full_sentence(self):
        cut = "PC에서는 GIF 탭을 누르면 돼.\n모바일에서도 같은 방식으로 이모티"
        with (
            patch.dict("os.environ", {"GROQ_API_KEY": "test"}, clear=True),
            patch.object(ai_service.httpx, "post", return_value=self._ok(cut, "length")),
        ):
            res = ai_service._single_api_call_raw("groq", [{"role": "user", "content": "x"}], model="openai/gpt-oss-20b")
        self.assertEqual(res["content"], "PC에서는 GIF 탭을 누르면 돼.")

    def test_only_cited_sources_are_listed(self):
        answer = ai_service._format_response_with_sources(
            "채널 주소만 확인돼 [1].",
            [("DJ FKU", "https://music.youtube.com/@djfku"), ("화웨이 기사", "https://example.com/huawei")],
        )
        self.assertIn("music.youtube.com/@djfku", answer)
        self.assertNotIn("huawei", answer)

    def test_uncited_search_results_are_not_attached(self):
        answer = ai_service._format_response_with_sources(
            "PC는 이모티콘 버튼의 GIF 탭에서 고르면 돼.",
            [("금융소득 절세 전략", "https://news.example.com/finance")],
        )
        self.assertNotIn("참고 자료", answer)

    def test_off_topic_search_results_are_detected(self):
        finance = "[1] 금융소득·연금 수령 나눠서…세금 줄이는 전략\n출처: https://news.example.com/a\n내용: 뉴시스"
        q = "디스코드에서 GIF 보내는 방법 PC랑 모바일 나눠서 자세히 알려줘"
        self.assertTrue(ai_service._search_is_off_topic(q, finance, [("금융소득", "https://news.example.com/a")]))
        nvidia = "[1] 젠슨 황 엔비디아 CEO, 파트너 행사 개최\n내용: 엔비디아 CEO 젠슨 황이"
        self.assertFalse(ai_service._search_is_off_topic("엔비디아 CEO 누구야?", nvidia, []))
        self.assertFalse(ai_service._search_is_off_topic("djfku 누구야?", "[1] DJ FKU - YouTube djfku", []))
        deep = f"[검색 검토 요약] 실행한 검색어: {q}\n\n[1] 결제선생 나눠서 결제 출시"
        self.assertTrue(ai_service._search_is_off_topic(q, deep, []))

    def test_url_handles_survive_but_mentions_are_still_blocked(self):
        from utils.helpers import ZWSP, sanitize_mentions

        out = sanitize_mentions("https://youtube.com/@djfku <@123> @everyone https://x.com/@here")
        self.assertIn("youtube.com/@djfku", out)
        self.assertNotIn("<@123>", out)
        self.assertNotIn(" @everyone", out)
        self.assertIn(f"/@{ZWSP}here", out)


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


class FactExtractCooldownTests(unittest.TestCase):
    def test_first_extraction_allowed_right_after_boot(self):
        # 리눅스 monotonic()은 부팅 후 경과 초 — 막 켜진 서버/CI에서도 첫 추출은 허용돼야 합니다.
        ai_service._FACT_EXTRACT_COOLDOWNS.clear()
        text = "요즘 나는 퇴근하고 러닝하는 데 푹 빠져있어"
        with patch.object(ai_service.time, "monotonic", return_value=10.0):
            self.assertTrue(ai_service._should_extract_facts_llm(202, text, fact_saved=False))
            self.assertFalse(ai_service._should_extract_facts_llm(202, text, fact_saved=False))


class GifQueryTests(unittest.TestCase):
    def test_extracts_topic_and_ignores_non_gif_words(self):
        from services.gif_service import extract_gif_query

        cases = {
            "고양이 짤 보내줘": "고양이",
            "웃긴 gif 줘": "웃긴",
            "움짤 하나 줘봐": "funny",
            "고질라 짤": "고질라",
            "플레타야 강아지 움짤 좀 보내주세요": "강아지",
            "gif 춤추는 사람": "춤추는 사람",
            "나 이번에 월급 짤렸어": None,
            "짤막하게 말해줘": None,
        }
        for text, expected in cases.items():
            self.assertEqual(extract_gif_query(text), expected, text)


class PeriodicBackupTests(unittest.IsolatedAsyncioTestCase):
    async def test_skips_startup_tick_then_backs_up(self):
        from cogs.admin import Admin

        cog = Admin(MagicMock())
        with patch("cogs.admin.db") as db:
            cog.db_backup_loop._current_loop = 0
            await cog.db_backup_loop.coro(cog)
            db.backup_database.assert_not_called()
            cog.db_backup_loop._current_loop = 1
            await cog.db_backup_loop.coro(cog)
            db.backup_database.assert_called_once()

    def test_backup_rotation_keeps_newest(self):
        import tempfile
        from pathlib import Path
        from database.database import db

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for stamp in ("20260101_000000", "20260102_000000", "20260103_000000"):
                (folder / f"bot_{stamp}.db").write_bytes(b"")
            new_path = db.backup_database(backup_dir=folder, keep=2)
            kept = sorted(p.name for p in folder.glob("bot_*.db"))
            self.assertEqual(len(kept), 2)
            self.assertIn(new_path.name, kept)
            self.assertNotIn("bot_20260101_000000.db", kept)
            db.close_thread_connection()


if __name__ == "__main__":
    unittest.main()
