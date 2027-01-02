import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import bot as bot_module
from cogs.events import Events
from database import database as db_mod
from services import intents as intents_svc


def _make_voice_channel(
    channel_id: int = 555,
    name: str = "잠수통방",
    *,
    members: list | None = None,
    user_limit: int = 0,
    can_view: bool = True,
    can_connect: bool = True,
    can_move_members: bool = False,
    guild=None,
):
    perms = SimpleNamespace(
        view_channel=can_view,
        connect=can_connect,
        move_members=can_move_members,
        administrator=False,
    )
    ch = MagicMock(spec=discord.VoiceChannel)
    ch.id = channel_id
    ch.name = name
    ch.mention = f"<#{channel_id}>"
    ch.user_limit = user_limit
    ch.members = list(members or [])
    ch.guild = guild
    ch.permissions_for = MagicMock(return_value=perms)
    ch.connect = AsyncMock()
    return ch


def _make_voice_client(channel, *, connected: bool = True):
    vc = MagicMock(spec=discord.VoiceClient)
    vc.channel = channel
    vc.is_connected = MagicMock(return_value=connected)
    vc.move_to = AsyncMock()
    vc.disconnect = AsyncMock()
    return vc


def _make_guild(guild_id: int = 100, bot_id: int = 999, voice_client=None, channels: dict | None = None):
    me = SimpleNamespace(id=bot_id, bot=True)
    ch_map = dict(channels or {})
    guild = SimpleNamespace(
        id=guild_id,
        name="테스트 서버",
        me=me,
        voice_client=voice_client,
        voice_channels=[c for c in ch_map.values() if isinstance(c, discord.VoiceChannel)],
        stage_channels=[],
        get_channel=MagicMock(side_effect=lambda cid: ch_map.get(cid)),
        change_voice_state = AsyncMock(),
    )
    return guild


