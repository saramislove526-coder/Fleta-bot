import asyncio
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from cogs.ai import AI
from cogs.character import Character
from database import database as database_module
from services import ai_service, memory as memory_service, mood as mood_service, prompt_builder
from ui.character_modal import CharacterModal
from ui.character_view import CharacterView
from ui.status_card import build_affection_card


class MoodSystemTests(unittest.TestCase):
    def test_mood_transitions_persistence_and_time_decay(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "mood.db"):
                database = database_module.Database()
                char_id = database.create_character(1, "플레타")
                base_now = 1_700_000_000.0
                with patch.object(mood_service, "db", database):
                    initial = mood_service.MoodService.get(1, char_id, now=base_now)
                    self.assertEqual(initial["mood"], "평온")

                    worried = mood_service.MoodService.update_from_interaction(
                        1, char_id, "오늘 너무 힘들고 지쳐", affection_delta=0, now=base_now + 10
                    )
                    self.assertEqual(worried["mood"], "걱정")

                    flutter = mood_service.MoodService.update_from_interaction(
                        1, char_id, "플레타 진짜 사랑해 고마워", affection_delta=4, affection_value=60, now=base_now + 20
                    )
                    self.assertEqual(flutter["mood"], "설렘")

                    sulky = mood_service.MoodService.update_from_interaction(
                        1, char_id, "너 진짜 짜증나", affection_delta=-4, affection_value=56, now=base_now + 30
                    )
                    self.assertEqual(sulky["mood"], "삐짐")

                    # 새 DB 연결에서도 기분 상태 유지
                    database2 = database_module.Database()
                    with patch.object(mood_service, "db", database2):
                        persisted = mood_service.MoodService.get(1, char_id, now=base_now + 60)
                        self.assertEqual(persisted["mood"], "삐짐")
                        # 13시간 경과 후 평온으로 자연 복귀
                        decayed = mood_service.MoodService.get(1, char_id, now=base_now + 13 * 3600)
                        self.assertEqual(decayed["mood"], "평온")
                        self.assertEqual(decayed["intensity"], 50)
                    database2.conn.close()
                database.conn.close()


