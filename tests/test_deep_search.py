import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from cogs.utility import Utility
from services import ai_service, deep_search, prompt_builder, web_search


class DeepSearchPlanningTests(unittest.TestCase):
    def test_detects_complex_queries_without_false_positives_on_simple_ones(self):
        for q in (
            "RTX 5080 vs RX 9070 XT 가격 스펙 비교해줘",
            "서울이랑 도쿄 내일 날씨 비교해줘",
            "아이폰 17 출시일, 예상 가격, 디자인 변화 알려줘",
            "비트코인 급등 원인 자세히 분석해서 검토해줘",
        ):
            with self.subTest(complex_q=q):
                self.assertTrue(deep_search.is_complex_search_query(q))

        for q in (
            "이완용은 누구야?",
            "엔비디아 CEO 누구야?",
            "서울 날씨 어때?",
            "광합성 원리 알려줘",
        ):
            with self.subTest(simple_q=q):
                self.assertFalse(deep_search.is_complex_search_query(q))

    def test_decomposes_comparisons_and_multi_aspect_safely(self):
        comp = deep_search.plan_complex_search("RTX 5080이랑 RX 9070 XT 가격 스펙 비교해줘")
        self.assertTrue(comp.needs_comparison)
        self.assertEqual(comp.sub_queries, ["RTX 5080 가격 스펙", "RX 9070 XT 가격 스펙"])

        weather_comp = deep_search.plan_complex_search("서울이랑 도쿄 내일 날씨 비교")
        self.assertTrue(weather_comp.needs_comparison)
        self.assertEqual(weather_comp.sub_queries, ["서울 내일 날씨", "도쿄 내일 날씨"])

        aspects = deep_search.plan_complex_search("아이폰 17 출시일이랑 가격, 스펙 알려줘")
        self.assertEqual(aspects.sub_queries, ["아이폰 17 출시일", "아이폰 17 가격", "아이폰 17 스펙"])

        # "결과" 같은 단어의 "-과"에서 잘못 분해되지 않아야 함
        no_false_split = deep_search.plan_complex_search("오늘 경기 결과 자세히 분석해줘")
        self.assertEqual(no_false_split.sub_queries, ["오늘 경기 결과"])

    def test_ai_planner_refinement_and_invalid_json_fallback(self):
        llm_ok = lambda msgs, mt, tmp: '```json\n{"sub_queries": ["엔비디아 블랙웰 출시 배경", "TSMC CoWoS 공급량"], "aspects": ["블랙웰", "CoWoS"], "needs_comparison": false}\n```'
        plan = deep_search.plan_complex_search("엔비디아 차세대 GPU 공급이 왜 지연됐는지 원인 검토해줘", llm_fn=llm_ok)
        self.assertTrue(plan.used_ai)
        self.assertEqual(plan.sub_queries, ["엔비디아 블랙웰 출시 배경", "TSMC CoWoS 공급량"])

        llm_bad = lambda msgs, mt, tmp: "not json"
        fallback = deep_search.plan_complex_search("RTX 5080 vs RX 9070 XT 비교", llm_fn=llm_bad)
        self.assertFalse(fallback.used_ai)
        self.assertEqual(fallback.sub_queries, ["RTX 5080", "RX 9070 XT"])


