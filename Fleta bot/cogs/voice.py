import asyncio
import logging
import re
import time

import discord
from discord import app_commands
from discord.ext import commands

from config import VOICE_AFK_EMPTY_TIMEOUT_SECONDS
from database.database import db

log = logging.getLogger(__name__)
_CHANNEL_MENTION_RE = re.compile(r"<#(\d+)>")
_GENERIC_VOICE_NAMES = {"통방", "통화방", "음성채널", "음성 채널", "보이스", "보이스방", "음성방"}


def _format_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}초"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}분"
    hours, mins = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}시간 {mins}분" if mins else f"{hours}시간"
    days, rem_hours = divmod(hours, 24)
    return f"{days}일 {rem_hours}시간" if rem_hours else f"{days}일"


class Voice(commands.Cog):
    """음성 채널(통화방)에 조용히 상주하는 통방 잠수 기능을 관리한다."""

    voice = app_commands.Group(
        name="통방",
        description="음성 채널(통화방) 잠수 기능을 관리합니다.",
        guild_only=True,
    )

    def __init__(self, bot):
        self.bot = bot
        self._guild_locks: dict[int, asyncio.Lock] = {}
        self._empty_leave_tasks: dict[int, asyncio.Task] = {}
        self._intentional_disconnects: set[int] = set()
        self._joined_at: dict[int, float] = {}
        self._restore_task: asyncio.Task | None = None

    def _get_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._guild_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._guild_locks[guild_id] = lock
        return lock

    def _cancel_empty_leave_task(self, guild_id: int) -> None:
        task = self._empty_leave_tasks.pop(guild_id, None)
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        if task is not None and not task.done() and task is not current:
            task.cancel()

    @staticmethod
    def _count_human_members(channel) -> int:
        return sum(1 for m in getattr(channel, "members", []) if not getattr(m, "bot", False))

    def _sync_empty_leave_timer(self, guild, channel, auto_leave_empty: bool) -> None:
        guild_id = guild.id
        if not auto_leave_empty or channel is None or self._count_human_members(channel) > 0:
            self._cancel_empty_leave_task(guild_id)
            return

        existing = self._empty_leave_tasks.get(guild_id)
        if existing is not None and not existing.done():
            return

        delay = max(0.01, float(VOICE_AFK_EMPTY_TIMEOUT_SECONDS))
        task = asyncio.create_task(self._empty_leave_after_delay(guild, channel.id, delay))
        self._empty_leave_tasks[guild_id] = task

    async def _empty_leave_after_delay(self, guild, expected_channel_id: int, delay: float) -> None:
        current_task = asyncio.current_task()
        try:
            await asyncio.sleep(delay)
            vc = getattr(guild, "voice_client", None)
            if vc is None or not vc.is_connected():
                return
            current_ch = getattr(vc, "channel", None)
            if current_ch is None or current_ch.id != expected_channel_id:
                return
            if self._count_human_members(current_ch) > 0:
                return
            await self.leave_guild(guild, clear_persisted=True, force=False)
            log.info("Auto-left empty voice channel %s in guild %s", expected_channel_id, guild.id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Empty-room auto-leave task failed for guild %s", guild.id)
        finally:
            if self._empty_leave_tasks.get(guild.id) is current_task:
                self._empty_leave_tasks.pop(guild.id, None)

    async def cog_unload(self):
        if self._restore_task is not None and not self._restore_task.done():
            self._restore_task.cancel()
        for task in list(self._empty_leave_tasks.values()):
            if not task.done():
                task.cancel()
        self._empty_leave_tasks.clear()

        for vc in list(getattr(self.bot, "voice_clients", [])):
            guild = getattr(vc, "guild", None)
            guild_id = getattr(guild, "id", None)
            if guild_id is not None:
                self._intentional_disconnects.add(guild_id)
            try:
                await vc.disconnect(force=True)
            except Exception:
                log.debug("Ignoring voice disconnect error during cog_unload", exc_info=True)
            finally:
                if guild_id is not None:
                    self._intentional_disconnects.discard(guild_id)

    @commands.Cog.listener()
    async def on_ready(self):
        if self._restore_task is None or self._restore_task.done():
            self._restore_task = asyncio.create_task(self._restore_saved_afk_sessions())

    async def _restore_saved_afk_sessions(self) -> None:
        await self.bot.wait_until_ready()
        try:
            configs = await asyncio.to_thread(db.list_voice_afk_configs)
        except Exception:
            log.exception("Failed to load saved voice AFK configs")
            return

        for guild_id, cfg in configs:
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue
            channel_id = int(cfg.get("channel_id") or 0)
            channel = guild.get_channel(channel_id)
            if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
                await asyncio.to_thread(db.clear_voice_afk_config, guild_id)
                continue

            existing_vc = getattr(guild, "voice_client", None)
            if existing_vc is not None and existing_vc.is_connected():
                continue

            ok, err = await self.join_channel(
                guild,
                channel,
                requested_by=cfg.get("requested_by"),
                auto_leave_empty=bool(cfg.get("auto_leave_empty", False)),
                self_mute=bool(cfg.get("self_mute", True)),
                self_deaf=bool(cfg.get("self_deaf", True)),
            )
            if not ok:
                log.warning("Failed to restore voice AFK in guild %s channel %s: %s", guild_id, channel_id, err)
            await asyncio.sleep(0.3)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        guild = getattr(member, "guild", None)
        if guild is None:
            return

        bot_id = getattr(getattr(self.bot, "user", None), "id", None)
        before_ch = getattr(before, "channel", None)
        after_ch = getattr(after, "channel", None)

        if bot_id is not None and member.id == bot_id:
            if before_ch is not None and after_ch is None:
                if guild.id in self._intentional_disconnects:
                    return
                self._cancel_empty_leave_task(guild.id)
                self._joined_at.pop(guild.id, None)
                await asyncio.to_thread(db.clear_voice_afk_config, guild.id)
                return

            if after_ch is not None and (before_ch is None or before_ch.id != after_ch.id):
                cfg = await asyncio.to_thread(db.get_voice_afk_config, guild.id)
                if cfg and int(cfg.get("channel_id") or 0) != after_ch.id:
                    cfg["channel_id"] = after_ch.id
                    await asyncio.to_thread(db.set_voice_afk_config, guild.id, cfg)
                self._joined_at.setdefault(guild.id, time.monotonic())
                if cfg and cfg.get("auto_leave_empty"):
                    self._sync_empty_leave_timer(guild, after_ch, True)
                else:
                    self._cancel_empty_leave_task(guild.id)
                return

        vc = getattr(guild, "voice_client", None)
        bot_ch = getattr(vc, "channel", None) if (vc is not None and vc.is_connected()) else None
        if bot_ch is None:
            return

        affected = (before_ch is not None and before_ch.id == bot_ch.id) or (
            after_ch is not None and after_ch.id == bot_ch.id
        )
        if not affected:
            return

        cfg = await asyncio.to_thread(db.get_voice_afk_config, guild.id)
        if cfg and cfg.get("auto_leave_empty"):
            self._sync_empty_leave_timer(guild, bot_ch, True)

    async def join_channel(
        self,
        guild,
        target_channel,
        *,
        requested_by: int | None = None,
        auto_leave_empty: bool = False,
        self_mute: bool = True,
        self_deaf: bool = True,
    ) -> tuple[bool, str]:
        async with self._get_lock(guild.id):
            me = getattr(guild, "me", None)
            perms = target_channel.permissions_for(me) if me is not None and hasattr(target_channel, "permissions_for") else None
            if perms is not None:
                if not getattr(perms, "view_channel", True) or not getattr(perms, "connect", True):
                    return False, f"🔇 **{target_channel.name}** 채널에 들어갈 **보기/연결(Connect)** 권한이 없어요."

                current_vc = getattr(guild, "voice_client", None)
                already_in_target = bool(
                    current_vc is not None
                    and current_vc.is_connected()
                    and getattr(current_vc, "channel", None) is not None
                    and current_vc.channel.id == target_channel.id
                )
                user_limit = getattr(target_channel, "user_limit", 0) or 0
                can_bypass_limit = bool(
                    getattr(perms, "move_members", False) or getattr(perms, "administrator", False)
                )
                if (
                    user_limit > 0
                    and not already_in_target
                    and not can_bypass_limit
                    and len(getattr(target_channel, "members", [])) >= user_limit
                ):
                    return False, f"👥 **{target_channel.name}** 채널 인원이 가득 차서 들어갈 수 없어요."

            vc = getattr(guild, "voice_client", None)
            if vc is not None and not vc.is_connected():
                self._intentional_disconnects.add(guild.id)
                try:
                    await vc.disconnect(force=True)
                except Exception:
                    log.debug("Ignoring stale voice client disconnect error", exc_info=True)
                finally:
                    self._intentional_disconnects.discard(guild.id)
                vc = None

            try:
                if vc is not None and vc.is_connected():
                    current_ch = getattr(vc, "channel", None)
                    if current_ch is None or current_ch.id != target_channel.id:
                        await vc.move_to(target_channel)
                    if hasattr(guild, "change_voice_state"):
                        await guild.change_voice_state(
                            channel=target_channel,
                            self_mute=self_mute,
                            self_deaf=self_deaf,
                        )
                    already_same = current_ch is not None and current_ch.id == target_channel.id
                else:
                    await target_channel.connect(
                        timeout=20.0,
                        reconnect=True,
                        self_deaf=self_deaf,
                        self_mute=self_mute,
                    )
                    already_same = False
            except RuntimeError as exc:
                log.warning("Voice dependency error in guild %s: %s", guild.id, exc)
                return False, f"⚠️ 음성 연결 라이브러리가 준비되지 않았어요 ({exc}). `discord.py[voice]` 설치를 확인해 주세요."
            except asyncio.TimeoutError:
                log.warning("Voice connection timed out in guild %s channel %s", guild.id, target_channel.id)
                stale_vc = getattr(guild, "voice_client", None)
                if stale_vc is not None:
                    self._intentional_disconnects.add(guild.id)
                    try:
                        await stale_vc.disconnect(force=True)
                    except Exception:
                        pass
                    finally:
                        self._intentional_disconnects.discard(guild.id)
                return False, "⏳ 음성 서버 연결 시간이 초과되었어요. 잠시 후 다시 시도해 주세요."
            except discord.Forbidden:
                return False, f"🔇 **{target_channel.name}** 채널에 입장할 권한이 부족해요."
            except (discord.ClientException, discord.HTTPException) as exc:
                log.warning("Discord voice connect failed in guild %s: %s", guild.id, exc)
                return False, f"⚠️ 음성 채널 연결 중 오류가 발생했어요: {exc}"

            await asyncio.to_thread(
                db.set_voice_afk_config,
                guild.id,
                {
                    "channel_id": target_channel.id,
                    "auto_leave_empty": auto_leave_empty,
                    "self_mute": self_mute,
                    "self_deaf": self_deaf,
                    "requested_by": requested_by,
                },
            )
            self._joined_at.setdefault(guild.id, time.monotonic())
            if not already_same:
                self._joined_at[guild.id] = time.monotonic()
            self._sync_empty_leave_timer(guild, target_channel, auto_leave_empty)

            mode_desc = "마이크·소리 끄고 조용히" if (self_mute and self_deaf) else "대기 상태로"
            leave_desc = (
                f" (혼자 남으면 {_format_elapsed(VOICE_AFK_EMPTY_TIMEOUT_SECONDS)} 후 자동 퇴장)"
                if auto_leave_empty
                else " (혼자 남아도 계속 자리 유지)"
            )
            if already_same:
                return True, f"🎧 이미 **{target_channel.name}**에서 {mode_desc} 잠수타고 있어요!{leave_desc}"
            return True, f"🎧 **{target_channel.name}**에 들어왔어요. {mode_desc} 잠수타고 있을게요!{leave_desc}"

    async def leave_guild(
        self,
        guild,
        *,
        clear_persisted: bool = True,
        force: bool = False,
    ) -> tuple[bool, str]:
        async with self._get_lock(guild.id):
            self._cancel_empty_leave_task(guild.id)
            self._joined_at.pop(guild.id, None)
            if clear_persisted:
                await asyncio.to_thread(db.clear_voice_afk_config, guild.id)

            vc = getattr(guild, "voice_client", None)
            if vc is None:
                return False, "지금은 음성 채널에 들어가 있지 않아요."

            channel_name = getattr(getattr(vc, "channel", None), "name", None) or "음성 채널"
            self._intentional_disconnects.add(guild.id)
            try:
                await vc.disconnect(force=force)
            finally:
                self._intentional_disconnects.discard(guild.id)
            return True, f"👋 **{channel_name}**에서 나왔어요."

    def _find_mentioned_voice_channel(self, guild, text: str):
        for match in _CHANNEL_MENTION_RE.finditer(text or ""):
            ch = guild.get_channel(int(match.group(1)))
            if isinstance(ch, (discord.VoiceChannel, discord.StageChannel)):
                return ch
        lowered = (text or "").casefold()
        candidates = list(getattr(guild, "voice_channels", [])) + list(getattr(guild, "stage_channels", []))
        candidates.sort(key=lambda ch: len(getattr(ch, "name", "")), reverse=True)
        for ch in candidates:
            name = (getattr(ch, "name", "") or "").strip()
            if name and name.casefold() not in _GENERIC_VOICE_NAMES and name.casefold() in lowered:
                return ch
        return None

    @staticmethod
    def _resolve_author_voice_channel(guild, author):
        voice_state = getattr(author, "voice", None)
        if voice_state is None and guild is not None and hasattr(guild, "get_member"):
            member = guild.get_member(getattr(author, "id", 0))
            if member is not None:
                voice_state = getattr(member, "voice", None)
        return getattr(voice_state, "channel", None)

    async def handle_chat_command(self, message: discord.Message, intent: dict) -> str:
        guild = getattr(message, "guild", None)
        if guild is None:
            return "음성 채널(통방) 잠수 기능은 서버 안에서만 사용할 수 있어요!"

        action = intent.get("action")
        if action == "status":
            vc = getattr(guild, "voice_client", None)
            cfg = await asyncio.to_thread(db.get_voice_afk_config, guild.id)
            if vc is not None and vc.is_connected() and getattr(vc, "channel", None) is not None:
                ch = vc.channel
                elapsed = ""
                if guild.id in self._joined_at:
                    elapsed = f" ({_format_elapsed(time.monotonic() - self._joined_at[guild.id])}째)"
                auto_txt = "빈방 자동 퇴장 ON" if (cfg and cfg.get("auto_leave_empty")) else "계속 유지 모드"
                return f"🎧 지금 **{ch.name}**에서 잠수 중이에요{elapsed}! · {auto_txt}"
            return "💤 지금은 음성 채널에 들어가 있지 않아요. 통방에 들어가서 불러 주면 바로 따라갈게요!"

        if action == "leave":
            _ok, msg = await self.leave_guild(guild, clear_persisted=True)
            return msg

        if action == "join":
            author_voice = self._resolve_author_voice_channel(guild, message.author)
            target = self._find_mentioned_voice_channel(guild, message.content) or author_voice
            if target is None:
                return "먼저 음성 채널에 들어가 있거나, `/통방 잠수` 명령어로 들어갈 채널을 지정해 주세요!"
            _ok, msg = await self.join_channel(
                guild,
                target,
                requested_by=message.author.id,
            )
            return msg

        return "통방 잠수 요청을 이해하지 못했어요. `/통방 잠수` 또는 `/통방 나가기`를 사용해 주세요."

    @voice.command(name="잠수", description="플레타가 음성 채널에 들어가 조용히 자리를 지킵니다.")
    @app_commands.rename(channel="채널", auto_leave_empty="빈방자동퇴장", mute_deaf="소리끄기")
    @app_commands.describe(
        channel="들어갈 음성 채널 (생략하면 내가 있는 통방)",
        auto_leave_empty="방에 혼자 남으면 잠시 후 자동 퇴장할지 여부 (기본: 계속 유지)",
        mute_deaf="마이크와 소리를 끄고 조용히 잠수할지 여부 (기본: 켜짐)",
    )
    async def afk(
        self,
        interaction: discord.Interaction,
        channel: discord.VoiceChannel | discord.StageChannel | None = None,
        auto_leave_empty: bool = False,
        mute_deaf: bool = True,
    ):
        if interaction.guild is None:
            await interaction.response.send_message(
                "음성 채널(통방) 잠수는 서버 안에서만 사용할 수 있어요.",
                ephemeral=True,
            )
            return

        target = channel or self._resolve_author_voice_channel(interaction.guild, interaction.user)
        if target is None:
            await interaction.response.send_message(
                "먼저 음성 채널에 들어가 있거나, `채널` 옵션으로 들어갈 방을 선택해 주세요!",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        _ok, msg = await self.join_channel(
            interaction.guild,
            target,
            requested_by=interaction.user.id,
            auto_leave_empty=auto_leave_empty,
            self_mute=mute_deaf,
            self_deaf=mute_deaf,
        )
        await interaction.followup.send(msg)

    @voice.command(name="나가기", description="현재 들어가 있는 음성 채널에서 나갑니다.")
    async def leave(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "음성 채널(통방) 기능은 서버 안에서만 사용할 수 있어요.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        _ok, msg = await self.leave_guild(interaction.guild, clear_persisted=True)
        await interaction.followup.send(msg)

    @voice.command(name="상태", description="현재 서버의 통방 잠수 상태를 확인합니다.")
    async def status(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "음성 채널(통방) 기능은 서버 안에서만 사용할 수 있어요.",
                ephemeral=True,
            )
            return

        vc = getattr(interaction.guild, "voice_client", None)
        cfg = await asyncio.to_thread(db.get_voice_afk_config, interaction.guild.id)

        if vc is not None and vc.is_connected() and getattr(vc, "channel", None) is not None:
            ch = vc.channel
            human_count = self._count_human_members(ch)
            started = self._joined_at.get(interaction.guild.id)
            elapsed = _format_elapsed(time.monotonic() - started) if started is not None else "방금"
            auto_leave = bool(cfg and cfg.get("auto_leave_empty"))
            mute_deaf = bool(cfg.get("self_deaf", True)) if cfg else True

            embed = discord.Embed(
                title="🎧 통방 잠수 상태",
                description=f"**{ch.name}** 채널에서 조용히 자리를 지키고 있어요.",
                color=discord.Color.blurple(),
            )
            embed.add_field(name="잠수 시간", value=elapsed, inline=True)
            embed.add_field(name="현재 인원", value=f"유저 {human_count}명 (+플레타)", inline=True)
            embed.add_field(name="소리/마이크", value="모두 끔 (잠수)" if mute_deaf else "일반 대기", inline=True)
            embed.add_field(
                name="빈방 처리",
                value=f"혼자 남으면 {_format_elapsed(VOICE_AFK_EMPTY_TIMEOUT_SECONDS)} 후 퇴장" if auto_leave else "혼자 남아도 24시간 유지",
                inline=False,
            )
        else:
            embed = discord.Embed(
                title="💤 통방 대기 중",
                description="현재 음성 채널에 접속 중이 아니에요.\n`/통방 잠수` 또는 `플레타 통방 잠수타`로 불러 주세요!",
                color=discord.Color.light_grey(),
            )
            if cfg and cfg.get("channel_id"):
                saved_ch = interaction.guild.get_channel(int(cfg["channel_id"]))
                saved_name = saved_ch.name if saved_ch else f"#{cfg['channel_id']}"
                embed.add_field(name="자동 복구 예약 채널", value=saved_name, inline=False)

        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Voice(bot))
