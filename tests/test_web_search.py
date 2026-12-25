import asyncio
import os
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from cogs.events import Events
from cogs.utility import Utility
from services import ai_service, prompt_builder, web_search
from services.grounding import find_unsupported_claims


class SearchRoutingTests(unittest.TestCase):
    def test_verifiable_facts_trigger_search(self):
        for question in (
            "이완용은 누구야?",
            "세종대왕은 몇 년에 태어났어?",
            "이완용의 작위와 출생지 알려줘",
            "오늘 환율 알려줘",
            "메모리의 원리가 뭐야?",
            "안녕, 이완용 검색해줘",
            "내일 비 와?",
            "서울 날씨 어때?",
            "100달러 환율 얼마야?",
            "우리나라 인구 몇 명이야?",
        ):
            with self.subTest(question=question):
                self.assertTrue(web_search.needs_search(question))

    def test_personal_chat_stays_local(self):
        for question in (
            "안녕 ㅋㅋ",
            "플레타야 뭐해?",
            "나는 오늘 기분이 좋아",
            "내가 아까 뭐라고 했어?",
            "사랑해",
            "엔비디아 그래픽카드 좋아",
        ):
            with self.subTest(question=question):
                self.assertFalse(web_search.needs_search(question))
        self.assertFalse(web_search._FX_PATTERN.search("엔비디아 그래픽카드"))

    def test_search_query_cleanup_and_contextualization(self):
        self.assertEqual(
            web_search.prepare_search_query("플레타야, 이완용은 누구야? <@12345>"),
            "이완용은 누구야?",
        )
        # 답장 메시지에 "이거 검색해줘"로 부르면 원문 내용을 검색어로 복원
        reply_prompt = "[답장한 메시지 - 철수]: 아이폰 16 프로 무게 https://example.com\n이거 검색해줘"
        self.assertEqual(web_search.contextualize_search_query(reply_prompt), "아이폰 16 프로 무게")

        # 직전 대화 후속 질문 결합
        history = [{"role": "user", "content": "손흥민 최근 골 소식 알려줘"}]
        followup = web_search.contextualize_search_query("그 사람 다음 경기 언제야?", history)
        self.assertIn("손흥민", followup)
        self.assertIn("다음 경기", followup)

        # 독립 질문은 그대로 유지
        self.assertEqual(
            web_search.contextualize_search_query("엔비디아 CEO 누구야?", history),
            "엔비디아 CEO 누구야?",
        )


