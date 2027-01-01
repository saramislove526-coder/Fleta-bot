import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import bot as bot_module
from cogs.admin import Admin
from cogs.alarms import Alarms
from cogs.character import Character
from cogs.events import Events
from database import database as db_mod
from services import (
    agent_core,
    ai_service,
    channel_context,
    eval_suite,
    gif_service,
    grounding,
    learning,
    memory as memory_svc,
    persona,
    prompt_builder,
    tools,
    web_search,
    youtube_service,
)
from ui.feedback_view import FeedbackView


class Step1HardeningAndRAMTests(unittest.TestCase):
    def test_bot_intents_and_cache_optimized_for_512mb(self):
        self.assertFalse(bot_module.intents.presences)
        self.assertFalse(bot_module.intents.members)
        self.assertTrue(bot_module.intents.message_content)
        self.assertEqual(bot_module.bot._connection.max_messages, 200)

    def test_gif_service_skips_api_when_key_empty(self):
        mock_client = MagicMock()
        scrape_resp = MagicMock(status_code=200, text='https://static.klipy.com/ii/abc/cat.gif')
        mock_client.get.return_value = scrape_resp
        with patch.object(gif_service, "KLIPY_API_KEY", ""), \
             patch.object(gif_service, "_get_http_client", return_value=mock_client):
            url = gif_service.search_gif("고양이")
        self.assertEqual(url, "https://static.klipy.com/ii/abc/cat.gif")
        self.assertEqual(mock_client.get.call_count, 1)
        self.assertIn("klipy.com/search/", mock_client.get.call_args.args[0])

    def test_secondary_api_key_alone_enables_provider(self):
        with patch.dict(os.environ, {"GROQ_API_KEY2": "backup_k"}, clear=True):
            self.assertTrue(ai_service._is_provider_configured("groq"))
            self.assertEqual(ai_service._provider_keys("groq"), ["backup_k"])

    def test_rate_limit_fails_over_to_second_model_on_same_key(self):
        called_models: list[str] = []

        def fake_raw(provider, messages, model=None, key_index=0, **kwargs):
            called_models.append(f"{provider}:{model}#{key_index}")
            if model == "m1":
                raise ai_service.AIRateLimitError("tpm limit", retry_after=15.0)
            return {"content": "두 번째 모델 응답 성공!", "tool_calls": [], "provider": provider, "model": model}

        with patch.dict(os.environ, {"GROQ_API_KEY": "single_key"}, clear=True), \
             patch.dict(ai_service._PROVIDER_MODELS, {"groq": ["m1", "m2"]}), \
             patch.object(ai_service, "_single_api_call_raw", side_effect=fake_raw):
            ai_service._provider_cooldowns.clear()
            ai_service._model_cooldowns.clear()
            ai_service._rate_cooldowns.clear()
            res = ai_service._request_chat_completion([{"role": "user", "content": "안녕"}])
        self.assertEqual(res["content"], "두 번째 모델 응답 성공!")
        self.assertEqual(called_models, ["groq:m1#0", "groq:m2#0"])

    def test_413_payload_too_large_triggers_compact_retry(self):
        calls: list[int] = []

        def fake_raw(provider, messages, model=None, key_index=0, **kwargs):
            total_chars = sum(len(str(m.get("content") or "")) for m in messages)
            calls.append(total_chars)
            if total_chars > 3000:
                raise ai_service.AIRateLimitError("413 Request too large", payload_too_large=True)
            return {"content": "경량 재시도 성공!", "tool_calls": [], "provider": provider, "model": model}

        huge_messages = [
            {"role": "system", "content": "S" * 2400},
            *[{"role": "user" if i % 2 == 0 else "assistant", "content": "H" * 600} for i in range(10)],
            {"role": "user", "content": "요약해줘 " + ("U" * 500)},
        ]
        with patch.dict(os.environ, {"GROQ_API_KEY": "single_key"}, clear=True), \
             patch.dict(ai_service._PROVIDER_MODELS, {"groq": ["m1"]}), \
             patch.object(ai_service, "_single_api_call_raw", side_effect=fake_raw):
            ai_service._provider_cooldowns.clear()
            ai_service._model_cooldowns.clear()
            ai_service._rate_cooldowns.clear()
            res = ai_service._request_chat_completion(huge_messages)
        self.assertEqual(res["content"], "경량 재시도 성공!")
        self.assertEqual(len(calls), 2)
        self.assertLess(calls[1], calls[0])

    def test_compact_mode_reduces_prompt_size_while_keeping_persona_state(self):
        character = {
            "id": 1, "name": "플레타", "description": "소개", "personality": "다정함",
            "speech": "반말로 다정하게", "world": "일상", "honorific_policy": "banmal",
        }
        history = [{"role": "user" if i % 2 == 0 else "assistant", "content": "대화 " * 100, "timestamp": "2026-12-26 01:00:00"} for i in range(20)]
        memories = [f"기억 {i} " + ("x" * 120) for i in range(15)]
        with patch.object(prompt_builder.db, "get_conversation", side_effect=lambda u, c, lim: history[-lim:]), \
             patch.object(prompt_builder.db, "get_summary", return_value="요약 " * 700), \
             patch.object(prompt_builder.db, "get_user_preferences", return_value=[]), \
             patch.object(prompt_builder, "get_memories", return_value=memories), \
             patch.object(prompt_builder.AffectionService, "get", return_value=60), \
             patch.object(prompt_builder.AffectionService, "get_level", return_value="친함"), \
             patch.object(prompt_builder.MoodService, "get", return_value={"mood": "평온", "intensity": 50, "label": "🌿 평온", "guidance": "차분"}):
            with patch.dict(os.environ, {}, clear=True):
                full_msgs = prompt_builder.build_prompt(1, character, "뭐해?", compact_mode=False)
                compact_msgs = prompt_builder.build_prompt(1, character, "뭐해?", compact_mode=True)
        full_chars = sum(len(m["content"]) for m in full_msgs)
        compact_chars = sum(len(m["content"]) for m in compact_msgs)
        self.assertLess(compact_chars, full_chars * 0.7)
        self.assertIn("Mood: 🌿 평온", compact_msgs[0]["content"])
        self.assertIn("Always use natural Korean 반말", compact_msgs[0]["content"])

    def test_background_fact_extraction_throttling_saves_tokens(self):
        ai_service._FACT_EXTRACT_COOLDOWNS.clear()
        self.assertFalse(ai_service._should_extract_facts_llm(101, "나는 고양이 키워요 아주 귀여워요", fact_saved=True))
        self.assertFalse(ai_service._should_extract_facts_llm(101, "오늘 뭐해?", fact_saved=False))
        self.assertFalse(ai_service._should_extract_facts_llm(101, "오늘 날씨가 꽤 쌀쌀한 것 같네", fact_saved=False))
        self.assertTrue(ai_service._should_extract_facts_llm(101, "요즘 나는 퇴근하고 러닝하는 데 푹 빠져있어", fact_saved=False))
        # 동일 유저 45초 이내 중복 추출 차단
        self.assertFalse(ai_service._should_extract_facts_llm(101, "그리고 나는 주말마다 카페에서 코딩도 자주 해", fact_saved=False))

    def test_youtube_caches_capped_transcript(self):
        long_txt = "가" * 30000
        info = youtube_service.YouTubeVideoInfo(
            video_id="abcdefghijk",
            url="https://www.youtube.com/watch?v=abcdefghijk",
            title="긴 영상",
            author="채널",
            duration_seconds=3600,
            description="설명",
            transcript=youtube_service._sample_transcript(long_txt, 16000),
            transcript_language="ko",
            thumbnail_url="https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg",
        )
        self.assertLessEqual(len(info.transcript), 16100)

    def test_webpage_stream_stops_at_max_bytes(self):
        consumed_chunks = 0

        class _MockStreamResp:
            status_code = 200
            is_success = True
            headers = {"content-type": "text/html; charset=utf-8"}
            encoding = "utf-8"

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def iter_bytes(self, chunk_size=16384):
                nonlocal consumed_chunks
                chunk = b"<p>" + (b"A" * 16377) + b"</p>"
                for _ in range(30):
                    consumed_chunks += 1
                    yield chunk

        mock_client = MagicMock()
        mock_client.stream.return_value = _MockStreamResp()
        url = "https://example.com/huge-article"
        with web_search._CACHE_LOCK:
            web_search._PAGE_CACHE.clear()
        try:
            with patch.object(web_search.httpx, "get", web_search._ORIGINAL_HTTPX_GET), \
                 patch.object(web_search, "_is_safe_public_host", return_value=True), \
                 patch.object(web_search, "_get_http_client", return_value=mock_client):
                res = web_search._fetch_single_webpage(url)
        finally:
            with web_search._CACHE_LOCK:
                web_search._PAGE_CACHE.clear()

        self.assertIsNotNone(res)
        self.assertLessEqual(len(res["content"]), 2000)
        self.assertGreater(consumed_chunks, 0)
        self.assertLess(consumed_chunks, 20)

    def test_database_close_all_connections_cleans_worker_thread_conns(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch.object(db_mod, "DATABASE_PATH", Path(tmp) / "threads.db"):
                database = db_mod.Database()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(lambda: database.conn.execute("SELECT 1").fetchone()).result()
                tracked_conns = list(database._connections)
                self.assertEqual(len(tracked_conns), 2)
                database.close_all_connections()
                self.assertEqual(len(database._connections), 0)
                for conn in tracked_conns:
                    with self.assertRaises(sqlite3.ProgrammingError):
                        conn.execute("SELECT 1")



class Step2ArchiveAndIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_log_never_leaks_dm_and_isolates_guilds(self):
        cog = Events(SimpleNamespace(user=SimpleNamespace(id=999)))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch.object(db_mod, "DATABASE_PATH", Path(tmp) / "iso.db"):
                database = db_mod.Database()
                database.set_chat_log_channel_id(100, "5555")

                dm_msg = SimpleNamespace(
                    guild=None,
                    author=SimpleNamespace(id=1, __str__=lambda s: "user1"),
                    channel=SimpleNamespace(id=777),
                )
                guild2_msg = SimpleNamespace(
                    guild=SimpleNamespace(id=200),
                    author=SimpleNamespace(id=1, __str__=lambda s: "user1"),
                    channel=SimpleNamespace(id=888),
                )
                cog.bot.get_channel = MagicMock()
                with patch("cogs.events.db", database):
                    await cog._send_chat_log(dm_msg, "비밀 디엠", "응답")
                    await cog._send_chat_log(guild2_msg, "서버2 대화", "응답")
                cog.bot.get_channel.assert_not_called()
                database.close_all_connections()

    async def test_repeating_alarm_skips_past_offline_cycles(self):
        mock_channel = MagicMock(spec=discord.abc.Messageable)
        mock_channel.send = AsyncMock()
        bot = SimpleNamespace(get_channel=MagicMock(return_value=mock_channel))
        cog = Alarms(bot)
        three_days_ago = time.time() - (86400 * 3 + 10)
        due = [{"id": 9, "user_id": 1, "channel_id": 222, "fire_at": three_days_ago, "note": "약 먹기", "repeat_seconds": 86400}]
        with patch("cogs.alarms.db") as mock_db:
            mock_db.get_due_alarms.return_value = due
            await cog._fire_due_alarms()
        mock_db.reschedule_alarm.assert_called_once()
        new_fire = mock_db.reschedule_alarm.call_args.args[1]
        self.assertGreater(new_fire, time.time())


class Step3MemoryAndPersonaTests(unittest.TestCase):
    def test_hybrid_memory_retrieval_contradiction_and_eviction(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch.object(db_mod, "DATABASE_PATH", Path(tmp) / "mem_fts.db"), \
                 patch.object(db_mod, "MAX_MEMORY_ITEMS", 35):
                database = db_mod.Database()
                with patch.object(memory_svc, "db", database), \
                     patch.object(memory_svc, "MAX_MEMORY_ITEMS", 35):
                    cid = database.create_character(1, "플레타")
                    memory_svc.remember_message(1, cid, "나는 서울 살아")
                    memory_svc.remember_message(1, cid, "나는 오늘 너무 피곤해")  # 일회성 잡담 필터
                    memory_svc.remember_message(1, cid, "나 부산으로 이사했어")  # 거주지 대체
                    memory_svc.save_memory(1, cid, "내 고양이는 치즈태비 나비야", category="explicit")
                    for i in range(40):
                        memory_svc.save_memory(1, cid, f"일반 메모 항목 {i}", category="general", importance=1)

                    active = memory_svc.get_memories(1, cid)
                    self.assertTrue(any("고양이" in m for m in active))
                    self.assertTrue(any("부산" in m for m in active))
                    self.assertFalse(any("서울" in m for m in active))
                    self.assertFalse(any("피곤해" in m for m in active))

                    retrieved = memory_svc.retrieve_relevant_memories(1, cid, "부산 고양이", limit=5)
                    texts = [r["memory"] for r in retrieved]
                    self.assertTrue(any("고양이" in t for t in texts))
                    self.assertTrue(any("부산" in t for t in texts))
                database.close_all_connections()

    def test_honorific_policy_and_dialogue_examples_in_prompt(self):
        character = {
            "id": 1,
            "name": "루나",
            "description": "차분한 마법사",
            "personality": "지적임",
            "speech": "무조건 반말로 대답한다",
            "world": "판타지",
            "dialogue_examples": "유저: 안녕하세요\n루나: 응, 왔어?",
            "honorific_policy": "auto",
        }
        with patch.object(prompt_builder.db, "get_conversation", return_value=[]), \
             patch.object(prompt_builder.db, "get_summary", return_value=""), \
             patch.object(prompt_builder.db, "get_user_preferences", return_value=[]), \
             patch.object(prompt_builder, "get_memories", return_value=[]), \
             patch.object(prompt_builder.AffectionService, "get", return_value=75), \
             patch.object(prompt_builder.MoodService, "get", return_value={"mood": "평온", "intensity": 50, "label": "🌿 평온", "guidance": "차분"}):
            msgs = prompt_builder.build_prompt(1, character, "안녕하세요")
        sys_txt = msgs[0]["content"]
        self.assertIn("Always use natural Korean 반말", sys_txt)
        self.assertIn("[Voice & Rhythm Examples]", sys_txt)
        self.assertIn("응, 왔어?", sys_txt)


class Step4AgentToolsAndSemanticGroundingTests(unittest.TestCase):
    def test_react_agent_loop_executes_tools_and_synthesizes(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch.object(db_mod, "DATABASE_PATH", Path(tmp) / "agent.db"):
                database = db_mod.Database()
                cid = database.create_character(1, "플레타")
                database.add_memory(1, cid, "좋아하는 숫자는 7이야", category="explicit")

                responses = iter([
                    {
                        "content": "",
                        "tool_calls": [{
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "calculate", "arguments": '{"expression": "125 * 8"}'},
                        }],
                        "provider": "groq",
                        "model": "test-model",
                    },
                    {
                        "content": "계산 결과는 1000이야!",
                        "tool_calls": [],
                        "provider": "groq",
                        "model": "test-model",
                    },
                ])

                with patch.object(tools, "db", database):
                    ctx = tools.ToolExecutionContext(user_id=1, character_id=cid, channel_id=10)
                    res = agent_core.run_agent_loop(
                        [{"role": "system", "content": "sys"}, {"role": "user", "content": "125 * 8 계산해줘"}],
                        ctx,
                        lambda *a, **k: next(responses),
                    )
                self.assertEqual(res["content"], "계산 결과는 1000이야!")
                self.assertEqual(res["tools_used"], ["calculate"])
                database.close_all_connections()

    def test_semantic_audit_catches_entity_mismatch(self):
        llm_critic = lambda *a: '{"supported": false, "issues": ["A 제품 가격을 B 제품 가격과 혼동함"]}'
        issues = grounding.semantic_audit_claims(
            "A는 500달러, B는 900달러야",
            "A는 900달러, B는 500달러다",
            "가격 비교",
            llm_critic,
        )
        self.assertEqual(issues, ["A 제품 가격을 B 제품 가격과 혼동함"])

    def test_channel_context_ring_buffer(self):
        channel_context.record_channel_message(9001, 1, "민수", "오늘 점심 뭐 먹지?")
        channel_context.record_channel_message(9001, 2, "지영", "라멘 어때?")
        ctx = channel_context.get_recent_channel_context(9001, exclude_author_id=2, exclude_text="라멘 어때?")
        self.assertIn("민수: 오늘 점심 뭐 먹지?", ctx)
        self.assertNotIn("지영: 라멘 어때?", ctx)


class Step5LearningEvalAndTasksTests(unittest.IsolatedAsyncioTestCase):
    async def test_learning_preferences_feedback_view_and_export(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db_path = Path(tmp) / "learn.db"
            with patch.object(db_mod, "DATABASE_PATH", db_path):
                database = db_mod.Database()
                cid = database.create_character(1, "플레타")
                with patch.object(learning, "db", database):
                    tid = learning.log_interaction_trace(
                        1, cid, provider="groq", model="m1", path_mode="fast",
                        user_message="내 이메일 test@example.com 이야", assistant_response="알겠어 <@12345>",
                    )
                    learned = learning.detect_and_learn_from_message(1, cid, "너무 길어 앞으로 짧게 말해줘 틀렸어")
                    self.assertTrue(any(k == "answer_length" for k, _ in learned))
                    prefs = database.get_user_preferences(1, cid)
                    self.assertEqual(prefs[0]["pref_key"], "answer_length")

                    view = FeedbackView(owner_id=1, character_id=cid, trace_id=tid)
                    ix = SimpleNamespace(
                        user=SimpleNamespace(id=1),
                        response=SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock()),
                        followup=SimpleNamespace(send=AsyncMock()),
                    )
                    await view.btn_like.callback(ix)
                    stats = database.get_feedback_stats(1)
                    self.assertEqual(stats["positive"], 1)
                    self.assertEqual(stats["negative"], 1)

                from scripts.export_training_data import export_jsonl
                sft_n, dpo_n = export_jsonl(db_path, Path(tmp) / "exports")
                self.assertEqual(sft_n, 1)
                self.assertEqual(dpo_n, 1)
                sft_text = (Path(tmp) / "exports" / "fleta_sft.jsonl").read_text(encoding="utf-8")
                self.assertIn("<EMAIL>", sft_text)
                self.assertIn("<USER>", sft_text)
                database.close_all_connections()

    def test_offline_eval_suite_passes(self):
        report = eval_suite.run_offline_eval()
        self.assertEqual(report["failed"], 0, report)

    async def test_autonomous_task_executes_once_and_reschedules(self):
        mock_channel = MagicMock(spec=discord.abc.Messageable)
        mock_channel.send = AsyncMock()
        cog = Alarms(SimpleNamespace(get_channel=MagicMock(return_value=mock_channel)))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch.object(db_mod, "DATABASE_PATH", Path(tmp) / "tasks.db"):
                database = db_mod.Database()
                tid = database.add_agent_task(
                    1, 222, "뉴스 브리핑", "오늘 주요 AI 소식 요약", time.time() - 5, repeat_seconds=86400
                )
                with patch("cogs.alarms.db", database), \
                     patch("services.ai_service.generate_response", new_callable=AsyncMock, return_value=("오늘의 AI 요약입니다.", {})):
                    await cog._run_due_agent_tasks()
                mock_channel.send.assert_awaited_once()
                rows = database.get_user_agent_tasks(1)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["id"], tid)
                self.assertEqual(rows[0]["run_count"], 1)
                self.assertGreater(rows[0]["next_run_at"], time.time())
                database.close_all_connections()

    async def test_character_on_ready_registers_views_only_once(self):
        bot = SimpleNamespace(add_view=MagicMock())
        cog = Character(bot)
        with patch("cogs.character.db.get_public_characters_with_threads", return_value=[{"id": 10}, {"id": 20}]):
            await cog.on_ready()
            await cog.on_ready()
        self.assertTrue(cog._views_registered)
        self.assertEqual(bot.add_view.call_count, 2)

    async def test_events_on_message_attaches_feedback_view_and_schedules_maintenance(self):
        cog = Events(SimpleNamespace(user=SimpleNamespace(id=999)))
        typing_ctx = MagicMock()
        typing_ctx.__aenter__ = AsyncMock(return_value=None)
        typing_ctx.__aexit__ = AsyncMock(return_value=False)

        message = SimpleNamespace(
            guild=None,
            author=SimpleNamespace(id=55, bot=False, display_name="유저", __str__=lambda s: "user55"),
            content="플레타야 최신 AI 소식 알려줘",
            attachments=[],
            stickers=[],
            mentions=[],
            reference=None,
            embeds=[],
            channel=SimpleNamespace(id=777, typing=MagicMock(return_value=typing_ctx)),
            reply=AsyncMock(),
        )
        meta = {
            "user_id": 55,
            "character_id": 1,
            "path_mode": "agent",
            "trace_id": 42,
            "grounded": True,
        }
        ai_reply = (
            "최신 AI 동향 요약입니다. 검색 근거를 바탕으로 핵심 변화와 활용 포인트를 차근차근 정리해 드렸어요.",
            {"level_changed": False, "character_id": 1, "_meta": dict(meta)},
        )
        # '알려줘'가 알람 의도 판단(실제 AI 호출)을 깨워 테스트가 25초씩 걸리던 것을 막습니다.
        with patch("cogs.events.generate_response", new_callable=AsyncMock, return_value=ai_reply), \
             patch("cogs.events.detect_alarm_intent", return_value=None), \
             patch.object(cog, "_schedule_maintenance") as mock_sched:
            await cog.on_message(message)

        message.reply.assert_awaited_once()
        reply_view = message.reply.call_args.kwargs.get("view")
        try:
            self.assertIsInstance(reply_view, FeedbackView)
            self.assertEqual(reply_view.trace_id, 42)
        finally:
            if reply_view is not None:
                reply_view.stop()
        mock_sched.assert_called_once()
        self.assertEqual(mock_sched.call_args.args[0]["trace_id"], 42)


class ModelRefreshAndCompatibilityTests(unittest.TestCase):
    def test_default_models_use_verified_current_free_and_vision_models(self):
        import config as cfg

        self.assertEqual(cfg.GEMINI_MODELS[0], "gemini-helium")
        self.assertNotIn("gemini-2.5-flash", cfg.GEMINI_MODELS)
        self.assertEqual(cfg.OPENROUTER_MODELS[0], "openrouter/free")
        self.assertNotIn("openai/gpt-oss-20b:free", cfg.OPENROUTER_MODELS)
        self.assertIn("qwen/qwen3.8-27b", cfg.GROQ_MODELS)
        self.assertIn("qwen/qwen4-35b-a3b", cfg.NVIDIA_MODELS)

    def test_gemini_reasoning_effort_normalizes_for_gemini3_and_4(self):
        self.assertEqual(ai_service._normalize_gemini_reasoning_effort("gemini-2.5-flash", "none"), "none")
        self.assertEqual(ai_service._normalize_gemini_reasoning_effort("gemini-helium", "none"), "minimal")
        self.assertEqual(ai_service._normalize_gemini_reasoning_effort("gemini-3.5-flash-lite", "none"), "minimal")
        self.assertEqual(ai_service._normalize_gemini_reasoning_effort("gemini-4-hydrogen", "none"), "low")
        self.assertEqual(ai_service._normalize_gemini_reasoning_effort("gemini-4-hydrogen", "minimal"), "low")
        self.assertIsNone(ai_service._normalize_gemini_reasoning_effort("gemini-helium", None))

    def test_gemini_400_reasoning_effort_retries_cleanly(self):
        sent_bodies: list[dict] = []

        def fake_post(url, headers=None, json=None, timeout=None):
            sent_bodies.append(dict(json))
            if "reasoning_effort" in json:
                return ai_service.httpx.Response(400, text='{"error":{"message":"Invalid reasoning_effort"}}')
            return ai_service.httpx.Response(
                200,
                json={"choices": [{"message": {"content": "재시도 성공!"}}]},
            )

        with patch.dict(os.environ, {"GEMINI_API_KEY": "gk"}, clear=True), \
             patch.object(ai_service.httpx, "post", side_effect=fake_post):
            res = ai_service._single_api_call_raw(
                "gemini",
                [{"role": "user", "content": "안녕"}],
                model="gemini-helium",
                reasoning_effort="none",
            )
        self.assertEqual(res["content"], "재시도 성공!")
        self.assertEqual(len(sent_bodies), 2)
        self.assertEqual(sent_bodies[0]["reasoning_effort"], "minimal")
        self.assertNotIn("reasoning_effort", sent_bodies[1])

    def test_vision_detection_covers_new_multimodal_models_and_skips_text_only(self):
        self.assertTrue(ai_service._supports_vision_model("openrouter", "openrouter/free"))
        self.assertTrue(ai_service._supports_vision_model("openrouter", "google/gemma-4-31b-it:free"))
        self.assertFalse(ai_service._supports_vision_model("openrouter", "nvidia/nemotron-3.5-lightning:free"))
        self.assertTrue(ai_service._supports_vision_model("nvidia", "qwen/qwen4-35b-a3b"))
        self.assertTrue(ai_service._supports_vision_model("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b"))
        self.assertTrue(ai_service._supports_vision_model("cloudflare", "@cf/qwen/qwen3.8-27b"))
        self.assertFalse(ai_service._supports_vision_model("cloudflare", "@cf/meta/llama-3.3-70b-instruct-fp8-fast"))
        self.assertTrue(ai_service._supports_vision_model("ollama", "qwen3.5:9b"))
        self.assertFalse(ai_service._supports_vision_model("ollama", "gpt-oss:20b"))

        captured: list[dict] = []

        def fake_post(url, headers=None, json=None, timeout=None):
            captured.append(json)
            return ai_service.httpx.Response(200, json={"choices": [{"message": {"content": "이미지 확인"}}]})

        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "ork"}, clear=True), \
             patch.object(ai_service.httpx, "post", side_effect=fake_post):
            ai_service._single_api_call_raw(
                "openrouter",
                [{"role": "user", "content": "이 사진 뭐야?"}],
                image_urls=["https://example.com/a.png"],
                model="openrouter/free",
            )
        self.assertIsInstance(captured[0]["messages"][-1]["content"], list)
        self.assertEqual(captured[0]["messages"][-1]["content"][1]["type"], "image_url")

    def test_cloudflare_provider_requires_account_and_handles_neuron_quota(self):
        with patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "cftok"}, clear=True), \
             patch.object(ai_service, "CLOUDFLARE_ACCOUNT_ID", ""):
            self.assertFalse(ai_service._is_provider_configured("cloudflare"))

        quota_resp = ai_service.httpx.Response(
            429,
            text='{"errors":[{"message":"You have used up your daily free allocation of 10,000 neurons."}]}',
        )
        with patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "cftok", "CLOUDFLARE_ACCOUNT_ID": "acct123"}, clear=True), \
             patch.object(ai_service.httpx, "post", return_value=quota_resp) as mock_post:
            self.assertTrue(ai_service._is_provider_configured("cloudflare"))
            with self.assertRaises(ai_service.AIRateLimitError) as caught:
                ai_service._single_api_call_raw(
                    "cloudflare",
                    [{"role": "user", "content": "안녕"}],
                    model="@cf/qwen/qwen3.8-27b",
                )
        self.assertTrue(caught.exception.quota_exhausted)
        self.assertIn("/accounts/acct123/ai/v1/chat/completions", mock_post.call_args.args[0])

    def test_channel_thought_blocks_stripped_from_completion(self):
        def fake_raw(provider, messages, **kwargs):
            return {
                "content": "<|channel>thought\n내부 추론\n<channel|>안녕! 반가워.",
                "tool_calls": [],
                "provider": provider,
                "model": "gemma4:e4b",
            }

        with patch.dict(os.environ, {"GEMINI_API_KEY": "gk"}, clear=True), \
             patch.object(ai_service, "_single_api_call_raw", side_effect=fake_raw):
            ai_service._provider_cooldowns.clear()
            ai_service._model_cooldowns.clear()
            ai_service._rate_cooldowns.clear()
            res = ai_service._request_chat_completion([{"role": "user", "content": "안녕"}])
        self.assertEqual(res["content"], "안녕! 반가워.")


if __name__ == "__main__":
    unittest.main()

