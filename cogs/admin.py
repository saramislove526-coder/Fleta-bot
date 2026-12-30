import asyncio
import discord
from discord import app_commands
import logging

from discord.ext import commands, tasks

from config import AUTO_DB_BACKUP, DB_BACKUP_INTERVAL_HOURS, DISCORD_GUILD_ID
from database.database import db
from utils.sync import clear_obsolete_global, sync_guild

log = logging.getLogger(__name__)


class Admin(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        if AUTO_DB_BACKUP:
            self.db_backup_loop.change_interval(hours=DB_BACKUP_INTERVAL_HOURS)
            self.db_backup_loop.start()

    async def cog_unload(self):
        self.db_backup_loop.cancel()

    @tasks.loop(hours=6)
    async def db_backup_loop(self):
        # 시작 직후 1회차는 건너뜁니다. 재시작이 잦으면 좋은 백업이 금방 밀려나기 때문입니다.
        if self.db_backup_loop.current_loop == 0:
            return
        try:
            path = await asyncio.to_thread(db.backup_database)
            log.info("Periodic DB backup saved: %s", path)
        except Exception:
            log.exception("Periodic DB backup failed")

    @app_commands.command(name="sync", description="슬래시 명령어를 동기화합니다. (관리자)")
    @app_commands.checks.has_permissions(administrator=True)
    async def sync(self, interaction):
        await interaction.response.defer(ephemeral=True)

        if DISCORD_GUILD_ID:
            guild_obj = discord.Object(id=DISCORD_GUILD_ID)
            synced = await sync_guild(self.bot, guild_obj)
            await clear_obsolete_global(self.bot)
            await interaction.followup.send(f"명령어 {len(synced)}개를 해당 서버에 동기화했습니다.", ephemeral=True)
        elif self.bot.guilds:
            synced = []
            for guild in self.bot.guilds:
                guild_synced = await sync_guild(self.bot, guild)
                synced.extend(guild_synced)
            await clear_obsolete_global(self.bot)
            await interaction.followup.send(f"명령어 {len(synced)}개를 모든 서버에 동기화했습니다.", ephemeral=True)
        else:
            synced = await self.bot.tree.sync()
            await interaction.followup.send(f"명령어 {len(synced)}개를 글로벌로 동기화했습니다.", ephemeral=True)

    @app_commands.command(name="set_log_channel", description="현재 서버의 공개 캐릭터 공지/로그 채널을 설정합니다.")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(channel="공개 캐릭터 게시용 포럼 채널을 선택하세요.")
    async def set_log_channel(self, interaction, channel: discord.ForumChannel = None):
        await interaction.response.defer(ephemeral=True)
        if interaction.guild is None:
            await interaction.followup.send("서버에서만 설정할 수 있습니다.", ephemeral=True)
            return
        if channel is None:
            await asyncio.to_thread(db.set_public_character_channel_id, interaction.guild.id, "")
            await interaction.followup.send("이 서버의 공개 캐릭터 포럼 채널 설정을 삭제했습니다.", ephemeral=True)
            return

        await asyncio.to_thread(db.set_public_character_channel_id, interaction.guild.id, str(channel.id))
        await interaction.followup.send(f"이 서버의 공개 캐릭터 포럼 채널을 {channel.mention}(으)로 설정했습니다.", ephemeral=True)

    @app_commands.command(name="set_chat_log_channel", description="현재 서버의 대화 로그를 보낼 채널을 설정합니다.")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(channel="대화 로그를 보낼 텍스트 채널을 선택하세요. 비워두면 해제합니다.")
    async def set_chat_log_channel(self, interaction, channel: discord.TextChannel = None):
        await interaction.response.defer(ephemeral=True)
        if interaction.guild is None:
            await interaction.followup.send("서버에서만 설정할 수 있습니다.", ephemeral=True)
            return
        if channel is None:
            await asyncio.to_thread(db.set_chat_log_channel_id, interaction.guild.id, "")
            await interaction.followup.send("이 서버의 대화 로그 채널 설정을 해제했습니다.", ephemeral=True)
            return

        await asyncio.to_thread(db.set_chat_log_channel_id, interaction.guild.id, str(channel.id))
        await interaction.followup.send(f"이 서버의 대화 로그 채널을 {channel.mention}(으)로 설정했습니다.", ephemeral=True)

    @commands.hybrid_command(name="호출설정", description="플레타 이름 호출 자동 응답을 켜거나 끕니다.")
    @app_commands.guild_only()
    @app_commands.describe(state="on: 활성화, off: 비활성화 (생략하면 상태 확인)")
    @app_commands.choices(state=[
        app_commands.Choice(name="ON", value="on"),
        app_commands.Choice(name="OFF", value="off"),
    ])
    async def chat_trigger_setting(self, ctx: commands.Context, state: str = None):
        ephemeral = ctx.interaction is not None
        if ctx.guild is None:
            await ctx.send("서버에서만 사용할 수 있습니다.", ephemeral=ephemeral)
            return

        if state is None:
            enabled = await asyncio.to_thread(db.get_chat_trigger_enabled, ctx.guild.id)
            await ctx.send(
                f"🔔 현재 플레타 이름 호출 자동 응답: **{'ON' if enabled else 'OFF'}**",
                ephemeral=ephemeral,
            )
            return

        state = state.strip().lower()
        if state not in ("on", "off"):
            await ctx.send("on 또는 off를 입력해 주세요.", ephemeral=ephemeral)
            return

        if not getattr(getattr(ctx.author, "guild_permissions", None), "administrator", False):
            await ctx.send("서버 관리자만 설정을 변경할 수 있습니다.", ephemeral=ephemeral)
            return

        await asyncio.to_thread(db.set_chat_trigger_enabled, ctx.guild.id, state == "on")
        await ctx.send(
            f"✅ 플레타 이름 호출 자동 응답: **{state.upper()}**"
            "\n봇 멘션과 답장 기능은 그대로 사용할 수 있습니다.",
            ephemeral=ephemeral,
        )

    @app_commands.command(name="봇재시작", description="플레타봇을 재시작합니다. (서버 관리자 전용)")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def restart(self, interaction: discord.Interaction):
        if interaction.guild is None or not getattr(getattr(interaction.user, "guild_permissions", None), "administrator", False):
            await interaction.response.send_message("서버 관리자만 사용할 수 있습니다.", ephemeral=True)
            return

        if DISCORD_GUILD_ID and interaction.guild.id != DISCORD_GUILD_ID:
            await interaction.response.send_message("이 서버에서는 봇을 재시작할 수 없습니다.", ephemeral=True)
            return

        if getattr(self.bot, "_restart_requested", False):
            await interaction.response.send_message("이미 재시작 중입니다.", ephemeral=True)
            return

        self.bot._restart_requested = True
        try:
            await interaction.response.send_message("🔄 플레타봇을 재시작합니다. 잠시 후 다시 연결됩니다.", ephemeral=True)
        except Exception:
            self.bot._restart_requested = False
            raise
        await self.bot.close()

    @restart.error
    async def restart_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message("서버 관리자만 사용할 수 있습니다.", ephemeral=True)
            return
        raise error

    @sync.error
    async def sync_error(self, interaction, error):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message("관리자만 사용할 수 있습니다.", ephemeral=True)
        else:
            raise error


async def setup(bot):
    await bot.add_cog(Admin(bot))