class MemoryAndMigrationTests(unittest.TestCase):
    def test_legacy_memories_schema_migrates_and_crud_isolated(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            db_path = Path(directory) / "legacy.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE users (discord_id INTEGER PRIMARY KEY, selected_character INTEGER);
                CREATE TABLE characters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL, name TEXT NOT NULL,
                    description TEXT, personality TEXT, speech TEXT, world TEXT, avatar TEXT, is_public INTEGER DEFAULT 0
                );
                CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, character_id INTEGER, memory TEXT);
                INSERT INTO memories(user_id, character_id, memory) VALUES (1, 1, '예전 기억');
                """
            )
            conn.commit()
            conn.close()

            with patch.object(database_module, "DATABASE_PATH", db_path):
                database = database_module.Database()
                char1 = database.create_character(1, "플레타")
                database.add_memory(1, char1, "새 기억", category="explicit")
                database.add_memory(2, char1, "남의 기억", category="profile")

                rows = database.get_memories_detailed(1, char1)
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0]["memory"], "새 기억")
                self.assertEqual(rows[0]["category"], "explicit")
                self.assertEqual(rows[1]["memory"], "예전 기억")
                self.assertEqual(rows[1]["category"], "general")
                mem_id = rows[0]["id"]

                # 다른 유저는 삭제 불가
                self.assertFalse(database.delete_memory(2, char1, mem_id))
                self.assertTrue(database.delete_memory(1, char1, mem_id))
                self.assertEqual(len(database.get_memories_detailed(1, char1)), 1)

                self.assertEqual(database.clear_memories(1, char1), 1)
                self.assertEqual(database.get_memories_detailed(1, char1), [])
                self.assertEqual(len(database.get_memories_detailed(2, char1)), 1)
                database.conn.close()

    def test_update_character_enforces_owner_and_delete_cleans_moods(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "char_edit.db"):
                database = database_module.Database()
                char_id = database.create_character(10, "루나", "옛 소개", is_public=0)
                self.assertFalse(database.update_character(99, char_id, description="탈취 시도"))
                self.assertTrue(database.update_character(10, char_id, description="새 소개", world="판타지", is_public=1))
                updated = database.get_character(char_id)
                self.assertEqual(updated["description"], "새 소개")
                self.assertEqual(updated["world"], "판타지")
                self.assertEqual(updated["is_public"], 1)

                database.set_mood(10, char_id, "기쁨", 80, "테스트", time.time())
                self.assertTrue(database.delete_character(10, "루나"))
                self.assertIsNone(database.get_mood(10, char_id))
                database.conn.close()


class CogAndUITests(unittest.IsolatedAsyncioTestCase):
    async def test_memory_commands_add_list_remove_clear(self):
        cog = AI(SimpleNamespace())
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "cog_mem.db"):
                database = database_module.Database()
                char_id = database.create_character(5, "플레타")
                database.set_selected_character(5, char_id)

                with patch("cogs.ai.db", database), patch.object(memory_service, "db", database):
                    add_ix = SimpleNamespace(
                        user=SimpleNamespace(id=5),
                        response=SimpleNamespace(send_message=AsyncMock()),
                    )
                    await AI.memory_add.callback(cog, add_ix, "고양이를 키우고 있어")
                    self.assertIn("저장했어요", add_ix.response.send_message.await_args.args[0])

                    list_ix = SimpleNamespace(
                        user=SimpleNamespace(id=5),
                        response=SimpleNamespace(send_message=AsyncMock()),
                    )
                    await AI.memory_list.callback(cog, list_ix)
                    embed = list_ix.response.send_message.await_args.kwargs["embed"]
                    self.assertIn("고양이를 키우고 있어", embed.description)

                    mem_id = database.get_memories_detailed(5, char_id)[0]["id"]
                    rem_ix = SimpleNamespace(
                        user=SimpleNamespace(id=5),
                        response=SimpleNamespace(send_message=AsyncMock()),
                    )
                    await AI.memory_remove.callback(cog, rem_ix, mem_id)
                    self.assertIn("삭제했습니다", rem_ix.response.send_message.await_args.args[0])
                    self.assertEqual(database.get_memories_detailed(5, char_id), [])
                database.conn.close()

    async def test_character_edit_inline_and_modal(self):
        cog = Character(SimpleNamespace())
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with patch.object(database_module, "DATABASE_PATH", Path(directory) / "cog_edit.db"):
                database = database_module.Database()
                database.create_character(7, "별이", "초기 소개", "다정", "반말", "일상", "", 0)

                with patch("cogs.character.db", database):
                    # 인자 생략 시 CharacterModal 오픈
                    modal_ix = SimpleNamespace(
                        user=SimpleNamespace(id=7),
                        response=SimpleNamespace(send_message=AsyncMock(), send_modal=AsyncMock()),
                    )
                    await Character.edit.callback(cog, modal_ix, target_name="별이")
                    modal_ix.response.send_modal.assert_awaited_once()
                    sent_modal = modal_ix.response.send_modal.await_args.args[0]
                    self.assertIsInstance(sent_modal, CharacterModal)
                    self.assertEqual(sent_modal.name.default, "별이")
                    self.assertEqual(sent_modal.world.default, "일상")

                    # 인자 전달 시 바로 업데이트
                    edit_ix = SimpleNamespace(
                        user=SimpleNamespace(id=7),
                        response=SimpleNamespace(send_message=AsyncMock(), send_modal=AsyncMock()),
                    )
                    await Character.edit.callback(
                        cog, edit_ix, target_name="별이", description="업데이트 소개", world="사이버펑크", public=True
                    )
                    row = database.get_character_by_name(7, "별이")
                    self.assertEqual(row["description"], "업데이트 소개")
                    self.assertEqual(row["world"], "사이버펑크")
                    self.assertEqual(row["is_public"], 1)
                database.conn.close()

    async def test_character_view_pagination(self):
        chars = [{"id": i, "name": f"캐릭터{i}", "description": f"소개{i}"} for i in range(1, 31)]
        cb = AsyncMock()
        view = CharacterView(chars, cb, owner_id=100)
        self.assertEqual(view.total_pages, 2)
        self.assertEqual(len(view._page_slice()), 25)

        next_ix = SimpleNamespace(
            user=SimpleNamespace(id=100),
            response=SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock(), is_done=lambda: False),
        )
        await view._on_next(next_ix)
        self.assertEqual(view.page, 1)
        self.assertEqual(len(view._page_slice()), 5)
        next_ix.response.edit_message.assert_awaited_once()

    async def test_status_card_includes_mood_label(self):
        view = build_affection_card({
            "character_name": "플레타",
            "delta": 4,
            "old_value": 20,
            "new_value": 24,
            "old_level": "🙂 인지함 (Level 2)",
            "new_level": "🙂 인지함 (Level 2)",
            "reasons": ["칭찬"],
            "mood_label": "😊 기쁨",
        })
        self.assertIsInstance(view, discord.ui.LayoutView)


class AIOptimizationAndPromptTests(unittest.TestCase):
    def test_free_providers_precede_openai_in_pool(self):
        for free_provider in ("groq", "nvidia", "gemini", "openrouter", "cloudflare", "huggingface", "ollama"):
            self.assertLess(
                ai_service._PROVIDER_POOL.index(free_provider),
                ai_service._PROVIDER_POOL.index("openai"),
            )

    def test_concurrent_request_generation_is_thread_safe(self):
        with patch.dict("os.environ", {"GROQ_API_KEY": "k1", "GEMINI_API_KEY": "k2"}, clear=True), \
             patch.object(ai_service, "_single_api_call", return_value="안녕!"):
            with ThreadPoolExecutor(max_workers=6) as executor:
                results = list(
                    executor.map(
                        lambda _: ai_service._request_generation([{"role": "user", "content": "안녕"}]),
                        range(18),
                    )
                )
        self.assertEqual(results, ["안녕!"] * 18)

    def test_prompt_builder_includes_mood(self):
        character = {"id": 2, "name": "플레타", "description": "", "personality": "", "speech": "", "world": ""}
        with patch.object(prompt_builder.db, "get_conversation", return_value=[]), \
             patch.object(prompt_builder.db, "get_summary", return_value=""), \
             patch.object(prompt_builder, "get_memories", return_value=[]), \
             patch.object(prompt_builder.AffectionService, "get", return_value=50), \
             patch.object(prompt_builder.AffectionService, "get_level", return_value="😊 친함"), \
             patch.object(prompt_builder.MoodService, "get", return_value={
                 "mood": "설렘", "intensity": 72, "label": "💗 설렘", "guidance": "다정한 분위기"
             }):
            messages = prompt_builder.build_prompt(17, character, "안녕")
        self.assertIn("Mood: 💗 설렘 (72/100", messages[0]["content"])


if __name__ == "__main__":
    unittest.main()