class DeepSearchReviewAndPipelineTests(unittest.TestCase):
    def setUp(self):
        web_search._CACHE.clear()
        web_search._PAGE_CACHE.clear()

    def tearDown(self):
        web_search._CACHE.clear()
        web_search._PAGE_CACHE.clear()

    def test_review_detects_missing_entity_and_contradicting_years(self):
        plan = deep_search.SearchPlan(
            sub_queries=["RTX 5080 가격", "RX 9070 XT 가격"],
            aspects=["RTX 5080", "RX 9070 XT"],
            needs_comparison=True,
            used_ai=False,
        )
        items = [{
            "title": "RTX 5080 국내 가격 정리",
            "url": "https://example.org/5080",
            "snippet": "RTX 5080 MSRP와 국내 판매 가격 정보입니다.",
            "published_at": "2026-12-20",
            "engine": "Google News",
        }]
        review = deep_search.review_search_results("RTX 5080 vs RX 9070 XT 가격 비교", plan, items)
        self.assertFalse(review.sufficient)
        self.assertEqual(review.missing_aspects, ["RX 9070 XT"])
        self.assertIn("RX 9070 XT", review.follow_up_queries)

        # 비비교 질문에서 출처 간 연도가 크게 어긋나면 모순/주의 메모 감지
        mono_plan = deep_search.SearchPlan(["테스트 사건 연도"], ["테스트 사건"], False, False)
        conflict_items = [
            {"title": "기사1", "url": "https://a.org/1", "snippet": "이 사건은 2021년 처음 발생했다는 주장이 보도되었다.", "engine": "Web"},
            {"title": "기사2", "url": "https://b.org/2", "snippet": "공식 보고서는 2023년 발생이라고 기록했다.", "engine": "Web"},
            {"title": "기사3", "url": "https://c.org/3", "snippet": "백과에서는 2025년 사건으로 분류한다.", "engine": "Web"},
        ]
        conflict_review = deep_search.review_search_results("테스트 사건 연도", mono_plan, conflict_items)
        self.assertTrue(conflict_review.contradictions)

    def test_two_pass_deep_search_reviews_follows_up_and_reads_full_article(self):
        bundle_5080 = web_search.SearchBundle(
            context="[1] RTX 5080 정보",
            sources=[("RTX 5080 스펙", "https://tech.example.org/5080")],
            engines=["Google News"],
            items=[{
                "title": "RTX 5080 스펙",
                "url": "https://tech.example.org/5080",
                "snippet": "엔비디아 RTX 5080 기본 가격 999달러 공개.",
                "published_at": "2026-12-20",
                "engine": "Google News",
            }],
        )
        bundle_9070_followup = web_search.SearchBundle(
            context="[1] RX 9070 XT 정보",
            sources=[("RX 9070 XT 발표", "https://tech.example.org/9070xt")],
            engines=["Tavily"],
            items=[{
                "title": "RX 9070 XT 발표",
                "url": "https://tech.example.org/9070xt",
                "snippet": "AMD RX 9070 XT 가격 599달러 및 RDNA4 스펙 공개.",
                "published_at": "2026-12-21",
                "engine": "Tavily",
            }],
        )

        # 1차에서 9070 XT가 누락된 상황을 가정하고 리뷰어가 추가 검색 + 1번 본문 열람 지시
        def fake_search_details(q):
            if "RX 9070 XT" in q and "후속" not in q:
                return None if q == "RX 9070 XT 가격 스펙" else bundle_9070_followup
            if "5080" in q:
                return bundle_5080
            return bundle_9070_followup

        critic_payload = json.dumps({
            "sufficient": False,
            "missing": ["RX 9070 XT 가격"],
            "contradictions": [],
            "followup_queries": ["AMD RX 9070 XT 가격 후속 확인"],
            "read_indices": [1],
            "notes": "RTX 5080 정보는 확보됐으나 RX 9070 XT 자료가 부족해 추가 검색과 본문 열람 필요",
        }, ensure_ascii=False)
        llm_mock = MagicMock(return_value=critic_payload)

        with patch.object(deep_search, "search_web_details", side_effect=fake_search_details), \
             patch.object(
                 deep_search,
                 "fetch_webpage_contexts",
                 return_value=("[링크 1] RTX 5080 상세 벤치마크\n주소: https://tech.example.org/5080\n본문 발췌:\nRTX 5080 16GB GDDR7 상세 소비전력 360W", [("RTX 5080 스펙", "https://tech.example.org/5080")]),
             ) as mock_read:
            result = deep_search.deep_search("RTX 5080 vs RX 9070 XT 가격 스펙 비교해줘", llm_fn=llm_mock)

        self.assertIsNotNone(result)
        self.assertEqual(result.passes, 2)
        self.assertIn("AMD RX 9070 XT 가격 후속 확인", result.queries_run)
        mock_read.assert_called_once()
        self.assertIn("[검색 검토 요약]", result.context)
        self.assertIn("[심층 본문 열람 결과]", result.context)
        self.assertIn("360W", result.context)
        self.assertIn("핵심 항목 확인됨", result.review_summary)

    def test_multi_city_weather_and_multi_currency_fx(self):
        seoul_resp = MagicMock(is_success=True)
        seoul_resp.json.return_value = {
            "current": {"temperature_2m": 1.0, "apparent_temperature": -2.0, "relative_humidity_2m": 40, "precipitation": 0.0, "weather_code": 0, "wind_speed_10m": 8.0},
            "daily": {"time": ["2026-12-25"], "weather_code": [0], "temperature_2m_min": [-4.0], "temperature_2m_max": [3.0], "precipitation_probability_max": [10]},
        }
        tokyo_resp = MagicMock(is_success=True)
        tokyo_resp.json.return_value = {
            "current": {"temperature_2m": 7.0, "apparent_temperature": 5.0, "relative_humidity_2m": 70, "precipitation": 1.2, "weather_code": 61, "wind_speed_10m": 6.0},
            "daily": {"time": ["2026-12-25"], "weather_code": [61], "temperature_2m_min": [4.0], "temperature_2m_max": [10.0], "precipitation_probability_max": [80]},
        }
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(web_search.httpx, "get", side_effect=[seoul_resp, tokyo_resp]):
            bundle = web_search.search_web_details("서울이랑 도쿄 내일 날씨 비교")
        self.assertIsNotNone(bundle)
        self.assertEqual(len(bundle.items), 2)
        self.assertIn("서울", bundle.context)
        self.assertIn("도쿄", bundle.context)

        fx_resp = MagicMock(is_success=True)
        fx_resp.json.return_value = {
            "time_last_update_utc": "Fri, 25 Dec 2026 00:00:00 +0000",
            "rates": {"KRW": 1400.0, "USD": 1.0, "JPY": 150.0, "EUR": 0.9, "CNY": 7.0, "GBP": 0.8},
        }
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(web_search.httpx, "get", return_value=fx_resp):
            fx = web_search.search_web_details("100달러랑 1만5000엔 환율 얼마야?")
        self.assertIn("100달러(USD) ≈ 140,000원", fx.context)
        self.assertIn("15000엔(JPY) ≈ 140,000원", fx.context)