class WebSearchTests(unittest.TestCase):
    def setUp(self):
        web_search._CACHE.clear()
        web_search._PAGE_CACHE.clear()

    def tearDown(self):
        web_search._CACHE.clear()
        web_search._PAGE_CACHE.clear()

    def test_relevance_and_domains_and_cache(self):
        response = MagicMock(status_code=200)
        response.json.return_value = {
            "results": [
                {"url": "http://127.0.0.1/private", "title": "secret", "content": "private"},
                {"url": "https://someblog.example/post", "title": "blog", "content": "unverified", "score": 0.9},
                {"url": "https://encyclopedia.go.kr/article", "title": "official", "content": "source text", "score": 0.8},
                {"url": "https://encyclopedia.go.kr/article", "title": "duplicate", "content": "duplicate"},
            ],
        }
        with patch.dict(os.environ, {"TAVILY_API_KEY": "test"}, clear=True):
            with patch.object(web_search.httpx, "post", return_value=response) as request:
                first = web_search.search_web("이완용은 누구야?")
                second = web_search.search_web("이완용은 누구야?")
        self.assertEqual(first, second)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(len(first[1]), 2)
        self.assertEqual(first[1][0][0], "official")
        self.assertNotIn("127.0.0.1", first[0])

    def test_tavily_key_rotation_and_news_topic(self):
        rate_limited = MagicMock(status_code=429)
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {
            "results": [
                {
                    "url": "https://news.example.com/1",
                    "title": "속보 기사",
                    "content": "최신 경기 결과입니다.",
                    "score": 0.85,
                    "published_date": "2026-12-25",
                },
                {
                    "url": "https://news.example.com/2",
                    "title": "추가 보도",
                    "content": "후속 분석 내용입니다.",
                    "score": 0.80,
                },
            ]
        }
        with patch.dict(os.environ, {"TAVILY_API_KEY": "k1,k2"}, clear=True):
            with patch.object(web_search.httpx, "post", side_effect=[rate_limited, ok_resp]) as post_mock:
                bundle = web_search.search_web_details("오늘 손흥민 경기 결과 뉴스")
        self.assertIsNotNone(bundle)
        self.assertEqual(post_mock.call_count, 2)
        sent_json = post_mock.call_args_list[1].kwargs["json"]
        self.assertEqual(sent_json["topic"], "news")
        self.assertIn("2026-12-25", bundle.context)

    def test_free_fallback_works_without_tavily_key(self):
        wiki_resp = MagicMock(is_success=True)
        wiki_resp.json.return_value = {
            "query": {
                "pages": {
                    "10": {
                        "index": 1,
                        "title": "광합성",
                        "fullurl": "https://ko.wikipedia.org/wiki/%EA%B4%91%ED%95%A9%EC%84%B1",
                        "extract": "광합성은 식물이 빛에너지를 이용해 양분을 합성하는 과정이다.",
                    }
                }
            }
        }
        gnews_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            b"<item><title>\xea\xb4\x91\xed\x95\xa9\xec\x84\xb1 \xec\x97\xb0\xea\xb5\xac</title>"
            b"<link>https://news.example.com/photo</link><source>ScienceDaily</source>"
            b"<pubDate>Fri, 25 Dec 2026 01:00:00 GMT</pubDate><description>\xec\x83\x88 \xec\x97\xb0\xea\xb5\xac \xea\xb2\xb0\xea\xb3\xbc</description></item>"
            b"</channel></rss>"
        )
        gnews_resp = MagicMock(is_success=True, content=gnews_xml)

        with patch.dict(os.environ, {}, clear=True):
            with patch.object(web_search.httpx, "get", side_effect=[wiki_resp, gnews_resp]):
                bundle = web_search.search_web_details("광합성 원리 알려줘")

        self.assertIsNotNone(bundle)
        self.assertIn("광합성", bundle.context)
        self.assertIn("ko.wikipedia.org", bundle.context)
        self.assertIn("Wikipedia(ko)", bundle.engines)

    def test_weather_and_fx_free_engines(self):
        weather_resp = MagicMock(is_success=True)
        weather_resp.json.return_value = {
            "current": {
                "temperature_2m": -3.5,
                "apparent_temperature": -7.2,
                "relative_humidity_2m": 45,
                "precipitation": 0.0,
                "weather_code": 0,
                "wind_speed_10m": 12.0,
            },
            "daily": {
                "time": ["2026-12-25", "2026-12-26"],
                "weather_code": [0, 3],
                "temperature_2m_min": [-8.0, -5.0],
                "temperature_2m_max": [1.0, 3.0],
                "precipitation_probability_max": [0, 20],
            },
        }
        fx_resp = MagicMock(is_success=True)
        fx_resp.json.return_value = {
            "time_last_update_utc": "Fri, 25 Dec 2026 00:00:00 +0000",
            "rates": {"KRW": 1400.0, "USD": 1.0, "JPY": 150.0, "EUR": 0.9, "CNY": 7.0, "GBP": 0.8},
        }

        with patch.dict(os.environ, {}, clear=True):
            with patch.object(web_search.httpx, "get", return_value=weather_resp):
                w_bundle = web_search.search_web_details("서울 날씨 어때?")
            self.assertIsNotNone(w_bundle)
            self.assertIn("-3.5°C", w_bundle.context)
            self.assertEqual(w_bundle.engines, ["Open-Meteo"])

            with patch.object(web_search.httpx, "get", return_value=fx_resp):
                fx_bundle = web_search.search_web_details("100달러 환율 얼마야?")
            self.assertIsNotNone(fx_bundle)
            self.assertIn("140,000원", fx_bundle.context)
            self.assertEqual(fx_bundle.engines, ["ExchangeRate"])

    def test_search_failure_does_not_invent_sources(self):
        with patch.dict(os.environ, {"TAVILY_API_KEY": "test"}, clear=True):
            with patch.object(web_search.httpx, "post", side_effect=web_search.httpx.TimeoutException("timeout")), \
                 patch.object(web_search.httpx, "get", side_effect=web_search.httpx.TimeoutException("timeout")):
                self.assertIsNone(web_search.search_web("이완용은 누구야?"))

    def test_missing_api_key_is_safe(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(web_search.httpx, "get", side_effect=web_search.httpx.ConnectError("offline")):
                self.assertIsNone(web_search.search_web("이완용은 누구야?"))


class WebpageReaderAndGroundingTests(unittest.TestCase):
    def setUp(self):
        web_search._PAGE_CACHE.clear()

    def tearDown(self):
        web_search._PAGE_CACHE.clear()

    def test_extracts_non_media_public_webpage_urls_only(self):
        text = (
            "기사 https://news.example.com/world/123 보세요. "
            "유튜브 https://youtu.be/dQw4w9WgXcQ 이미지 https://cdn.example.com/a.png "
            "로컬 http://127.0.0.1:8000/admin"
        )
        self.assertEqual(web_search.extract_webpage_urls(text), ["https://news.example.com/world/123"])

    def test_details_blocks_numeric_ip_and_rebinding(self):
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
        with patch.object(web_search.socket, "getaddrinfo", return_value=private):
            numeric = web_search.fetch_webpage_details(["http://2130706433/"])[0]
            rebind = web_search.fetch_webpage_details(["https://rebind.example.com/"])[0]
        self.assertEqual(numeric["error"], "private_network")
        self.assertEqual(rebind["error"], "private_network")

    def test_blocks_private_dns_and_parses_public_html(self):
        with patch.object(
            web_search.socket,
            "getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))],
        ):
            self.assertIsNone(web_search._is_safe_public_host("https://rebind.example.com/secret"))

        class _Resp:
            def __init__(self):
                self.status_code = 200
                self.is_success = True
                self.is_redirect = False
                self.headers = {"content-type": "text/html; charset=utf-8"}
                self.encoding = "utf-8"

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def iter_bytes(self):
                yield html_page

        class _Client:
            def stream(self, method, url, **kwargs):
                return _Resp()

        html_page = (
            "<html><head><title>새 기사 제목</title>"
            '<meta name="description" content="핵심 요약입니다.">'
            '<meta property="article:published_time" content="2026-12-25T09:00:00+09:00">'
            "</head><body><nav>메뉴 무시</nav><script>alert(1)</script>"
            "<article><p>본문 첫 번째 문단 내용이 여기에 충분히 길게 들어갑니다.</p></article>"
            "</body></html>"
        ).encode("utf-8")
        with patch.object(
            web_search.socket,
            "getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))],
        ), patch.object(web_search, "_get_http_client", lambda: _Client()):
            ctx, sources = web_search.fetch_webpage_contexts(["https://example.org/news"])
        self.assertIsNotNone(ctx)
        self.assertIn("새 기사 제목", ctx)
        self.assertIn("본문 첫 번째 문단", ctx)
        self.assertNotIn("메뉴 무시", ctx)
        self.assertNotIn("alert(1)", ctx)
        self.assertEqual(sources, [("새 기사 제목", "https://example.org/news")])

    def test_grounding_checks_weather_and_currency_units(self):
        self.assertEqual(find_unsupported_claims("현재 서울은 25°C이고 100엔은 950원이야", "현재 25°C, 100엔 = 950원"), [])
        self.assertEqual(find_unsupported_claims("현재 서울은 30°C야", "현재 25°C"), ["30°C"])


class SearchWiringAndCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_with_webpage_url_passes_webpage_urls_and_renders(self):
        bot_user = SimpleNamespace(id=999)
        cog = Events(SimpleNamespace(user=bot_user))

        referenced_msg = SimpleNamespace(
            author=SimpleNamespace(id=777, display_name="친구"),
            content="흥미로운 기사 https://example.org/tech-post",
            embeds=[],
        )
        channel = SimpleNamespace(
            id=222,
            fetch_message=AsyncMock(return_value=referenced_msg),
            typing=MagicMock(return_value=AsyncMock()),
        )
        message = SimpleNamespace(
            author=SimpleNamespace(bot=False, id=111),
            content="<@999> 이거 요약해줘",
            attachments=[],
            stickers=[],
            guild=SimpleNamespace(id=1234),
            channel=channel,
            mentions=[bot_user],
            reference=SimpleNamespace(message_id=5555, resolved=None),
            reply=AsyncMock(),
        )

        with patch("cogs.events.db") as mock_db, \
             patch("cogs.events.generate_response", new_callable=AsyncMock, return_value=("요약했어!", None)) as mock_gen, \
             patch("cogs.events.extract_gif_query", return_value=None), \
             patch.object(cog, "_send_chat_log", new_callable=AsyncMock):
            mock_db.get_chat_trigger_enabled.return_value = True
            await cog.on_message(message)

        self.assertEqual(mock_gen.await_args.kwargs.get("webpage_urls"), ["https://example.org/tech-post"])

    async def test_generate_response_reads_webpage_and_keeps_long_links(self):
        character = {"id": 2, "name": "플레타", "description": "", "personality": "", "speech": "", "world": "", "avatar": None}
        long_url = "https://news.example.com/article/" + ("a" * 310)
        stored = []
        with patch.object(ai_service.db, "get_selected_character", return_value=character), \
             patch.object(ai_service.db, "add_conversation", side_effect=lambda *a: stored.append(a)), \
             patch.object(ai_service, "remember_message"), \
             patch.object(ai_service, "_summarize_conversation"), \
             patch.object(ai_service, "fetch_webpage_contexts", return_value=("[링크 1] 기술 기사\n본문", [("기술 기사", long_url)])), \
             patch.object(ai_service, "search_web") as mock_search, \
             patch.object(prompt_builder.db, "get_conversation", return_value=[]), \
             patch.object(prompt_builder.db, "get_summary", return_value=""), \
             patch.object(prompt_builder, "get_memories", return_value=[]), \
             patch.object(prompt_builder.AffectionService, "get", return_value=30), \
             patch.object(prompt_builder.AffectionService, "get_level", return_value="🙂 인지함"), \
             patch.object(prompt_builder.MoodService, "get", return_value={"mood": "평온", "intensity": 50, "label": "🌿 평온", "guidance": "차분함"}), \
             patch.object(ai_service, "_request_generation", return_value="기사의 핵심은 AI 속도 개선이야!"), \
             patch.object(ai_service.AffectionService, "check_cooldown", return_value=False), \
             patch.object(ai_service.AffectionService, "apply_delta", return_value={"level_changed": False}), \
             patch.object(ai_service.MoodService, "update_from_interaction", return_value={"mood": "평온", "label": "🌿 평온", "mood_changed": False}):
            text, _ = await ai_service.generate_response(
                17, None, "이 글 요약해줘", webpage_urls=[long_url]
            )

        mock_search.assert_not_called()
        self.assertIn(long_url, text)
        self.assertIn(f"[참조 링크: {long_url}]", stored[0][3])

    async def test_slash_search_command_works_with_and_without_ai_key(self):
        cog = Utility(SimpleNamespace())
        bundle = web_search.SearchBundle(
            context="[1] 서울 날씨\n출처: https://open-meteo.com\n내용: 현재 맑음 2°C",
            sources=[("서울 날씨", "https://open-meteo.com")],
            engines=["Open-Meteo"],
            items=[{
                "title": "서울 날씨",
                "url": "https://open-meteo.com",
                "snippet": "현재 맑음 2°C",
                "published_at": "2026-12-25",
                "engine": "Open-Meteo",
            }],
        )
        ix = SimpleNamespace(
            user=SimpleNamespace(display_name="테스터"),
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch("services.web_search.search_web_details", return_value=bundle), \
             patch("cogs.utility._request_generation", side_effect=RuntimeError("no ai key")):
            await Utility.search_command.callback(cog, ix, query="서울 날씨", ai_summary=True)

        sent_embed = ix.followup.send.await_args.kwargs["embed"]
        self.assertIn("서울 날씨", sent_embed.title)
        self.assertIn("Open-Meteo", sent_embed.footer.text)
        self.assertEqual(len(sent_embed.fields), 1)


if __name__ == "__main__":
    unittest.main()
