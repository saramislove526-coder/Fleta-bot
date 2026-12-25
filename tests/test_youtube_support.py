import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from cogs.events import Events
from services import ai_service, prompt_builder, web_search, youtube_service


class YouTubeExtractionAndParsingTests(unittest.TestCase):
    def setUp(self):
        youtube_service._CACHE.clear()

    def tearDown(self):
        youtube_service._CACHE.clear()

    def test_extracts_all_youtube_url_formats(self):
        text = (
            "봐봐 https://youtu.be/dQw4w9WgXcQ?t=10 그리고 "
            "https://m.youtube.com/watch?v=abcdefghijk&feature=share "
            "그리고 https://www.youtube.com/shorts/1234567890a!"
        )
        urls = youtube_service.extract_youtube_urls(text, limit=5)
        self.assertEqual(
            urls,
            [
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "https://www.youtube.com/watch?v=abcdefghijk",
                "https://www.youtube.com/shorts/1234567890a",
            ],
        )

    def test_ignores_invalid_or_non_youtube_urls(self):
        self.assertEqual(
            youtube_service.extract_youtube_urls("https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg https://evil.example/watch?v=dQw4w9WgXcQ"),
            [],
        )

    def test_parses_timedtext_format3_srv1_json3_and_blocks_doctype(self):
        fmt3 = '<?xml version="1.0"?><timedtext format="3"><body><p t="65000" d="1000">안녕 &amp; 반가워</p></body></timedtext>'
        self.assertEqual(youtube_service._parse_caption_body(fmt3), "[01:05] 안녕 & 반가워")

        srv1 = '<transcript><text start="12.4" dur="2">테스트 자막</text></transcript>'
        self.assertEqual(youtube_service._parse_caption_body(srv1), "[00:12] 테스트 자막")

        json3 = '{"events": [{"tStartMs": 5000, "segs": [{"utf8": "제이슨 자막"}]}]}'
        self.assertEqual(youtube_service._parse_caption_body(json3), "[00:05] 제이슨 자막")

        xxe = '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><timedtext/>'
        self.assertEqual(youtube_service._parse_caption_body(xxe), "")

    def test_fetch_youtube_video_innertube_and_cache(self):
        watch_resp = MagicMock(
            is_success=True,
            text='<script>ytcfg.set({"INNERTUBE_API_KEY":"TESTKEY"});</script>',
        )
        innertube_resp = MagicMock(is_success=True)
        innertube_resp.json.return_value = {
            "playabilityStatus": {"status": "OK"},
            "videoDetails": {
                "title": "테스트 영상 제목",
                "author": "테스트 채널",
                "lengthSeconds": "125",
                "shortDescription": "영상 설명입니다.",
            },
            "captions": {
                "playerCaptionsTracklistRenderer": {
                    "captionTracks": [
                        {"languageCode": "en", "kind": "asr", "baseUrl": "https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ&lang=en"},
                        {"languageCode": "ko", "baseUrl": "https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ&lang=ko"},
                    ]
                }
            },
        }
        cap_resp = MagicMock(
            is_success=True,
            text='<timedtext format="3"><body><p t="5000">한국어 자막 본문</p></body></timedtext>',
        )
        mock_client = MagicMock()
        mock_client.get.side_effect = [watch_resp, cap_resp]
        mock_client.post.return_value = innertube_resp
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_client

        with patch.object(youtube_service.httpx, "Client", return_value=mock_cm):
            first = youtube_service.fetch_youtube_video("https://youtu.be/dQw4w9WgXcQ")
            second = youtube_service.fetch_youtube_video("https://www.youtube.com/watch?v=dQw4w9WgXcQ")

        self.assertEqual(first, second)
        self.assertEqual(mock_client.post.call_count, 1)
        self.assertEqual(first.title, "테스트 영상 제목")
        self.assertEqual(first.transcript_language, "ko")
        self.assertIn("[00:05] 한국어 자막 본문", first.transcript)

    def test_video_without_captions_attaches_thumbnail_for_vision(self):
        info = youtube_service.YouTubeVideoInfo(
            video_id="dQw4w9WgXcQ",
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            title="자막 없는 뮤비",
            author="아티스트",
            duration_seconds=180,
            description="뮤직비디오",
            transcript="",
            transcript_language="",
            thumbnail_url="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
        )
        with patch.object(youtube_service, "fetch_youtube_video", return_value=info):
            ctx, imgs = youtube_service.fetch_youtube_contexts(["https://youtu.be/dQw4w9WgXcQ"])
        self.assertIn("자막 없는 뮤비", ctx)
        self.assertEqual(imgs, ["https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"])

    def test_watch_fallback_preserved_when_innertube_login_required(self):
        watch_payload = (
            '{"playabilityStatus":{"status":"OK"},'
            '"videoDetails":{"title":"파이썬 강의","author":"개발자","lengthSeconds":"756","shortDescription":"상세 설명입니다."}}'
        )
        watch_resp = MagicMock(
            is_success=True,
            text=f'<script>ytcfg.set({{"INNERTUBE_API_KEY":"KEY"}});var ytInitialPlayerResponse = {watch_payload};</script>',
        )
        innertube_resp = MagicMock(is_success=True)
        innertube_resp.json.return_value = {"playabilityStatus": {"status": "LOGIN_REQUIRED", "reason": "Sign in"}}
        mock_client = MagicMock()
        mock_client.get.return_value = watch_resp
        mock_client.post.return_value = innertube_resp
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_client

        with patch.object(youtube_service.httpx, "Client", return_value=mock_cm):
            info = youtube_service.fetch_youtube_video("https://www.youtube.com/watch?v=uYjY632zt1s")

        self.assertEqual(info.title, "파이썬 강의")
        self.assertEqual(info.duration_seconds, 756)
        self.assertEqual(info.description, "상세 설명입니다.")
        self.assertEqual(info.unavailable_reason, "")


class YouTubeDiscordAndAIWiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_with_mention_to_uncached_youtube_message_passes_youtube_urls(self):
        bot_user = SimpleNamespace(id=999)
        cog = Events(SimpleNamespace(user=bot_user))

        referenced_msg = SimpleNamespace(
            author=SimpleNamespace(id=777, display_name="친구"),
            content="이거 봐봐 완전 웃김 " + ("ㅋ" * 160) + " https://youtu.be/dQw4w9WgXcQ",
            embeds=[],
        )
        channel = SimpleNamespace(
            id=222,
            fetch_message=AsyncMock(return_value=referenced_msg),
            typing=MagicMock(return_value=AsyncMock()),
        )
        message = SimpleNamespace(
            author=SimpleNamespace(bot=False, id=111),
            content="<@999> 이거 무슨 내용이야?",
            attachments=[],
            stickers=[],
            guild=SimpleNamespace(id=1234),
            channel=channel,
            mentions=[bot_user],
            reference=SimpleNamespace(message_id=5555, resolved=None),
            reply=AsyncMock(),
        )

        with patch("cogs.events.db") as mock_db, \
             patch("cogs.events.generate_response", new_callable=AsyncMock, return_value=("영상 봤어!", None)) as mock_gen, \
             patch("cogs.events.extract_gif_query", return_value=None), \
             patch.object(cog, "_send_chat_log", new_callable=AsyncMock):
            mock_db.get_chat_trigger_enabled.return_value = True
            await cog.on_message(message)

        channel.fetch_message.assert_awaited_once_with(5555)
        mock_gen.assert_awaited_once()
        self.assertEqual(
            mock_gen.await_args.kwargs.get("youtube_urls"),
            ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"],
        )
        self.assertIn("https://youtu.be/dQw4w9WgXcQ", mock_gen.await_args.args[2])

    async def test_trigger_word_reply_to_embed_youtube_link(self):
        bot_user = SimpleNamespace(id=999)
        cog = Events(SimpleNamespace(user=bot_user))

        referenced_msg = SimpleNamespace(
            author=SimpleNamespace(id=888, display_name="공유봇"),
            content="",
            embeds=[SimpleNamespace(url="https://www.youtube.com/shorts/1234567890a", title="쇼츠", description="")],
        )
        channel = SimpleNamespace(
            id=222,
            fetch_message=AsyncMock(return_value=referenced_msg),
            typing=MagicMock(return_value=AsyncMock()),
        )
        message = SimpleNamespace(
            author=SimpleNamespace(bot=False, id=111),
            content="플레타",
            attachments=[],
            stickers=[],
            guild=SimpleNamespace(id=1234),
            channel=channel,
            mentions=[],
            reference=SimpleNamespace(message_id=7777, resolved=referenced_msg),
            reply=AsyncMock(),
        )

        with patch("cogs.events.db") as mock_db, \
             patch("cogs.events.generate_response", new_callable=AsyncMock, return_value=("쇼츠 잘 봤어!", None)) as mock_gen, \
             patch("cogs.events.extract_gif_query", return_value=None), \
             patch.object(cog, "_send_chat_log", new_callable=AsyncMock):
            mock_db.get_chat_trigger_enabled.return_value = True
            await cog.on_message(message)

        self.assertEqual(
            mock_gen.await_args.kwargs.get("youtube_urls"),
            ["https://www.youtube.com/shorts/1234567890a"],
        )

    async def test_generate_response_injects_youtube_and_skips_unneeded_search(self):
        character = {"id": 2, "name": "플레타", "description": "", "personality": "", "speech": "", "world": "", "avatar": None}
        stored = []
        yt_context = "[유튜브 영상 정보]\n제목: 파이썬 강좌\n자막/음성 내용 (ko):\n[00:10] 핵심 설명"

        with patch.object(ai_service.db, "get_selected_character", return_value=character), \
             patch.object(ai_service.db, "add_conversation", side_effect=lambda *a: stored.append(a)), \
             patch.object(ai_service, "remember_message"), \
             patch.object(ai_service, "_summarize_conversation"), \
             patch.object(ai_service, "fetch_youtube_contexts", return_value=(yt_context, [])) as mock_yt, \
             patch.object(ai_service, "search_web") as mock_search, \
             patch.object(prompt_builder.db, "get_conversation", return_value=[]), \
             patch.object(prompt_builder.db, "get_summary", return_value=""), \
             patch.object(prompt_builder, "get_memories", return_value=[]), \
             patch.object(prompt_builder.AffectionService, "get", return_value=30), \
             patch.object(prompt_builder.AffectionService, "get_level", return_value="🙂 인지함"), \
             patch.object(prompt_builder.MoodService, "get", return_value={"mood": "평온", "intensity": 50, "label": "🌿 평온", "guidance": "차분함"}), \
             patch.object(ai_service, "_request_generation", return_value="파이썬 핵심 설명이 담겨 있네!") as mock_gen, \
             patch.object(ai_service.AffectionService, "check_cooldown", return_value=False), \
             patch.object(ai_service.AffectionService, "apply_delta", return_value={"level_changed": False}), \
             patch.object(ai_service.MoodService, "update_from_interaction", return_value={"mood": "평온", "label": "🌿 평온", "mood_changed": False}):
            text, _ = await ai_service.generate_response(
                17,
                None,
                "이 영상 무슨 내용이야?",
                youtube_urls=["https://www.youtube.com/watch?v=dQw4w9WgXcQ"],
            )

        mock_yt.assert_called_once()
        mock_search.assert_not_called()
        sent_messages = mock_gen.call_args.args[0]
        self.assertIn("[YouTube Video Context]", sent_messages[0]["content"])
        self.assertIn("파이썬 강좌", sent_messages[-1]["content"])
        self.assertIn("[참조 유튜브: https://www.youtube.com/watch?v=dQw4w9WgXcQ]", stored[0][3])
        self.assertEqual(text, "파이썬 핵심 설명이 담겨 있네!")

    def test_prepare_search_query_strips_urls(self):
        self.assertEqual(
            web_search.prepare_search_query("플레타 이거 최신 뉴스 검색해줘 https://youtu.be/dQw4w9WgXcQ"),
            "이거 최신 뉴스 검색해줘",
        )


if __name__ == "__main__":
    unittest.main()