class DeepSearchWiringAndSlashTests(unittest.IsolatedAsyncioTestCase):
    async def test_generate_response_uses_deep_search_for_complex_questions(self):
        character = {"id": 2, "name": "플레타", "description": "", "personality": "", "speech": "", "world": "", "avatar": None}
        fake_deep = deep_search.DeepSearchResult(
            context="[검색 검토 요약] 2단계 검색 검토 · 핵심 항목 확인됨\n\n[1] RTX 5080\n내용: 999달러",
            sources=[("RTX 5080", "https://example.org/5080"), ("RX 9070 XT", "https://example.org/9070")],
            engines=["Tavily", "Google News"],
            items=[],
            queries_run=["RTX 5080 가격", "RX 9070 XT 가격"],
            review_summary="2단계 검색 검토 · 질의 2건 · 출처 2건 · 핵심 항목 확인됨",
            pages_read=[],
            passes=2,
        )
        with patch.object(ai_service.db, "get_selected_character", return_value=character), \
             patch.object(ai_service.db, "add_conversation"), \
             patch.object(ai_service, "remember_message"), \
             patch.object(ai_service, "_summarize_conversation"), \
             patch.object(ai_service, "deep_search", return_value=fake_deep) as mock_deep, \
             patch.object(prompt_builder.db, "get_conversation", return_value=[]), \
             patch.object(prompt_builder.db, "get_summary", return_value=""), \
             patch.object(prompt_builder, "get_memories", return_value=[]), \
             patch.object(prompt_builder.AffectionService, "get", return_value=30), \
             patch.object(prompt_builder.AffectionService, "get_level", return_value="🙂 인지함"), \
             patch.object(prompt_builder.MoodService, "get", return_value={"mood": "평온", "intensity": 50, "label": "🌿 평온", "guidance": "차분함"}), \
             patch.object(ai_service, "_request_generation", return_value="RTX 5080은 999달러야 [1]") as mock_gen, \
             patch.object(ai_service.AffectionService, "check_cooldown", return_value=False), \
             patch.object(ai_service.AffectionService, "apply_delta", return_value={"level_changed": False}), \
             patch.object(ai_service.MoodService, "update_from_interaction", return_value={"mood": "평온", "label": "🌿 평온", "mood_changed": False}):
            text, _ = await ai_service.generate_response(17, None, "RTX 5080 vs RX 9070 XT 가격 비교해서 검토해줘")

        mock_deep.assert_called_once()
        sent_messages = mock_gen.call_args.args[0]
        self.assertIn("검색 검토 요약", sent_messages[0]["content"])
        self.assertIn("[검색 검토 요약]", sent_messages[-1]["content"])
        self.assertIn("https://example.org/5080", text)

    async def test_slash_search_deep_mode_shows_review_field(self):
        cog = Utility(SimpleNamespace())
        fake_deep = deep_search.DeepSearchResult(
            context="[검색 검토 요약] 2단계 검색 검토\n\n[1] 비교 자료\n내용: 상세 비교 내용",
            sources=[("비교 자료", "https://example.org/compare")],
            engines=["Google News", "Wikipedia(ko)"],
            items=[{
                "title": "비교 자료",
                "url": "https://example.org/compare",
                "snippet": "상세 비교 내용입니다.",
                "published_at": "2026-12-25",
                "engine": "Google News",
            }],
            queries_run=["주제 A 비교", "주제 B 비교"],
            review_summary="2단계 검색 검토 · 질의 2건 · 출처 1건 · 핵심 항목 확인됨",
            pages_read=[],
            passes=2,
        )
        ix = SimpleNamespace(
            user=SimpleNamespace(display_name="테스터"),
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch("services.deep_search.deep_search", return_value=fake_deep), \
             patch("cogs.utility._request_generation", return_value="비교 요약 답변입니다 [1]"):
            await Utility.search_command.callback(cog, ix, query="주제 A vs 주제 B 비교", mode="deep", ai_summary=True)

        embed = ix.followup.send.await_args.kwargs["embed"]
        self.assertIn("심층 검토 검색", embed.title)
        self.assertEqual(embed.description, "비교 요약 답변입니다 [1]")
        self.assertTrue(any("검토 결과" in f.name for f in embed.fields))
        self.assertIn("딥서치 2단계", embed.footer.text)


if __name__ == "__main__":
    unittest.main()