class VoiceAfkDatabaseTests(unittest.TestCase):
    def test_voice_afk_config_persists_lists_and_clears_safely(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch.object(db_mod, "DATABASE_PATH", Path(tmp) / "voice.db"):
                first = db_mod.Database()
                first.set_setting("chat_trigger_enabled:10", "0")
                first.set_setting("voice_afk:999", "{broken-json")
                first.set_voice_afk_config(
                    10,
                    {
                        "channel_id": 555,
                        "auto_leave_empty": True,
                        "self_mute": True,
                        "self_deaf": True,
                        "requested_by": 42,
                    },
                )
                first.set_voice_afk_config(
                    20,
                    {
                        "channel_id": 777,
                        "auto_leave_empty": False,
                        "self_mute": True,
                        "self_deaf": True,
                        "requested_by": 84,
                    },
                )
                first.conn.close()

                second = db_mod.Database()
                cfg10 = second.get_voice_afk_config(10)
                self.assertIsNotNone(cfg10)
                self.assertEqual(cfg10["channel_id"], 555)
                self.assertTrue(cfg10["auto_leave_empty"])
                self.assertEqual(cfg10["requested_by"], 42)
                self.assertIsNone(second.get_voice_afk_config(30))
                self.assertIsNone(second.get_voice_afk_config(999))

                all_cfgs = dict(second.list_voice_afk_configs())
                self.assertEqual(set(all_cfgs.keys()), {10, 20})
                self.assertEqual(all_cfgs[20]["channel_id"], 777)

                second.clear_voice_afk_config(10)
                self.assertIsNone(second.get_voice_afk_config(10))
                self.assertIsNotNone(second.get_voice_afk_config(20))
                second.conn.close()


class VoiceAfkIntentTests(unittest.TestCase):
    def test_detects_join_leave_status_and_ignores_non_commands(self):
        join_cases = [
            "통방 잠수타",
            "통방 잠수 타줘",
            "통방 들어와줘",
            "음성채널에 와서 잠수타줘",
            "보이스방 입장해",
            "자유통방 들어가줘",
        ]
        for text in join_cases:
            with self.subTest(join=text):
                res = intents_svc.detect_voice_afk_intent(text)
                self.assertIsNotNone(res)
                self.assertEqual(res["action"], "join")

        leave_cases = [
            "통방 나가",
            "통화방에서 나와줘",
            "음성채널 퇴장해",
            "통방 잠수 그만해",
            "보이스방 나가줘",
        ]
        for text in leave_cases:
            with self.subTest(leave=text):
                res = intents_svc.detect_voice_afk_intent(text)
                self.assertIsNotNone(res)
                self.assertEqual(res["action"], "leave")

        status_cases = [
            "통방 어디 있어?",
            "통방 잠수 상태 알려줘",
        ]
        for text in status_cases:
            with self.subTest(status=text):
                res = intents_svc.detect_voice_afk_intent(text)
                self.assertIsNotNone(res)
                self.assertEqual(res["action"], "status")

        ignored_cases = [
            "나 통방 잠수탈게",
            "내가 통방 먼저 나갈게",
            "잠깐 잠수 좀 탈게",
            "디코 통방 마이크 켜는 방법 알려줘",
            "음성채널이 뭐야?",
            "오늘 저녁 뭐 먹을까",
        ]
        for text in ignored_cases:
            with self.subTest(ignore=text):
                self.assertIsNone(intents_svc.detect_voice_afk_intent(text))


class VoiceCogCommandAndLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db_patch = patch.object(db_mod, "DATABASE_PATH", Path(self._tmp.name) / "cog_voice.db")
        self._db_patch.start()
        self.test_db = db_mod.Database()

    def tearDown(self):
        self.test_db.conn.close()
        self._db_patch.stop()
        self._tmp.cleanup()

    def _make_interaction(self, guild, user_id: int = 42, user_voice_channel=None):
        user = SimpleNamespace(
            id=user_id,
            voice=SimpleNamespace(channel=user_voice_channel) if user_voice_channel else None,
        )
        return SimpleNamespace(
            guild=guild,
            user=user,
            response=SimpleNamespace(
                defer=AsyncMock(),
                send_message=AsyncMock(),
                is_done=lambda: False,
            ),
            followup=SimpleNamespace(send=AsyncMock()),
        )

    async def test_join_uses_callers_voice_channel_and_persists_afk_state(self):
        from cogs.voice import Voice

        ch = _make_voice_channel(555, "수다방")
        guild = _make_guild(100, channels={555: ch})
        ch.guild = guild
        vc = _make_voice_client(ch, connected=True)

        async def _connect(**kwargs):
            guild.voice_client = vc
            return vc

        ch.connect.side_effect = _connect
        bot = SimpleNamespace(user=SimpleNamespace(id=999), guilds=[guild], voice_clients=[], wait_until_ready=AsyncMock())
        cog = Voice(bot)
        ix = self._make_interaction(guild, user_id=42, user_voice_channel=ch)

        with patch("cogs.voice.db", self.test_db):
            await Voice.afk.callback(cog, ix)

        ch.connect.assert_awaited_once_with(timeout=20.0, reconnect=True, self_deaf=True, self_mute=True)
        saved = self.test_db.get_voice_afk_config(100)
        self.assertIsNotNone(saved)
        self.assertEqual(saved["channel_id"], 555)
        self.assertFalse(saved["auto_leave_empty"])
        self.assertTrue(saved["self_deaf"])
        self.assertTrue(saved["self_mute"])
        self.assertIn("수다방", ix.followup.send.await_args.args[0])

    async def test_join_without_channel_or_user_voice_returns_guidance(self):
        from cogs.voice import Voice

        guild = _make_guild(100)
        bot = SimpleNamespace(user=SimpleNamespace(id=999), guilds=[guild], voice_clients=[], wait_until_ready=AsyncMock())
        cog = Voice(bot)
        ix = self._make_interaction(guild, user_id=42, user_voice_channel=None)

        with patch("cogs.voice.db", self.test_db):
            await Voice.afk.callback(cog, ix)

        self.assertIsNone(self.test_db.get_voice_afk_config(100))
        self.assertIn("음성 채널", ix.response.send_message.await_args.args[0])
        self.assertTrue(ix.response.send_message.await_args.kwargs["ephemeral"])

    async def test_join_checks_permissions_and_full_channel(self):
        from cogs.voice import Voice

        no_perm_ch = _make_voice_channel(555, "비공개방", can_connect=False)
        guild = _make_guild(100, channels={555: no_perm_ch})
        no_perm_ch.guild = guild
        bot = SimpleNamespace(user=SimpleNamespace(id=999), guilds=[guild], voice_clients=[], wait_until_ready=AsyncMock())
        cog = Voice(bot)
        ix = self._make_interaction(guild, user_voice_channel=no_perm_ch)

        with patch("cogs.voice.db", self.test_db):
            await Voice.afk.callback(cog, ix, channel=no_perm_ch)
        no_perm_ch.connect.assert_not_awaited()
        self.assertIsNone(self.test_db.get_voice_afk_config(100))
        self.assertIn("권한", ix.followup.send.await_args.args[0])

        full_ch = _make_voice_channel(556, "만원방", members=[SimpleNamespace(id=1), SimpleNamespace(id=2)], user_limit=2)
        guild.get_channel.side_effect = lambda cid: {556: full_ch}.get(cid)
        full_ch.guild = guild
        ix2 = self._make_interaction(guild, user_voice_channel=full_ch)
        with patch("cogs.voice.db", self.test_db):
            await Voice.afk.callback(cog, ix2, channel=full_ch)
        full_ch.connect.assert_not_awaited()
        self.assertIn("가득", ix2.followup.send.await_args.args[0])

    async def test_join_moves_existing_voice_client_instead_of_reconnecting(self):
        from cogs.voice import Voice

        ch1 = _make_voice_channel(111, "1번방")
        ch2 = _make_voice_channel(222, "2번방")
        vc = _make_voice_client(ch1, connected=True)
        guild = _make_guild(100, voice_client=vc, channels={111: ch1, 222: ch2})
        ch1.guild = guild
        ch2.guild = guild

        async def _move(target):
            vc.channel = target

        vc.move_to.side_effect = _move
        bot = SimpleNamespace(user=SimpleNamespace(id=999), guilds=[guild], voice_clients=[vc], wait_until_ready=AsyncMock())
        cog = Voice(bot)
        ix = self._make_interaction(guild, user_voice_channel=ch2)

        with patch("cogs.voice.db", self.test_db):
            await Voice.afk.callback(cog, ix, channel=ch2)

        vc.move_to.assert_awaited_once_with(ch2)
        ch2.connect.assert_not_awaited()
        guild.change_voice_state.assert_awaited_once_with(channel=ch2, self_mute=True, self_deaf=True)
        self.assertEqual(self.test_db.get_voice_afk_config(100)["channel_id"], 222)

    async def test_join_cleans_stale_voice_client_and_handles_missing_voice_deps(self):
        from cogs.voice import Voice

        ch = _make_voice_channel(555, "수다방")
        stale_vc = _make_voice_client(ch, connected=False)
        guild = _make_guild(100, voice_client=stale_vc, channels={555: ch})
        ch.guild = guild
        ch.connect.side_effect = RuntimeError("PyNaCl library needed in order to use voice")

        bot = SimpleNamespace(user=SimpleNamespace(id=999), guilds=[guild], voice_clients=[stale_vc], wait_until_ready=AsyncMock())
        cog = Voice(bot)
        ix = self._make_interaction(guild, user_voice_channel=ch)

        with patch("cogs.voice.db", self.test_db):
            await Voice.afk.callback(cog, ix, channel=ch)

        stale_vc.disconnect.assert_awaited_once_with(force=True)
        self.assertIsNone(self.test_db.get_voice_afk_config(100))
        self.assertIn("PyNaCl", ix.followup.send.await_args.args[0])

    async def test_leave_disconnects_and_clears_persistence(self):
        from cogs.voice import Voice

        ch = _make_voice_channel(555, "수다방")
        vc = _make_voice_client(ch, connected=True)
        guild = _make_guild(100, voice_client=vc, channels={555: ch})
        ch.guild = guild
        self.test_db.set_voice_afk_config(100, {"channel_id": 555, "auto_leave_empty": False, "self_mute": True, "self_deaf": True})

        bot = SimpleNamespace(user=SimpleNamespace(id=999), guilds=[guild], voice_clients=[vc], wait_until_ready=AsyncMock())
        cog = Voice(bot)
        ix = self._make_interaction(guild)

        with patch("cogs.voice.db", self.test_db):
            await Voice.leave.callback(cog, ix)

        vc.disconnect.assert_awaited_once_with(force=False)
        self.assertIsNone(self.test_db.get_voice_afk_config(100))
        self.assertIn("나왔", ix.followup.send.await_args.args[0])

    async def test_ready_restores_saved_channel_and_drops_deleted_channel(self):
        from cogs.voice import Voice

        ch = _make_voice_channel(555, "복구방")
        guild_ok = _make_guild(100, channels={555: ch})
        ch.guild = guild_ok
        vc = _make_voice_client(ch, connected=True)
        ch.connect.side_effect = AsyncMock(return_value=vc)

        guild_missing = _make_guild(200, channels={})

        self.test_db.set_voice_afk_config(100, {"channel_id": 555, "auto_leave_empty": False, "self_mute": True, "self_deaf": True})
        self.test_db.set_voice_afk_config(200, {"channel_id": 888, "auto_leave_empty": False, "self_mute": True, "self_deaf": True})

        bot = SimpleNamespace(
            user=SimpleNamespace(id=999),
            get_guild=MagicMock(side_effect=lambda gid: {100: guild_ok, 200: guild_missing}.get(gid)),
            voice_clients=[],
            wait_until_ready=AsyncMock(),
        )
        cog = Voice(bot)

        with patch("cogs.voice.db", self.test_db):
            await cog._restore_saved_afk_sessions()

        ch.connect.assert_awaited_once_with(timeout=20.0, reconnect=True, self_deaf=True, self_mute=True)
        self.assertIsNotNone(self.test_db.get_voice_afk_config(100))
        self.assertIsNone(self.test_db.get_voice_afk_config(200))

    async def test_mod_kick_clears_config_and_mod_move_updates_channel(self):
        from cogs.voice import Voice

        ch1 = _make_voice_channel(111, "1번방")
        ch2 = _make_voice_channel(222, "2번방")
        guild = _make_guild(100, channels={111: ch1, 222: ch2})
        ch1.guild = guild
        ch2.guild = guild
        bot_member = SimpleNamespace(id=999, bot=True, guild=guild)
        bot = SimpleNamespace(user=SimpleNamespace(id=999), voice_clients=[], wait_until_ready=AsyncMock())
        cog = Voice(bot)

        self.test_db.set_voice_afk_config(100, {"channel_id": 111, "auto_leave_empty": False, "self_mute": True, "self_deaf": True})

        with patch("cogs.voice.db", self.test_db):
            await cog.on_voice_state_update(
                bot_member,
                SimpleNamespace(channel=ch1),
                SimpleNamespace(channel=ch2),
            )
            self.assertEqual(self.test_db.get_voice_afk_config(100)["channel_id"], 222)

            await cog.on_voice_state_update(
                bot_member,
                SimpleNamespace(channel=ch2),
                SimpleNamespace(channel=None),
            )
            self.assertIsNone(self.test_db.get_voice_afk_config(100))

    async def test_empty_room_auto_leave_cancels_when_human_returns_and_fires_when_still_empty(self):
        from cogs.voice import Voice

        bot_member = SimpleNamespace(id=999, bot=True)
        human = SimpleNamespace(id=42, bot=False)
        ch = _make_voice_channel(555, "자동퇴장방", members=[bot_member])
        vc = _make_voice_client(ch, connected=True)
        guild = _make_guild(100, voice_client=vc, channels={555: ch})
        ch.guild = guild
        human.guild = guild
        self.test_db.set_voice_afk_config(100, {"channel_id": 555, "auto_leave_empty": True, "self_mute": True, "self_deaf": True})

        bot = SimpleNamespace(user=SimpleNamespace(id=999), voice_clients=[vc], wait_until_ready=AsyncMock())
        cog = Voice(bot)

        with patch("cogs.voice.db", self.test_db), patch("cogs.voice.VOICE_AFK_EMPTY_TIMEOUT_SECONDS", 0.05):
            # Human leaves -> timer starts
            await cog.on_voice_state_update(human, SimpleNamespace(channel=ch), SimpleNamespace(channel=None))
            self.assertIn(100, cog._empty_leave_tasks)

            # Human rejoins immediately -> timer cancels
            ch.members = [bot_member, human]
            await cog.on_voice_state_update(human, SimpleNamespace(channel=None), SimpleNamespace(channel=ch))
            self.assertNotIn(100, cog._empty_leave_tasks)
            vc.disconnect.assert_not_awaited()

            # Human leaves again -> timer expires -> disconnects & clears DB
            ch.members = [bot_member]
            await cog.on_voice_state_update(human, SimpleNamespace(channel=ch), SimpleNamespace(channel=None))
            await asyncio.sleep(0.12)
            vc.disconnect.assert_awaited_once_with(force=False)
            self.assertIsNone(self.test_db.get_voice_afk_config(100))

    async def test_cog_unload_disconnects_without_erasing_persisted_config(self):
        from cogs.voice import Voice

        ch = _make_voice_channel(555, "재시작유지방")
        vc = _make_voice_client(ch, connected=True)
        guild = _make_guild(100, voice_client=vc, channels={555: ch})
        vc.guild = guild
        self.test_db.set_voice_afk_config(100, {"channel_id": 555, "auto_leave_empty": False, "self_mute": True, "self_deaf": True})

        bot = SimpleNamespace(user=SimpleNamespace(id=999), voice_clients=[vc], wait_until_ready=AsyncMock())
        cog = Voice(bot)

        with patch("cogs.voice.db", self.test_db):
            await cog.cog_unload()

        vc.disconnect.assert_awaited_once_with(force=True)
        self.assertIsNotNone(self.test_db.get_voice_afk_config(100))

    async def test_status_command_reports_active_and_inactive_states(self):
        from cogs.voice import Voice

        ch = _make_voice_channel(555, "상태방", members=[SimpleNamespace(id=999, bot=True)])
        vc = _make_voice_client(ch, connected=True)
        guild = _make_guild(100, voice_client=vc, channels={555: ch})
        bot = SimpleNamespace(user=SimpleNamespace(id=999), voice_clients=[vc], wait_until_ready=AsyncMock())
        cog = Voice(bot)
        self.test_db.set_voice_afk_config(100, {"channel_id": 555, "auto_leave_empty": False, "self_mute": True, "self_deaf": True})

        ix = self._make_interaction(guild)
        with patch("cogs.voice.db", self.test_db):
            await Voice.status.callback(cog, ix)
        embed = ix.response.send_message.await_args.kwargs["embed"]
        self.assertIn("상태방", embed.description or str(embed.fields))

        guild.voice_client = None
        self.test_db.clear_voice_afk_config(100)
        ix2 = self._make_interaction(guild)
        with patch("cogs.voice.db", self.test_db):
            await Voice.status.callback(cog, ix2)
        embed2 = ix2.response.send_message.await_args.kwargs["embed"]
        self.assertIn("대기", embed2.title + " " + (embed2.description or ""))


class VoiceChatIntegrationAndBotConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_voice_command_runs_without_llm_and_ignores_self_afk_talk(self):
        bot_user = SimpleNamespace(id=999, display_name="플레타")
        voice_cog = SimpleNamespace(handle_chat_command=AsyncMock(return_value="🎧 **수다방**에서 조용히 잠수타고 있을게요!"))
        bot = SimpleNamespace(user=bot_user, get_cog=MagicMock(return_value=voice_cog))
        events_cog = Events(bot)

        msg = SimpleNamespace(
            author=SimpleNamespace(id=42, bot=False, display_name="유저"),
            content="플레타 통방 잠수타",
            attachments=[],
            stickers=[],
            mentions=[],
            reference=None,
            guild=SimpleNamespace(id=100),
            channel=SimpleNamespace(id=200),
            reply=AsyncMock(),
        )
        with (
            patch("cogs.events.db") as mock_db,
            patch("cogs.events.generate_response", new_callable=AsyncMock) as mock_gen,
            patch.object(events_cog, "_send_chat_log", new_callable=AsyncMock),
        ):
            mock_db.get_chat_trigger_enabled.return_value = True
            await events_cog.on_message(msg)

        voice_cog.handle_chat_command.assert_awaited_once()
        mock_gen.assert_not_awaited()
        self.assertIn("수다방", msg.reply.await_args.args[0])

        # "나 통방 잠수탈게" must NOT hijack normal conversation
        msg2 = SimpleNamespace(
            author=SimpleNamespace(id=43, bot=False, display_name="유저2"),
            content="플레타 나 통방 잠수탈게",
            attachments=[],
            stickers=[],
            mentions=[],
            reference=None,
            guild=SimpleNamespace(id=100),
            channel=SimpleNamespace(id=200, typing=MagicMock(return_value=AsyncMock())),
            reply=AsyncMock(),
        )
        voice_cog.handle_chat_command.reset_mock()
        with (
            patch("cogs.events.db") as mock_db,
            patch("cogs.events.generate_response", new_callable=AsyncMock, return_value=("다녀와!", None)) as mock_gen2,
            patch("cogs.events.extract_gif_query", return_value=None),
            patch.object(events_cog, "_send_chat_log", new_callable=AsyncMock),
        ):
            mock_db.get_chat_trigger_enabled.return_value = True
            await events_cog.on_message(msg2)

        voice_cog.handle_chat_command.assert_not_awaited()
        mock_gen2.assert_awaited_once()

    def test_bot_registers_voice_cog_and_voice_only_member_cache(self):
        self.assertIn("cogs.voice", bot_module.COGS)
        flags = bot_module.bot._connection.member_cache_flags
        self.assertTrue(flags.voice)
        self.assertFalse(flags.joined)
        self.assertFalse(bot_module.intents.members)
        self.assertFalse(bot_module.intents.presences)

    async def test_voice_extension_loads_and_registers_slash_group(self):
        from discord.ext import commands

        bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
        try:
            await bot.load_extension("cogs.voice")
            slash = bot.tree.get_command("통방")
            self.assertIsNotNone(slash)
            payload = slash.to_dict(bot.tree)
            sub_names = [opt["name"] for opt in payload["options"]]
            self.assertEqual(sub_names, ["잠수", "나가기", "상태"])
            afk_opts = {opt["name"]: opt for opt in payload["options"][0]["options"]}
            self.assertEqual(afk_opts["채널"]["channel_types"], [2, 13])
        finally:
            await bot.close()

    async def test_chat_command_resolves_channel_mention_and_named_channel(self):
        from cogs.voice import Voice

        ch = _make_voice_channel(777, "비밀아지트")
        guild = _make_guild(100, channels={777: ch})
        ch.guild = guild
        vc = _make_voice_client(ch, connected=True)
        ch.connect.return_value = vc

        bot = SimpleNamespace(user=SimpleNamespace(id=999), voice_clients=[], wait_until_ready=AsyncMock())
        cog = Voice(bot)
        msg = SimpleNamespace(
            guild=guild,
            author=SimpleNamespace(id=42, voice=None),
            content="플레타 <#777> 통방 잠수타",
        )
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch.object(db_mod, "DATABASE_PATH", Path(tmp) / "mention_voice.db"):
                tmp_db = db_mod.Database()
                try:
                    with patch("cogs.voice.db", tmp_db):
                        reply = await cog.handle_chat_command(msg, {"action": "join"})
                finally:
                    tmp_db.conn.close()

        ch.connect.assert_awaited_once()
        self.assertIn("비밀아지트", reply)

    async def test_reply_to_bot_with_voice_afk_phrase_does_not_reanswer_quoted_essay(self):
        bot_user = SimpleNamespace(id=999, display_name="플레타")
        voice_cog = SimpleNamespace(handle_chat_command=AsyncMock(return_value="🎧 **수다방**에 들어왔어요."))
        bot = SimpleNamespace(user=bot_user, get_cog=MagicMock(return_value=voice_cog))
        events_cog = Events(bot)

        quoted_msg = MagicMock(spec=discord.Message)
        quoted_msg.configure_mock(
            content="AI의 '자기관철학'이 존재하는가? --- 1. 자기관철학이란 무엇인가",
            author=bot_user,
            embeds=[],
            attachments=[],
        )
        msg = MagicMock(spec=discord.Message)
        msg.configure_mock(
            author=SimpleNamespace(id=42, bot=False, display_name="사람"),
            content="통방 잠수 타봐",
            attachments=[],
            stickers=[],
            mentions=[],
            embeds=[],
            guild=SimpleNamespace(id=100),
            channel=SimpleNamespace(id=200),
            reference=SimpleNamespace(message_id=333, resolved=quoted_msg),
            reply=AsyncMock(),
        )
        with (
            patch("cogs.events.db") as mock_db,
            patch("cogs.events.generate_response", new_callable=AsyncMock) as mock_gen,
            patch.object(events_cog, "_send_chat_log", new_callable=AsyncMock),
        ):
            mock_db.get_chat_trigger_enabled.return_value = True
            await events_cog.on_message(msg)

        voice_cog.handle_chat_command.assert_awaited_once()
        mock_gen.assert_not_awaited()
        self.assertIn("수다방", msg.reply.await_args.args[0])

    async def test_chat_command_falls_back_to_guild_get_member_voice(self):
        from cogs.voice import Voice

        ch = _make_voice_channel(555, "자유통방")
        guild = _make_guild(100, channels={555: ch})
        ch.guild = guild
        guild.get_member = MagicMock(return_value=SimpleNamespace(id=42, voice=SimpleNamespace(channel=ch)))
        vc = _make_voice_client(ch, connected=True)
        ch.connect.return_value = vc

        bot = SimpleNamespace(user=SimpleNamespace(id=999), voice_clients=[], wait_until_ready=AsyncMock())
        cog = Voice(bot)
        msg = SimpleNamespace(
            guild=guild,
            author=SimpleNamespace(id=42),
            content="통방 잠수 타봐",
        )
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch.object(db_mod, "DATABASE_PATH", Path(tmp) / "member_fallback.db"):
                tmp_db = db_mod.Database()
                try:
                    with patch("cogs.voice.db", tmp_db):
                        reply = await cog.handle_chat_command(msg, {"action": "join"})
                finally:
                    tmp_db.conn.close()

        ch.connect.assert_awaited_once()
        self.assertIn("자유통방", reply)

    async def test_chat_log_migrates_legacy_key_and_supports_env_fallback_safely(self):
        log_ch = MagicMock(spec=discord.TextChannel)
        log_ch.id = 7777
        log_ch.guild = SimpleNamespace(id=100)
        log_ch.send = AsyncMock()

        bot = SimpleNamespace(
            user=SimpleNamespace(id=999),
            get_channel=MagicMock(side_effect=lambda cid: log_ch if cid == 7777 else None),
            fetch_channel=AsyncMock(return_value=None),
        )
        events_cog = Events(bot)
        msg_guild100 = SimpleNamespace(
            guild=SimpleNamespace(id=100),
            author=SimpleNamespace(id=1, __str__=lambda s: "user1"),
            channel=SimpleNamespace(id=200),
        )
        msg_guild200 = SimpleNamespace(
            guild=SimpleNamespace(id=200),
            author=SimpleNamespace(id=2, __str__=lambda s: "user2"),
            channel=SimpleNamespace(id=300),
        )

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch.object(db_mod, "DATABASE_PATH", Path(tmp) / "chatlog.db"):
                tmp_db = db_mod.Database()
                try:
                    # 1) Legacy global key from before 558eef6 migrates to guild 100, never leaks to guild 200
                    tmp_db.set_setting("chat_log_channel_id", "7777")
                    with patch("cogs.events.db", tmp_db), patch("cogs.events.CHAT_LOG_CHANNEL_ID", 0):
                        await events_cog._send_chat_log(msg_guild200, "질문2", "응답2")
                        log_ch.send.assert_not_awaited()
                        await events_cog._send_chat_log(msg_guild100, "질문1", "응답1")
                        log_ch.send.assert_awaited_once()
                    self.assertEqual(tmp_db.get_chat_log_channel_id(100), "7777")

                    # 2) CHAT_LOG_CHANNEL_ID env fallback works after ephemeral DB reset for matching guild only
                    tmp_db.clear_setting("chat_log_channel_id") if hasattr(tmp_db, "clear_setting") else None
                    tmp_db.set_chat_log_channel_id(100, "")
                    tmp_db.set_setting("chat_log_channel_id", "")
                    log_ch.send.reset_mock()
                    with patch("cogs.events.db", tmp_db), patch("cogs.events.CHAT_LOG_CHANNEL_ID", 7777):
                        await events_cog._send_chat_log(msg_guild200, "질문2", "응답2")
                        log_ch.send.assert_not_awaited()
                        await events_cog._send_chat_log(msg_guild100, "질문1", "응답1")
                        log_ch.send.assert_awaited_once()
                finally:
                    tmp_db.conn.close()

    def test_voice_intent_matches_short_come_and_try_phrases(self):
        for phrase in ("통방 와", "통방 가", "통방 잠수 타봐", "보이스 와봐"):
            with self.subTest(phrase=phrase):
                res = intents_svc.detect_voice_afk_intent(phrase)
                self.assertIsNotNone(res)
                self.assertEqual(res["action"], "join")


if __name__ == "__main__":
    unittest.main()
