import asyncio
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from cogs.ai import AI
from cogs.alarms import Alarms
from cogs.character import Character
from cogs.events import Events
from database import database as database_module
from services import ai_service, deep_search, prompt_builder, web_search
from ui.status_card import build_affection_card


class AuditIsolationAndHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_quote_does_not_pollute_caller_memory_affection_or_mood(self):
        character = {"id": 1, "name": "플레타", "description": "", "personality": "", "speech": "", "world": "", "avatar": None}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "audit.db"):
                database = database_module.Database()
                char_id = database.create_character(10, "플레타")
                database.set_selected_character(10, char_id)

                # 친구의 메시지에 욕설과 신상("나는 부산 살아")이 섞여 있고 호출자는 중립 질문만 한 경우
                replied_prompt = (
                    "[답장한 메시지 - 친구]: 나는 부산 살아 너 진짜 꺼져\n"
                    "저 사람 기분이 왜 저럴까\n"
                    "Attached files: pic.png."
                )
                with patch.object(ai_service, "db", database), \
                     patch.object(ai_service.AffectionService, "check_cooldown", return_value=True), \
                     patch.object(ai_service.AffectionService, "is_first_greeting_today", return_value=False), \
                     patch.object(ai_service.AffectionService, "apply_delta", return_value={"delta": 0, "old_value": 0, "new_value": 0, "level_changed": False}) as mock_delta, \
                     patch.object(ai_service.MoodService, "update_from_interaction", return_value={"mood": "평온", "label": "🌿 평온", "mood_changed": False}) as mock_mood, \
                     patch.object(ai_service, "_summarize_conversation"), \
                     patch.object(ai_service, "_request_generation", return_value="글쎄, 기분이 안 좋은가 봐."), \
                     patch.object(prompt_builder, "db", database), \
                     patch.object(prompt_builder.AffectionService, "get", return_value=0), \
                     patch.object(prompt_builder.AffectionService, "get_level", return_value="낯선 사이"), \
                     patch.object(prompt_builder.MoodService, "get", return_value={"mood": "평온", "intensity": 50, "label": "🌿 평온", "guidance": "차분함"}):
                    from services import memory as memory_service
                    with patch.object(memory_service, "db", database):
                        await ai_service.generate_response(10, None, replied_prompt)
                        saved_memories = memory_service.get_memories(10, char_id)

                self.assertEqual(saved_memories, [])
                self.assertEqual(mock_delta.call_args.args[2], 0)
                self.assertEqual(mock_mood.call_args.args[2], "저 사람 기분이 왜 저럴까")
                database.conn.close()

    async def test_vocative_trigger_particles_stripped_cleanly(self):
        bot_user = SimpleNamespace(id=999)
        cog = Events(SimpleNamespace(user=bot_user))
        message = SimpleNamespace(
            author=SimpleNamespace(bot=False, id=111),
            content="플레타야, 사랑해",
            attachments=[],
            stickers=[],
            guild=SimpleNamespace(id=1234),
            channel=SimpleNamespace(id=222, typing=MagicMock(return_value=AsyncMock())),
            mentions=[],
            reference=None,
            reply=AsyncMock(),
        )
        with patch("cogs.events.db") as mock_db, \
             patch("cogs.events.generate_response", new_callable=AsyncMock, return_value=("나도 고마워!", None)) as mock_gen, \
             patch("cogs.events.extract_gif_query", return_value=None), \
             patch.object(cog, "_send_chat_log", new_callable=AsyncMock):
            mock_db.get_chat_trigger_enabled.return_value = True
            await cog.on_message(message)

        self.assertEqual(mock_gen.await_args.args[2], "사랑해")


class AuditUIAndCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_status_card_ignores_invalid_avatar_url(self):
        view = build_affection_card({
            "character_name": "플레타",
            "delta": 3,
            "old_value": 10,
            "new_value": 13,
            "old_level": "Lv1",
            "new_level": "Lv1",
            "avatar": "not-a-valid-url",
        })
        self.assertIsNotNone(view)

    async def test_character_select_prefers_own_character_over_public_and_autocompletes(self):
        cog = Character(SimpleNamespace())
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "char_sel.db"):
                database = database_module.Database()
                other_id = database.create_character(999, "플레타", "타인의 공개 캐릭터", is_public=1)
                own_id = database.create_character(10, "플레타", "내가 만든 비공개 캐릭터", is_public=0)

                ix = SimpleNamespace(
                    user=SimpleNamespace(id=10),
                    response=SimpleNamespace(send_message=AsyncMock()),
                )
                with patch("cogs.character.db", database):
                    await Character.select.callback(cog, ix, name="플레타")
                    selected = database.get_selected_character(10)
                    choices = await cog.edit_target_autocomplete(ix, "플레")

                self.assertEqual(selected["id"], own_id)
                self.assertNotEqual(selected["id"], other_id)
                self.assertEqual([c.name for c in choices], ["플레타"])
                database.conn.close()

    async def test_alarm_slash_commands_and_memory_autocomplete(self):
        alarm_cog = Alarms(SimpleNamespace())
        ai_cog = AI(SimpleNamespace())
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "alarms.db"):
                database = database_module.Database()
                char_id = database.create_character(5, "플레타")
                database.set_selected_character(5, char_id)
                database.add_memory(5, char_id, "초코 케이크를 좋아함", category="preference")

                ix = SimpleNamespace(
                    user=SimpleNamespace(id=5),
                    channel=SimpleNamespace(id=888),
                    response=SimpleNamespace(send_message=AsyncMock()),
                )
                with patch("cogs.alarms.db", database), patch("cogs.ai.db", database):
                    await Alarms.alarm_add.callback(alarm_cog, ix, minutes=30, note="라면 물 끄기", repeat="none")
                    self.assertEqual(len(database.get_user_alarms(5, 888)), 1)
                    alarm_id = database.get_user_alarms(5, 888)[0]["id"]

                    await Alarms.alarm_update.callback(
                        alarm_cog, ix, alarm_id=alarm_id, minutes=90, note="라면 물 다시 끓이기", repeat="daily"
                    )
                    updated = database.get_alarm(alarm_id, 5)
                    self.assertEqual(updated["note"], "라면 물 다시 끓이기")
                    self.assertEqual(updated["repeat_seconds"], 86400)
                    self.assertGreater(updated["fire_at"], time.time())

                    # repeat를 생략하면 기존 반복 주기가 유지되어야 한다.
                    await Alarms.alarm_update.callback(alarm_cog, ix, alarm_id=alarm_id, minutes=120)
                    updated = database.get_alarm(alarm_id, 5)
                    self.assertEqual(updated["note"], "라면 물 다시 끓이기")
                    self.assertEqual(updated["repeat_seconds"], 86400)

                    # 명시적으로 none을 주면 반복을 끈다.
                    await Alarms.alarm_update.callback(alarm_cog, ix, alarm_id=alarm_id, repeat="none")
                    updated = database.get_alarm(alarm_id, 5)
                    self.assertEqual(updated["repeat_seconds"], 0)

                    ac_alarms = await alarm_cog.alarm_cancel_autocomplete(ix, "라면")
                    self.assertEqual(len(ac_alarms), 1)
                    alarm_id = ac_alarms[0].value

                    await Alarms.alarm_cancel.callback(alarm_cog, ix, alarm_id=alarm_id)
                    self.assertEqual(len(database.get_user_alarms(5, 888)), 0)

                    from services import memory as mem_mod
                    with patch.object(mem_mod, "db", database):
                        mem_ac = await ai_cog.memory_remove_autocomplete(ix, "초코")
                    self.assertEqual(len(mem_ac), 1)
                    self.assertIn("초코 케이크", mem_ac[0].name)
                database.conn.close()


class AuditSearchQualityTests(unittest.TestCase):
    def test_parentheses_commas_not_split_and_disambiguation_filtered(self):
        plan = deep_search.plan_complex_search("오늘 한국 증시(코스피, 코스닥) 전망 분석해줘")
        for sq in plan.sub_queries:
            self.assertEqual(sq.count("("), sq.count(")"))

        # 비교 검색에서 2개 대상의 URL을 균형 있게 읽는지 검증
        picked = deep_search._pick_readable_urls(
            [
                {"url": "https://ko.wikipedia.org/wiki/Python1", "title": "파이썬", "snippet": "파이썬 언어", "engine": "Wikipedia(ko)"},
                {"url": "https://ko.wikipedia.org/wiki/PythonMissile", "title": "파이썬 미사일", "snippet": "파이썬 미사일", "engine": "Wikipedia(ko)"},
                {"url": "https://ko.wikipedia.org/wiki/RustLang", "title": "러스트 언어", "snippet": "러스트 언어", "engine": "Wikipedia(ko)"},
            ],
            limit=2,
            aspects=["파이썬", "러스트"],
        )
        self.assertEqual(picked, ["https://ko.wikipedia.org/wiki/Python1", "https://ko.wikipedia.org/wiki/RustLang"])

    def test_reply_verification_cue_triggers_needs_search(self):
        reply_msg = "[답장한 메시지 - 철수]: 세종대왕이 1443년에 훈민정음을 창제했다\n이거 진짜야?"
        self.assertTrue(web_search.needs_search(reply_msg))


if __name__ == "__main__":
    unittest.main()
